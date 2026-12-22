"""
主干模块③：会话管理器（不可拆卸、不可禁用）
============================================
职责：保存/恢复/不丢状态。
覆盖内容：状态存储快照 + 对话历史 + 模块开关（开关法状态）+ 回合号。
原子写入（临时文件 + rename），防止存档损坏导致"丢状态"。
"""
from __future__ import annotations

import json
import os
import time
import uuid

from config import SAVES_DIR  # noqa: E402
from .errors import SessionError  # noqa: E402


# ══════════════════════════════════════════════════════════════
# 会话标识与内部状态文件同名碰撞
# --------------------------------------------------------------
# 会话文件与每日限额状态文件（daily_limit.STATE_NAME，缺省
# saves/_ratelimit.json）同放一个 saves 目录；旧清洗放行下划线，
# 于是 session_id="_ratelimit" 与限额文件解析出同一路径：
# 删除会话 = 删除限额计数文件（限额模块按缺失文件重建 = 清零），
# 保存同名会话 = 覆盖计数结构。
#
# 做法：清洗拒绝「下划线开头」+ 排除内部文件名。
# 旧档兼容：清洗前落盘的「下划线开头但确为会话档」仍可读/删；
# 内部状态文件永不视为会话档。
# ══════════════════════════════════════════════════════════════
_INTERNAL_SESSION_STEMS = frozenset({"_ratelimit", "_daily_limits"})
_SID_ALLOWED = frozenset("_-")

# 存档 schema 版本：v2 = `core.possessions`
# 只存 entity_id、显示名由实体表投影。v0/v1 = 物品栏里是字符串名字。
# 旧档由离线迁移脚本一次性升级，
# 运行期不挂「字符串 / ID」双写或双读分支。
SAVE_SCHEMA_VERSION = 2


def _internal_session_stems() -> frozenset[str]:
    """内部状态文件名（不含 .json）+ 历史命名。daily_limit.STATE_STEM 为单源。"""
    stems = set(_INTERNAL_SESSION_STEMS)
    try:
        from . import daily_limit
        _stem = str(getattr(daily_limit, "STATE_STEM", "") or "")
        if _stem:
            stems.add(_stem)
    except Exception:  # noqa: BLE001 - 保留字兜底，不因限额模块不可用而失效
        pass
    return frozenset(stems)


def _is_internal_session_stem(stem: str) -> bool:
    return str(stem or "") in _internal_session_stems()


def _safe_session_id(session_id: str) -> str:
    """会话标识清洗：只允许字母/数字/下划线/连字符；
    拒绝空值、路径穿越、下划线开头（内部文件名统一前缀）与保留的
    内部状态文件名。通过则原样返回，否则抛 SessionError。"""
    if not session_id:
        raise SessionError("非法的会话 ID")
    safe = "".join(c for c in session_id if c.isalnum() or c in _SID_ALLOWED)
    if safe != session_id:
        raise SessionError("非法的会话 ID")
    if session_id.startswith("_") or _is_internal_session_stem(session_id):
        raise SessionError("非法的会话 ID（内部状态文件/保留名）")
    return session_id


