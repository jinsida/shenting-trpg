# -*- coding: utf-8 -*-
"""NPC 内层池独立持久化仓库
================================================================

定位
----
把 `npc_pool` 从 StateStore 的会话快照里**拿出来**，放到每会话一个文件：

    <SAVES_DIR>/npc_pool/<session_id>/npc_pool.json

- 池正文（卡）只在这个文件里；会话快照（state.snapshot()）不再有池正文；
- 会话里只留实体侧的 `pool_card_id`（由 `coc/npc_pool.bind_pool_card` 写，
  本模块不解释语义，只提供文件的载入/落盘）；
- 落档（SessionManager.save）**不 flush 池**：绑定/补池在各自路径上立即写本
  文件，落档只存 session 快照；生产/消费不再被落档耦合。

宪法依据
-------------------------------------------------
· 分工原则（程序管客观是否，AI 管叙事应该）：本模块只做「文件 → 字典 → 文件」
  的客观持久化：读、写、原子替换、校验结构；不生成卡、不改卡内容、不判断
  卡写得好不好。
· 第一设计原则（只预设状态，不预设剧情）：池是程序资产（库存状态），存在
  会话外的独立仓库里；不是剧情，也不随叙事推进改写。
· 有序度（容忍失误、不做全覆盖防御）：无文件 = 空池（新会话/生成器关）；
  坏文件 → 读为空池并记 `last_error`，不抛、不阻断本轮；写失败才抛（写失败
  必须让调用方知道，不能假装落盘成功）。
· 剃刀原理：只做「load / store / 原子写 / 进程内锁 / 旧档迁移」五件事；
  不做跨进程锁、不做池索引、不做 UI、不做会话删除级联。
· 开关法：没有任何调用时零文件、零目录、零读写；删掉本模块即回到池进会话
  快照之前（旧档由迁移读回，见下）。
· 状态存储唯一写入：本模块不是 StateStore，不碰它的私有字段；旧档迁移
  时删 `state.typed_data["npc_pool"]` 走 StateStore 新增的公开删除面
  `clear_data`，实体 `pool_card_id` 走公开写入面 `set_entity_field`。

数据形状
--------
::

    {"version": 1,
     "session_id": "<会话标识>",
     "saved_at": "YYYY-MM-DD HH:MM:SS",
     "cards": {"inner_01": {卡 schema（见 coc/npc_pool.CARD_FIELDS）}, ...}}

- 卡 schema 由 `coc/npc_pool` 单源定义；本模块**不重复校验**卡内容，只保证
  「cards 是 dict、每张卡是 dict、card_id 与键一致」这三条结构事实；
- 文件里没有任何会话/剧情/身份之外的东西：只有 session_id（定位）、saved_at
  （排障）与 cards。

并发与原子性
------------
- 同池单写者：每会话一个 `NpcPoolStore`，内部 `threading.RLock`；
  进程内所有 load→改→store 经 `transaction()`/`put()` 串行化；
- 写文件用「同目录临时文件 + os.replace」：读者要么看到旧文件，要么看到新
  文件，不会看到半截 JSON；
- 不做跨进程锁：同一会话被两个进程同时写，后写覆盖先写——
  这是本模块明确不解决的问题。

会话绑定（谁用哪个文件）
------------------------
本模块不知道 session_id 从哪来，只接受调用方给定：
- 生产：`coc/assembly.build_default_assembly` 把 `session_store()` 适配器装进
  EngineAssembly；`engine/game_loop` 在 `_load_session` / `new_game` 两个
  生命周期点回调 `on_load` / `on_new`（协议：`(session_id, state, saves_dir)`）；
- 测试/直调：`npc_pool` 的所有读写函数只传 `state`；本模块按 state 查已绑定
  的会话仓库。未绑定（直接 new 一个 StateStore 的旧直测）→ 进程内内存池，
  仅供直测，不落文件；一旦 `attach()` 绑定会话，后续读写都走文件。

旧档兼容
----------------------
旧档把池放在 `state.typed_data["npc_pool"]` 里。`on_load` 时：
1. 先把旧表读出来；
2. 与目标会话文件合并（文件里已有的卡优先，旧表只补缺卡）；
3. 写回文件（一次）；
4. 从 StateStore 删掉旧表（`clear_data`，不双写；下次落档的快照里不再有池）；
5. 按卡侧 `bound_entity_id` 给实体补 `pool_card_id`（会话里只留 card_id）。
旧档读取失败/文件写失败 → 旧表**不删**（宁可下次再迁，不丢数据）。
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import uuid
import weakref
from typing import Any, Callable, Optional

import config  # noqa: E402  （SAVES_DIR 只读；store 不碰 StateStore）


MODULE_NAME = "npc_pool_store"
STORE_DIRNAME = "npc_pool"          # <saves>/npc_pool/<session_id>/npc_pool.json
STORE_FILENAME = "npc_pool.json"
SCHEMA_VERSION = 1

_SAFE_SID = re.compile(r"^[A-Za-z0-9_-]+$")


class NpcPoolStoreError(RuntimeError):
    """池文件读/写失败（写失败必须让调用方知道，读失败不抛）。"""


# ============================================================
# 路径与清洗
# ============================================================
def clean_session_id(session_id: Any) -> str:
    """会话标识清洗：只允许字母/数字/下划线/连字符（与 SessionManager 同口径）。

    空/非法 → ValueError（宁可不写，也不把文件写到别的会话目录）。
    """
    sid = str(session_id or "").strip()
    if not sid or not _SAFE_SID.match(sid):
        raise ValueError(f"非法的会话标识（池文件路径）：{session_id!r}")
    return sid


def _root(saves_dir: Optional[str] = None) -> str:
    return str(saves_dir or getattr(config, "SAVES_DIR", "saves") or "saves")


def store_path(session_id: Any, saves_dir: Optional[str] = None) -> str:
    """每会话池文件的绝对路径（不创建目录、不碰文件）。"""
    sid = clean_session_id(session_id)
    return os.path.join(_root(saves_dir), STORE_DIRNAME, sid, STORE_FILENAME)


# ============================================================
# 单会话仓库
# ============================================================
class NpcPoolStore:
    """一个会话的 `npc_pool.json` 读写面（进程内单写者锁 + 原子替换）。

    用法::

        store = NpcPoolStore("example_session_abc123", saves_dir)
        cards = store.cards()                  # 无文件 → {}
        store.put({"card_id": "inner_01", ...})
        store.transaction(lambda cards: cards.pop("inner_01"))
    """

    def __init__(self, session_id: Any, saves_dir: Optional[str] = None) -> None:
        self.session_id = clean_session_id(session_id)
        self.saves_dir = _root(saves_dir)
        self.path = store_path(self.session_id, self.saves_dir)
        self._lock = threading.RLock()
        self._cards: Optional[dict] = None       # None = 未从磁盘载入
        self.last_error = ""                     # 最近一次读失败（读面不抛）

    # ---------------- 读 ----------------
    def exists(self) -> bool:
        return os.path.exists(self.path)

    def _read(self) -> dict:
        if not os.path.exists(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:200]
            return {}
        if not isinstance(raw, dict):
            self.last_error = "坏池文件：顶层不是 dict"
            return {}
        raw_cards = raw.get("cards")
        if not isinstance(raw_cards, dict):
            self.last_error = "坏池文件：cards 不是 dict"
            return {}
        cards: dict = {}
        for key, card in raw_cards.items():
            if not isinstance(card, dict) or not card:
                continue
            cid = str(card.get("card_id") or key or "").strip()
            if not cid:
                continue
            item = copy.deepcopy(card)
            item["card_id"] = cid
            cards[cid] = item
        self.last_error = ""
        return cards

    def _ensure(self, force: bool = False) -> dict:
        """内部：保证 `_cards` 已载入并返回**仓库内部引用**（调用方必须深拷贝再改）。"""
        with self._lock:
            if force or self._cards is None:
                self._cards = self._read()
            return self._cards

    def load(self, force: bool = False) -> dict:
        """载入池副本（缓存；force=True 重新读盘）。无文件 = 空池。"""
        with self._lock:
            return copy.deepcopy(self._ensure(force))

    def cards(self, force: bool = False) -> dict:
        """池副本（card_id → 卡）；调用方随便改，不会污染仓库。"""
        return self.load(force=force)

    def get(self, card_id: Any) -> Optional[dict]:
        cid = str(card_id or "").strip()
        if not cid:
            return None
        with self._lock:
            card = self._ensure().get(cid)
            return copy.deepcopy(card) if isinstance(card, dict) else None

    def has(self, card_id: Any) -> bool:
        return self.get(card_id) is not None

    # ---------------- 写 ----------------
    def _write(self, cards: dict) -> None:
        """原子写（同目录 tmp + os.replace）；失败抛 NpcPoolStoreError。"""
        payload = {
            "version": SCHEMA_VERSION,
            "session_id": self.session_id,
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "cards": cards,
        }
        folder = os.path.dirname(self.path)
        tmp = self.path + f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        try:
            os.makedirs(folder, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False)
                fh.flush()
            # 原子性只由 os.replace 保证（与 SessionManager.save 同款：不做 fsync）。
            # 原子写 = tmp + os.replace；不把「落盘到磁介质」
            # 的毫秒级成本加到绑卡路径上（真机 fsync 偶发 15ms，接口判据是绑卡 0ms）。
            os.replace(tmp, self.path)
        except OSError as exc:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            raise NpcPoolStoreError(
                f"池文件写入失败（{self.path}）：{type(exc).__name__}: {exc}") from exc

    def save_cards(self, cards: dict) -> None:
        """整池覆盖写（调用方负责 load→改→save 的语义；本方法只保证原子）。"""
        if not isinstance(cards, dict):
            raise NpcPoolStoreError("池必须是 dict（card_id → 卡）")
        data = copy.deepcopy(cards)
        with self._lock:
            self._write(data)
            self._cards = data
            self.last_error = ""

    def put(self, card: dict, only_add: bool = False) -> None:
        """单卡写入（load→改→原子写，同池锁内完成）。only_add=True 撞号即 ValueError。"""
        if not isinstance(card, dict):
            raise ValueError("卡必须是 dict")
        cid = str(card.get("card_id") or "").strip()
        if not cid:
            raise ValueError("card_id 不能为空")
        item = copy.deepcopy(card)
        item["card_id"] = cid
        with self._lock:
            cards = copy.deepcopy(self._ensure())
            if only_add and cid in cards:
                raise ValueError(f"卡 '{cid}' 已存在（池只追加不改）")
            cards[cid] = item
            self._write(cards)
            self._cards = cards
            self.last_error = ""

    def transaction(self, fn: Callable[[dict], Any]) -> Any:
        """load → fn(cards) → 原子写；fn 抛异常则不写、原文件不动。"""
        with self._lock:
            cards = copy.deepcopy(self._ensure())
            result = fn(cards)
            self._write(cards)
            self._cards = cards
            self.last_error = ""
            return result

    def delete_file(self) -> bool:
        """删除本会话池文件（测试/运维用；不存在返回 False）。"""
        with self._lock:
            try:
                if os.path.exists(self.path):
                    os.remove(self.path)
                    self._cards = {}
                    return True
            except OSError:
                return False
            return False


# ============================================================
# state ↔ 会话仓库绑定（未绑定 = 直测内存池）
# ============================================================
_REG_LOCK = threading.RLock()
_STORES: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()   # state → NpcPoolStore
_FALLBACK: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()  # state → {cid: card}


def _new_store(session_id: Any, saves_dir: Optional[str]) -> NpcPoolStore:
    return NpcPoolStore(session_id, saves_dir)


def bound_store(state) -> Optional[NpcPoolStore]:
    """该 state 已绑定的会话仓库；未绑定 → None（直测内存池）。"""
    try:
        with _REG_LOCK:
            return _STORES.get(state)
    except TypeError:       # 不可弱引用的对象：当作未绑定
        return None


def bound_session(state) -> str:
    store = bound_store(state)
    return store.session_id if store is not None else ""


def attach(state, session_id: Any, saves_dir: Optional[str] = None,
           *, reload: bool = True) -> NpcPoolStore:
    """把 state 绑定到某会话的池文件（同一会话重复调用复用同一仓库）。

    会话标识变化 → 换一个新仓库（旧仓库对象不再持有；文件仍在磁盘上）。
    reload=True → 新绑定/重复绑定都强制重新读盘（读档路径要看到磁盘最新）。
    """
    sid = clean_session_id(session_id)
    with _REG_LOCK:
        old = _STORES.get(state)
        if old is not None and old.session_id == sid:
            store = old
            if saves_dir:
                store.saves_dir = _root(saves_dir)
                store.path = store_path(sid, store.saves_dir)
        else:
            store = _new_store(sid, saves_dir)
            _STORES[state] = store
            _FALLBACK.pop(state, None)      # 已归户：内存池不再单独存在
        if reload:
            store.load(force=True)
        return store


def detach(state) -> None:
    """解绑会话仓库（state 回到未绑定；不删文件、不动内存池内容）。"""
    with _REG_LOCK:
        _STORES.pop(state, None)


def begin_pending(state) -> None:
    """新局开池前：解绑旧会话 + 清空内存池（避免上一局的待写卡串到新局）。

    生成器在 `on_new_session` 第一行调用；随后 `save_card` 落在内存池，
    等 engine 在会话标识生成后回调 `on_new`（adopt）一次性写进新会话文件。
    """
    with _REG_LOCK:
        _STORES.pop(state, None)
        _FALLBACK[state] = {}


def adopt(state, session_id: Any, saves_dir: Optional[str] = None) -> NpcPoolStore:
    """新会话建立：把内存池（新局预生成的卡）并入会话文件，然后绑定。

    - 会话文件已有卡 → 文件优先，内存池只补缺卡（不覆盖）；
    - 内存池为空 → 只绑定，不建目录/不写文件（无卡 = 无文件）。
    """
    sid = clean_session_id(session_id)
    with _REG_LOCK:
        pending = _FALLBACK.get(state) or {}
        store = _new_store(sid, saves_dir)
        _STORES[state] = store
        _FALLBACK.pop(state, None)
        if pending:
            existing = store.cards(force=True)
            merged = copy.deepcopy(pending)
            merged.update(existing)         # 文件优先
            if merged != existing:
                store.save_cards(merged)
        return store


def _fallback(state) -> dict:
    try:
        with _REG_LOCK:
            return _FALLBACK.setdefault(state, {})
    except TypeError:
        return {}


def cards(state) -> dict:
    """当前 state 的整池副本（绑定会话说文件；未绑定 → 内存池）。"""
    store = bound_store(state)
    if store is not None:
        return store.cards()
    with _REG_LOCK:
        return copy.deepcopy(_fallback(state))


def get_card(state, card_id: Any) -> Optional[dict]:
    store = bound_store(state)
    if store is not None:
        return store.get(card_id)
    cid = str(card_id or "").strip()
    if not cid:
        return None
    with _REG_LOCK:
        card = _fallback(state).get(cid)
        return copy.deepcopy(card) if isinstance(card, dict) else None


def put(state, card: dict, only_add: bool = False) -> None:
    """单卡写（绑定会话 → 文件；未绑定 → 内存池）。"""
    if not isinstance(card, dict):
        raise ValueError("卡必须是 dict")
    cid = str(card.get("card_id") or "").strip()
    if not cid:
        raise ValueError("card_id 不能为空")
    store = bound_store(state)
    if store is not None:
        store.put(card, only_add=only_add)
        return
    with _REG_LOCK:
        pool = _fallback(state)
        if only_add and cid in pool:
            raise ValueError(f"卡 '{cid}' 已存在（池只追加不改）")
        pool[cid] = copy.deepcopy(dict(card, card_id=cid))


def transaction(state, fn: Callable[[dict], Any]) -> Any:
    """load → fn(cards) → 写（原子）；fn 抛异常则两边都不动。"""
    store = bound_store(state)
    if store is not None:
        return store.transaction(fn)
    with _REG_LOCK:
        pool = copy.deepcopy(_fallback(state))
        result = fn(pool)
        _FALLBACK[state] = pool
        return result


# ============================================================
# 旧档迁移（state.typed_data.npc_pool → 会话文件；不双写）
# ============================================================
LEGACY_STATE_TYPE = "npc_pool"


def migrate_legacy(state, session_id: Any = "", saves_dir: Optional[str] = None) -> dict:
    """把旧档 `state.typed_data["npc_pool"]` 迁到会话文件，并从 StateStore 删除。

    返回 `{found, imported, kept, cleared, hydrated, session_id, path, error}`：
      · found    —— 旧表卡数；
      · imported —— 本次补进文件的卡数（文件已有同号卡不覆盖）；
      · kept     —— 文件里原有卡数（含本次导入后的总数）；
      · cleared  —— 旧表是否已从 StateStore 删除（不双写）；
      · hydrated —— 按卡侧 bound_entity_id 补写实体 pool_card_id 的个数。

    边界（有序度）：
      · 没有会话仓库（未绑定/写失败）→ **不删旧表**（宁可下次再迁，不丢数据）；
      · 旧表为空/无该类型 → 零读写、零审计（开关法：无池即无行为）；
      · 迁移只搬结构，不改卡内容、不判卡好坏（分工原则）。
    """
    report = {"found": 0, "imported": 0, "kept": 0, "cleared": False,
              "hydrated": 0, "session_id": "", "path": "", "error": ""}
    try:
        snapshot = state.snapshot()
    except Exception as exc:      # noqa: BLE001 - 读不到旧表 = 无旧档可迁
        report["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return report
    typed = (snapshot.get("typed_data") or {})
    legacy = typed.get(LEGACY_STATE_TYPE)
    if not isinstance(legacy, dict) or not legacy:
        return report                    # 无旧池：零读写（不动类型表、不建文件）
    report["found"] = len(legacy)

    store = bound_store(state)
    if store is None and session_id:
        try:
            store = attach(state, session_id, saves_dir, reload=False)
        except (ValueError, OSError) as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"[:200]
            return report
    if store is None:
        report["error"] = "no_session_store"
        return report                    # 不删旧表

    try:
        existing = store.cards(force=True)
        merged = copy.deepcopy(existing)
        for cid, card in legacy.items():
            key = str((card or {}).get("card_id") or cid or "").strip() if isinstance(card, dict) else ""
            if not key or not isinstance(card, dict):
                continue
            if key not in merged:
                item = copy.deepcopy(card)
                item["card_id"] = key
                merged[key] = item
                report["imported"] += 1
        if report["imported"]:
            store.save_cards(merged)
        report["kept"] = len(merged)
        report["session_id"] = store.session_id
        report["path"] = store.path
    except (NpcPoolStoreError, OSError, ValueError) as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return report                    # 写失败不删旧表

    # 写成功 → 从 StateStore 删除旧表（公开删除面；不双写）
    try:
        state.clear_data(LEGACY_STATE_TYPE, source=MODULE_NAME)
        report["cleared"] = True
    except Exception as exc:      # noqa: BLE001 - 删不掉不致命：下次再迁
        report["error"] = f"clear_data: {type(exc).__name__}: {exc}"[:200]
        return report

    # 会话里只留 card_id：按卡侧绑定给实体补 pool_card_id（幂等，不改别的字段）
    for card in merged.values():
        eid = str(card.get("bound_entity_id") or "")
        cid = str(card.get("card_id") or "")
        if not eid or not cid or str(card.get("status")) != "bound":
            continue
        try:
            ent = state.get_entity(eid)
            if not isinstance(ent, dict):
                continue
            data = ent.get("data") or {}
            if data.get("pool_card_id"):
                continue
            state.set_entity_field(eid, "pool_card_id", cid, source=MODULE_NAME)
            report["hydrated"] += 1
        except Exception:      # noqa: BLE001 - 实体已删/坏档：跳过该张
            continue
    return report


# ============================================================
# 会话生命周期适配器（engine/game_loop 只按 duck-type 调）
# ============================================================
class NpcPoolSessionStore:
    """会话生命周期适配器：`on_load` / `on_new` 两个回调。

    协议（由 `engine/game_loop` 调用，engine 侧零 coc import）::

        on_load(session_id, state, saves_dir) -> dict
        on_new(session_id, state, saves_dir) -> dict

    - `on_load`：绑定会话文件 → 强制读盘 → 旧档迁移；
    - `on_new`：把新局内存池并入会话文件 → 旧档迁移（新局无旧表，零动作）。
    任何失败只记在返回 dict 的 error 里，不抛（读档/开局不因池文件失败而中断）。
    """

    name = MODULE_NAME

    def on_load(self, session_id: Any, state, saves_dir: Optional[str] = None) -> dict:
        out = {"event": "on_load", "session_id": str(session_id or ""),
               "attached": False, "migrated": None, "error": ""}
        try:
            attach(state, session_id, saves_dir, reload=True)
            out["attached"] = True
        except Exception as exc:      # noqa: BLE001 - 池文件绑定失败不阻断读档
            out["error"] = f"{type(exc).__name__}: {exc}"[:200]
            return out
        try:
            out["migrated"] = migrate_legacy(state)
        except Exception as exc:      # noqa: BLE001 - 迁移失败不阻断读档
            out["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out

    def on_new(self, session_id: Any, state, saves_dir: Optional[str] = None) -> dict:
        out = {"event": "on_new", "session_id": str(session_id or ""),
               "attached": False, "migrated": None, "error": ""}
        try:
            adopt(state, session_id, saves_dir)
            out["attached"] = True
        except Exception as exc:      # noqa: BLE001 - 池文件绑定失败不阻断开局
            out["error"] = f"{type(exc).__name__}: {exc}"[:200]
            return out
        try:
            out["migrated"] = migrate_legacy(state)
        except Exception as exc:      # noqa: BLE001
            out["error"] = f"{type(exc).__name__}: {exc}"[:200]
        return out


_SESSION_STORE = NpcPoolSessionStore()


def session_store() -> NpcPoolSessionStore:
    """模块级适配器单例（EngineAssembly 注入用；无状态，可共享）。"""
    return _SESSION_STORE
