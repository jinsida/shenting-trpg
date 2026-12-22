"""测试协议与数据授权单点存储
====================================================================
单一存储点：协议确认与数据授权按身份桶落盘；受控目录是审阅数据的唯一出口。

存储：config/user_consents.json（gitignore 同面），结构：
  {"buckets": {"<sha256(access_key)[:16]>": {
      "data_terms":   {"accepted": bool, "updated_at": str},          # 协议确认与授权同桶并列
      "data_consent": {"anonymous_stats": bool, "content_review": bool,
                       "updated_at": str}}}}

身份映射：sha256(access_key)[:16] 哈希桶——不存明文 key、不引入 user 表；
门未启用（前端无 key / fail-open）落 "default" 桶。
生效粒度：单测试者 → 服务器级聚合旗标（任一桶 true 即 true）；
按用户级（session→user 绑定链）留待后续扩展。
受控目录：content_review=true 时存档后旁路单写
  saves/review/{key_hash}/{sha256(session_id)[:16]}.json，只含 history/display 两键
  （存档本体不含设备/IP，拷贝面 session_id 再哈希化防回溯）；
  授权 true→false 转变（撤回）即 rmtree 桶目录——已收集对话记录删除，不保留。
失败纪律：受控拷贝/撤回删除全静默（observability 同款旁路纪律，绝不阻塞游戏轮）；
  路由侧读写失败上抛（POST 读回显式暴露失败，不静默假成功）。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import threading
import time
from typing import Optional

from .fsutil import rmtree_retry   # 带重试的删除（失败留痕）

log = logging.getLogger("shenting.consent_store")

import config  # noqa: E402  （运行时读 USER_CONSENTS_PATH / REVIEW_COPY_DIR，测试可临时改路径）

_LOCK = threading.Lock()   # FastAPI 事件循环 + 游戏轮旁路双入口，进程内互斥即可


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def key_hash(access_key: str) -> str:
    """身份桶：sha256(access_key)[:16]；空/缺 key（门未启用 fail-open）→ default 桶。"""
    raw = str(access_key or "").strip()
    if not raw:
        return "default"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:int(config.CONSENT_KEY_HASH_LEN)]


def _load() -> dict:
    """读授权文件（缺文件/损坏 → 空结构；每次调用现读，测试改 config 路径即时生效）。"""
    path = config.USER_CONSENTS_PATH
    if not os.path.exists(path):
        return {"buckets": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and isinstance(data.get("buckets"), dict) else {"buckets": {}}
    except (OSError, json.JSONDecodeError):
        return {"buckets": {}}


def _save(data: dict) -> None:
    """原子写（tmp + replace，与 observability 同款）。"""
    path = config.USER_CONSENTS_PATH
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def get_state(access_key: str) -> dict:
    """读单桶状态（GET /api/user/consent 返回体）。缺桶 → 全 false 缺省态（默认未勾选）。"""
    h = key_hash(access_key)
    with _LOCK:
        bucket = _load()["buckets"].get(h, {}) or {}
    terms = bucket.get("data_terms", {}) or {}
    dc = bucket.get("data_consent", {}) or {}
    return {
        "key_hash": h,
        "terms_accepted": bool(terms.get("accepted", False)),
        "terms_updated_at": str(terms.get("updated_at", "")),
        "data_consent": {
            "anonymous_stats": bool(dc.get("anonymous_stats", False)),
            "content_review": bool(dc.get("content_review", False)),
            "updated_at": str(dc.get("updated_at", "")),
        },
    }


def set_terms(access_key: str, accepted: bool) -> dict:
    """协议确认（用户协议页「同意并继续」/设置页不可改——协议只确认一次，重确认刷新时间戳）。"""
    h = key_hash(access_key)
    with _LOCK:
        data = _load()
        bucket = data["buckets"].setdefault(h, {})
        bucket["data_terms"] = {"accepted": bool(accepted), "updated_at": _now()}
        _save(data)
    return get_state(access_key)


def set_consent(access_key: str, anonymous_stats: Optional[bool] = None,
                content_review: Optional[bool] = None) -> dict:
    """数据授权写入/撤回（POST /api/user/consent）。None=该项不改（部分更新）。
    撤回语义：content_review true→false 转变即删除已收集对话记录（rmtree 桶目录，
    静默）；anonymous_stats 撤回仅停采（历史观测文件属既有匿名面，不含对话内容，不清）。"""
    h = key_hash(access_key)
    with _LOCK:
        data = _load()
        bucket = data["buckets"].setdefault(h, {})
        dc = dict(bucket.get("data_consent", {}) or {})
        old_cr = bool(dc.get("content_review", False))
        if anonymous_stats is not None:
            dc["anonymous_stats"] = bool(anonymous_stats)
        if content_review is not None:
            dc["content_review"] = bool(content_review)
        dc["updated_at"] = _now()
        bucket["data_consent"] = dc
        _save(data)
    if old_cr and content_review is False:
        delete_review_bucket(h)
    return get_state(access_key)


# ============================================================
# 服务器级聚合旗标（单测试者语义：任一桶 true 即 true）
# ============================================================
def server_flags() -> dict:
    with _LOCK:
        buckets = _load()["buckets"]
    vals = [(b.get("data_consent", {}) or {}) for b in buckets.values()]
    return {"anonymous_stats": any(bool(v.get("anonymous_stats")) for v in vals),
            "content_review": any(bool(v.get("content_review")) for v in vals)}


def server_anonymous_stats() -> bool:
    """匿名统计采集门（game_loop 轮末埋点读）：false → 新增四项统计字段不落盘。"""
    return bool(server_flags()["anonymous_stats"])


def server_content_review() -> bool:
    """对话内容审阅门（llm_client 采样门 + game_loop 受控拷贝旁路读）：
    false → 对话内容不进可审阅日志（隐私硬约束）。"""
    return bool(server_flags()["content_review"])


# ============================================================
# 受控目录（唯一出口单点；全程静默旁路）
# ============================================================
def review_bucket() -> Optional[str]:
    """第一个 content_review=true 的桶（单测试者语义）；无授权 → None。"""
    with _LOCK:
        buckets = _load()["buckets"]
    for h, b in buckets.items():
        if bool((b.get("data_consent", {}) or {}).get("content_review", False)):
            return h
    return None


def _review_dir(h: str) -> str:
    return os.path.join(str(config.REVIEW_COPY_DIR), h)


def maybe_write_review_copy(session_id: str, history: list, display: list) -> bool:
    """存档后受控拷贝旁路（game_loop _save_session 后调用）。授权关/无桶/写失败 → False 静默。
    只含 history/display 两键（存档时去除身份标识单独存放——存档本体已无身份字段，
    本拷贝零增字段；session_id 拷贝面哈希化防回溯）。"""
    try:
        if not server_content_review():
            return False
        h = review_bucket()
        if not h:
            return False
        sid_hash = hashlib.sha256(str(session_id).encode("utf-8")).hexdigest()[:16]
        d = _review_dir(h)
        os.makedirs(d, exist_ok=True)
        payload = {"history": history or [], "display": display or []}
        final = os.path.join(d, f"{sid_hash}.json")
        tmp = final + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, final)
        return True
    except Exception as e:              # noqa: BLE001（静默面留痕）
        print(f"[consent_store] [降级] 受控拷贝落盘失败 → False（不阻塞游戏轮）：{type(e).__name__}")
        return False   # 旁路纪律：受控拷贝失败绝不阻塞游戏轮


def delete_review_bucket(h: str) -> bool:
    """撤回删除：rmtree 整桶目录（已收集对话记录删除，不保留）。

    删除失败必须留下痕迹且返回 False：撤回授权了、数据没删掉、调用方还被告知成功，
    是隐私面上的静默失效。改用 `rmtree_retry`：短间隔重试；仍失败则记 warning，
    且**返回 False**（调用方可感知）。
    """
    try:
        d = _review_dir(h)
        if os.path.isdir(d):
            return rmtree_retry(d)
        return True
    except Exception as e:                      # noqa: BLE001
        log.warning("[consent_store] 撤回删除异常：bucket=%s  err=%r", h, e)
        return False