class SessionManager:
    """负责一个进行中游戏局的全量持久化：存档 = 状态 + 历史 + 开关 + 轮次。"""

    def __init__(self, saves_dir: str | None = None,
                 migrations: tuple = ()) -> None:
        """构造注入：saves_dir / migrations。

        saves_dir=None → 全局缺省（config.SAVES_DIR，既有行为不变）；
        migrations = 旧档读时迁移链（callable(data)->data，load 时按序执行、
        逐项幂等、不回写原档）。缺省链装配在 default_services.build_session_migrations
        （mode/clock 两迁移已搬入时间流实例 coc/time_flow.py）；
        显式传 () = 无迁移（裸核心语义）。
        """
        self._saves_dir = saves_dir or SAVES_DIR
        self._migrations = tuple(migrations)
        # owner 登记簿（session_id → user_id|None）。
        # new_session 落登记 → save 写入 payload["owner"] → load 回登记；
        # 进程重启后未登记的存档以档内原值为准（_owner_from_disk 兜底，防归属被清）。
        self._owners: dict[str, str | None] = {}
        os.makedirs(self._saves_dir, exist_ok=True)

    @property
    def saves_dir(self) -> str:
        """本会话管理器的档池根目录（只读；会话外独立仓库按同一根路径定位）。

        池文件放 `<saves_dir>/npc_pool/...`，
        engine 把它随生命周期回调传给装配注入的会话仓库适配器——仓储位置
        与存档位置同源，一实例一档池（多实例 saves 通道不串）。
        """
        return self._saves_dir

    # ------------------------------------------------------
    # 新建会话
    # ------------------------------------------------------
    def new_session(self, character_data: dict, user_id: str | None = None) -> str:
        """新建会话并生成全局唯一 session_id（时间戳＋短 uuid）。
        user_id 落 owner 登记，随 save() 写入存档 payload["owner"]；
        None = 单用户缺省（旧档同形，五面校验默认通过）。"""
        session_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        self._owners[session_id] = user_id or None
        return session_id

    # ------------------------------------------------------
    # 保存 / 恢复（原子写）
    # ------------------------------------------------------
    def save(self, session_id: str, *, state_snapshot: dict, history: list[dict],
             switches: dict[str, bool], meta: dict, display: list | None = None,
             persistent: dict | None = None, session: dict | None = None) -> None:
        """存档分 persistent（跨模组层）+ session（本次模组层）两层。
        只填空结构（不传 = 空 dict 落档），写入逻辑待接入；
        两参均为可选，既有调用点（game_loop/_save_session、main.py toggle 存盘）零改动。"""
        # owner 写档——登记簿优先；未登记（进程重启后
        # 直接 save 的调用点，如 main.py toggle 存盘）保档内原值不被清。
        _owner = self._owners[session_id] if session_id in self._owners \
            else self._owner_from_disk(session_id)
        payload = {
            "session_id": session_id,
            # 存档版本字段（只加字段不做迁移；旧档读出补 0，见 _with_layers）
            # 物品栏 entity_id 迁移后新档写 2（离线迁移脚本把旧档升到 2）。
            "schema_version": SAVE_SCHEMA_VERSION,
            # 档归属（None=旧档/单用户缺省同形·五面校验默认通过）
            "owner": _owner,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "state": state_snapshot,
            "history": history,
            "display": display or [],
            "switches": switches,
            "meta": meta,
            # 两层空结构：persistent=角色档案馆/世界地基等跨模组数据；session=本次模组锚点/连续性
            "persistent": persistent if isinstance(persistent, dict) else {},
            "session": session if isinstance(session, dict) else {},
        }
        path = self._path(session_id)
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, path)
        except OSError as e:
            raise SessionError(f"存档写入失败: {e}")

    def load(self, session_id: str) -> dict:
        # 旧档兼容：清洗前写入的下划线开头会话档仍可读
        path = self._path(session_id, allow_legacy=True)
        if not os.path.exists(path):
            raise SessionError(f"存档不存在: {session_id}")
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = self._with_layers(json.load(f))
            # 读档回登记（重启后直接 save 不清归属）
            self._owners[session_id] = data.get("owner")
            return data
        except (OSError, json.JSONDecodeError) as e:
            raise SessionError(f"存档读取/解析失败: {e}")

    # ------------------------------------------------------
    # 档归属（五面校验共用查询单点）
    # ------------------------------------------------------
    def owner_of(self, session_id: str) -> str | None:
        """档归属查询：登记簿优先，未登记读档；档不存在/损坏/无 owner
        字段（旧档）→ None（=五面校验默认通过）。"""
        if session_id in self._owners:
            return self._owners[session_id]
        return self._owner_from_disk(session_id)

    def _owner_from_disk(self, session_id: str) -> str | None:
        """读档内 owner 字段（轻量单点读，不走迁移链）；异常 → None。"""
        try:
            with open(self._path(session_id, allow_legacy=True), "r", encoding="utf-8") as f:
                return json.load(f).get("owner")
        except (OSError, json.JSONDecodeError, SessionError):
            return None

    # 旧档兼容（读时补缺，不回写，落档时自然带上）：
    # - 两层键出现前的存档无两层键 → 补默认空结构；无 schema_version → 补 0
    #   （不做迁移，仅标识代际）；无 owner → 补 None（旧档默认通过）。
    #   四个 setdefault 为存档骨架中性知识，留核心。
    # - mode 补缺与 clock 转换为实例知识，已搬 coc/time_flow.py 迁移链
    #   （migrate_meta_mode / migrate_clock_date_desc，逻辑一行不改），
    #   经构造注入 migrations 按序执行。
    def _with_layers(self, data: dict) -> dict:
        data.setdefault("schema_version", 0)
        data.setdefault("persistent", {})
        data.setdefault("session", {})
        data.setdefault("owner", None)
        for _migrate in self._migrations:
            _migrate(data)
        return data

    def list_sessions(self, user_id: str | None = None) -> list[dict]:
        """档列表按归属过滤——已归属档仅本 owner 可见
        （user_id=None 的匿名/单用户面只见无主旧档，他人已归属档不外泄）；
        无主档（owner=None）对所有人可见（旧档默认通过口径，与五面一致）。"""
        out = []
        try:
            for fn in sorted(os.listdir(self._saves_dir), reverse=True):
                if not fn.endswith(".json"):
                    continue
                # 内部状态文件（限额计数等）不是会话档，明确跳过，
                # 避免「缺字段」噪声与旧档兼容面误判。
                if _is_internal_session_stem(fn[:-5]):
                    continue
                try:
                    with open(os.path.join(self._saves_dir, fn), "r", encoding="utf-8") as f:
                        data = json.load(f)
                    if data.get("owner") is not None and data.get("owner") != user_id:
                        continue  # 已归属且非本 owner：不列（只列本 owner）
                    out.append({
                        "session_id": data["session_id"],
                        "saved_at": data.get("saved_at", ""),
                        "round": data.get("meta", {}).get("round", 0),
                        "pc_name": data.get("meta", {}).get("pc_name", "?"),
                        "time_desc": data.get("meta", {}).get("time_desc", ""),
                    })
                except (OSError, json.JSONDecodeError, KeyError):
                    # 留痕：损坏存档跳过不再静默少一条（玩家存档「消失」可排查）
                    print(f"[sessions] 存档文件损坏/缺字段，列表跳过：{fn}")
                    continue
        except OSError:
            pass
        return out

    def delete(self, session_id: str) -> None:
        # 内部状态文件（限额计数等）永不作为会话删除；旧下划线会话档兼容。
        path = self._path(session_id, allow_legacy=True)
        if os.path.exists(path):
            os.remove(path)

    def _is_legacy_session_file(self, session_id: str) -> bool:
        """旧档兼容判定：仅当 saves 目录里确有一份「会话档」时放行
        清洗前写入的下划线开头标识；内部状态文件（限额计数 JSON）无
        session_id/state 键，永不判为会话档。"""
        if not session_id or _is_internal_session_stem(session_id):
            return False
        if any(c not in _SID_ALLOWED and not c.isalnum() for c in session_id):
            return False
        path = os.path.join(self._saves_dir, session_id + ".json")
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return isinstance(data, dict) and ("session_id" in data or "state" in data)
        except (OSError, json.JSONDecodeError):
            return False

    def _safe_session_id(self, session_id: str) -> str:
        """会话标识清洗单点：委托模块级 _safe_session_id。"""
        return _safe_session_id(session_id)

    def _path(self, session_id: str, *, allow_legacy: bool = False) -> str:
        # 防路径穿越 + 保留名/下划线前缀拒绝
        try:
            safe = _safe_session_id(session_id)
        except SessionError:
            if allow_legacy and self._is_legacy_session_file(session_id):
                safe = session_id
            else:
                raise
        return os.path.join(self._saves_dir, safe + ".json")
