"""
主干模块②：状态存储（不可拆卸、不可禁用）
==========================================
职责：
  - 状态存储 = 唯一事实来源，通用仓库，支持 register_type 动态注册
  - 状态存储唯一写入路径——所有状态变更必须经过统一接口，
    禁止模块自己写字典、写文件、拼 JSON
  - 全局实体 ID 与注册表——所有实体必须有全局唯一 ID
  - 数据层：实体数据 / 行为事件日志（追加式）/ 标签数据（双向查询）/ 世界地基
  - 核心状态类型冻结 + 版本号；新增走扩展（register_type）
  - 世界自洽性：程序检测引用冲突（引用不存在的实体 → 报错）
  - 事务：transaction() 上下文管理器，正常提交 / 异常回滚，不支持嵌套
"""
from __future__ import annotations

import copy
import threading
import time
from contextlib import contextmanager
from typing import Any, Optional

from .errors import StateStoreError
from . import state_access  # 只读旁挂，零写入语义
from config import CORE_STATE_TYPES, ENTITY_ID_PREFIX  # noqa: E402


class StateStore:
    """唯一事实来源。所有模块/主干对世界状态的读写必须且只能经由本类公开方法。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # ---- 类型注册表（冻结 + 扩展）----
        self._types: dict[str, dict] = {
            name: {"version": spec["version"], "desc": spec["desc"], "core": True}
            for name, spec in CORE_STATE_TYPES.items()
        }
        # ---- 实体注册表（全局唯一 ID）----
        self._entities: dict[str, dict] = {}          # id -> {id,type,data,scene_only,created_round}
        self._id_counters: dict[str, int] = {}        # 类型前缀 -> 计数器
        # ---- 标签（entity_id + tag + source + weight，双向查询）----
        self._tags: dict[str, list[dict]] = {}        # entity_id -> [tag*]
        self._tag_index: dict[str, set] = {}          # tag -> set(entity_id)
        # ---- 行为事件日志（追加式，只增不删）----
        self._events: list[dict] = []
        # ---- 通用类型化数据（world_foundation / clock / 各模块注册的扩展类型）----
        self._typed_data: dict[str, dict] = {}
        # ---- 世界地基 layer 侧表：key -> layer，缺省 "global" ----
        # 平行侧表方案：不改动地基 value 结构（value 异构：字符串/字典），全部读取方零波及。
        self._foundation_layers: dict[str, str] = {}
        # ---- 审计日志：唯一写入路径的每一次变更记录 ----
        self._audit: list[dict] = []
        self._round_no: int = 0
        # ---- 事务标记：同一时刻只允许一个事务（不支持嵌套）----
        self._in_transaction: bool = False

    # ------------------------------------------------------
    # 类型注册（核心类型冻结，新增走扩展）
    # ------------------------------------------------------
    def register_type(self, name: str, version: int = 1, description: str = "") -> None:
        """动态注册新状态类型。重复注册同名校验版本一致性；核心类型禁止覆盖。"""
        with self._lock:
            state_access.enforce_write(
                "register_type", name, target=name,
                extra={"type": name, "version": version})
            if name in self._types:
                existing = self._types[name]
                if existing["version"] != version:
                    raise StateStoreError(
                        f"状态类型 '{name}' 已存在且版本冲突（现有 v{existing['version']}，请求 v{version}）",
                        detail="核心类型冻结，禁止修改版本；请以新类型名扩展。",
                    )
                return  # 幂等注册
            self._types[name] = {"version": version, "desc": description, "core": False}
            self._typed_data.setdefault(name, {})
            self._log_audit("register_type", {"type": name, "version": version})
            state_access.record_operation(
                "register_type", name, target=name,
                extra={"type": name, "version": version})

    def list_types(self) -> dict[str, dict]:
        with self._lock:
            return {k: dict(v) for k, v in self._types.items()}

    # ------------------------------------------------------
    # 实体（四、数据层：实体数据 type + id + data）
    # ------------------------------------------------------
    def create_entity(self, etype: str, data: dict, scene_only: bool = False,
                      source: str = "program", round_no: int | None = None) -> str:
        """创建实体并分配全局唯一 ID。etype: pc/npc/item/place/unknown。"""
        with self._lock:
            state_access.enforce_write("create_entity", "entity",
                                       extra={"type": etype, "source": source})
            if etype not in ENTITY_ID_PREFIX:
                raise StateStoreError(f"未知实体类型 '{etype}'", detail=f"合法类型：{list(ENTITY_ID_PREFIX)}")
            prefix = ENTITY_ID_PREFIX[etype]
            self._id_counters[prefix] = self._id_counters.get(prefix, 0) + 1
            eid = f"{prefix}_{self._id_counters[prefix]}"
            self._entities[eid] = {
                "id": eid, "type": etype, "data": copy.deepcopy(data),
                "scene_only": scene_only,           # 场外互动实体不进入白名单/地基（6.8）
                "created_round": round_no if round_no is not None else self._round_no,
            }
            self._log_audit("create_entity", {"id": eid, "type": etype, "source": source})
            state_access.record_operation(
                "create_entity", "entity", target=eid,
                extra={"type": etype, "source": source, "scene_only": bool(scene_only)})
            return eid

    def get_entity(self, eid: str, scope: str = "default") -> Optional[dict]:
        """按 ID 读实体（scope 缺省 "default" 与历史行为一致）。
        当前引擎为单用户单域，非 default scope 暂与 default 同域存储，
        分域隔离待多用户实现（届时本签名不变，仅内部路由变化）。"""
        with self._lock:
            ent = self._entities.get(eid)
            return copy.deepcopy(ent) if ent else None

    def find_entity_by_name(self, name: str) -> Optional[dict]:
        """按名称精确查找实体（供规则引擎取技能值等）。"""
        with self._lock:
            for ent in self._entities.values():
                if ent["data"].get("core", {}).get("name") == name:
                    return copy.deepcopy(ent)
            return None

    def update_entity(self, eid: str, patch: dict, source: str = "program",
                      scope: str = "default") -> None:
        """更新实体数据（合并写入）。patch 形如 {"core": {...}} 或 {"rule": {...}}。
        scope 缺省 "default" 与历史行为一致（分域待多用户实现）。"""
        with self._lock:
            state_access.enforce_write(
                "update_entity", "entity", target=eid,
                extra={"source": source, "scope": scope})
            ent = self._entities.get(eid)
            if ent is None:
                raise StateStoreError(
                    f"引用冲突：更新不存在的实体 '{eid}'（世界自洽性检测）", detail=f"source={source}")
            patch = copy.deepcopy(patch)   # 入参隔离：写入/审计都不再引用调用方对象
            for section, fields in patch.items():
                ent["data"].setdefault(section, {})
                ent["data"][section].update(fields)
            self._log_audit("update_entity", {"id": eid, "patch": patch,
                                              "source": source, "scope": scope})
            state_access.record_operation(
                "update_entity", "entity", target=eid,
                extra={"source": source, "scope": scope,
                       "sections": sorted(str(k) for k in patch.keys())})

    def set_entity_field(self, eid: str, field: str, value: Any,
                         source: str = "program") -> None:
        """写实体 data 的**顶层单字段**（不做 section 合并）。

        会话快照里实体只多一个
        `pool_card_id`（池正文已移出 StateStore）。既有 `update_entity` 的 patch
        形状是 `{section: {字段: 值}}`，写不了顶层标量；本方法补这条唯一写入面：
        `data[field] = value`，不碰其它 section、不做合并猜测。
        """
        with self._lock:
            state_access.enforce_write(
                "set_entity_field", "entity", target=eid,
                extra={"field": str(field), "source": source})
            ent = self._entities.get(eid)
            if ent is None:
                raise StateStoreError(
                    f"引用冲突：写不存在的实体 '{eid}' 的字段 '{field}'",
                    detail=f"source={source}")
            # 入参隔离：写入内部的是深拷贝；调用方事后改 value 不反写实体。
            ent["data"][str(field)] = copy.deepcopy(value)
            self._log_audit("set_entity_field",
                            {"id": eid, "field": str(field),
                             "source": source})
            state_access.record_operation(
                "set_entity_field", "entity", target=eid,
                extra={"field": str(field), "source": source})

    def delete_entity(self, eid: str, scope: str = "default") -> None:
        """删除实体（新增预留面：当前无任何调用方，零行为影响）。
        与 remove_tag 对称的唯一写入路径删除面；级联清理该实体的全部标签，
        避免悬空引用破坏世界自洽性。实体不存在时静默忽略（幂等）。"""
        with self._lock:
            state_access.enforce_write(
                "delete_entity", state_access.CORE_OWNER, target=eid,
                extra={"scope": scope, "object_type": "entity"})
            if eid not in self._entities:
                return
            del self._entities[eid]
            for t in self._tags.pop(eid, []):
                ids = self._tag_index.get(t["tag"])
                if ids is not None:
                    ids.discard(eid)
                    if not ids:
                        self._tag_index.pop(t["tag"], None)
            self._log_audit("delete_entity", {"id": eid, "scope": scope})
            state_access.record_operation(
                "delete_entity", state_access.CORE_OWNER, target=eid,
                extra={"scope": scope, "object_type": "entity"})

    def list_entities(self, only_world: bool = True) -> list[dict]:
        """列出实体。only_world=True 时排除场外互动实体（scene_only）。"""
        with self._lock:
            return [
                {"id": e["id"], "type": e["type"], "data": copy.deepcopy(e["data"]),
                 "scene_only": e["scene_only"]}
                for e in self._entities.values() if not (only_world and e["scene_only"])
            ]

    # ------------------------------------------------------
    # 标签（entity_id + tag + source + weight，双向查询；source 预留）
    # ------------------------------------------------------
    def add_tag(self, eid: str, tag: str, source: str = "module", weight: float = 1.0) -> None:
        with self._lock:
            state_access.enforce_write(
                "add_tag", "tag", target=eid,
                extra={"tag": tag, "source": source})
            if eid not in self._entities:
                raise StateStoreError(f"引用冲突：给不存在的实体 '{eid}' 打标签")
            self._tags.setdefault(eid, [])
            if any(t["tag"] == tag for t in self._tags[eid]):
                return  # 幂等
            self._tags[eid].append({"tag": tag, "source": source, "weight": weight})
            self._tag_index.setdefault(tag, set()).add(eid)
            self._log_audit("add_tag", {"entity": eid, "tag": tag, "source": source})
            state_access.record_operation(
                "add_tag", "tag", target=eid,
                extra={"tag": tag, "source": source})

    def get_tags(self, eid: str) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._tags.get(eid, []))

    def entities_with_tag(self, tag: str) -> list[str]:
        with self._lock:
            return list(self._tag_index.get(tag, ()))

    def reinforce_tag(self, eid: str, tag: str, amount: float = 1.0, source: str = "program") -> None:
        """标签加权：已存在标签的 weight 增加 amount。
        唯一写入路径的权重修改面；标签不存在时忽略（不隐式创建）。"""
        with self._lock:
            state_access.enforce_write(
                "reinforce_tag", "tag", target=eid,
                extra={"tag": tag, "source": source})
            for t in self._tags.get(eid, []):
                if t["tag"] == tag:
                    t["weight"] = round(t["weight"] + amount, 2)
                    self._log_audit("reinforce_tag", {"entity": eid, "tag": tag, "weight": t["weight"]})
                    state_access.record_operation(
                        "reinforce_tag", "tag", target=eid,
                        extra={"tag": tag, "weight": t["weight"], "source": source})
                    return

    def remove_tag(self, eid: str, tag: str, source: str = "program") -> None:
        """标签移除（遗忘/老化接口，周期待调优）。
        唯一写入路径的删除面：模块不得私存字典绕过本接口。"""
        with self._lock:
            state_access.enforce_write(
                "remove_tag", "tag", target=eid,
                extra={"tag": tag, "source": source})
            tags = self._tags.get(eid, [])
            self._tags[eid] = [t for t in tags if t["tag"] != tag]
            if not self._tags[eid]:
                self._tags.pop(eid, None)
            if eid in self._tag_index.get(tag, set()):
                self._tag_index[tag].discard(eid)
                if not self._tag_index[tag]:
                    self._tag_index.pop(tag, None)
            self._log_audit("remove_tag", {"entity": eid, "tag": tag, "source": source})
            state_access.record_operation(
                "remove_tag", "tag", target=eid,
                extra={"tag": tag, "source": source})

    # ------------------------------------------------------
    # 行为事件日志（追加式：actor/target/action/timestamp）
    # ------------------------------------------------------
    def append_event(self, actor: str, target: str, action: str, detail: str = "") -> None:
        with self._lock:
            state_access.enforce_write(
                "append_event", "event_log", target=target,
                extra={"actor": actor, "action": action})
            self._events.append({
                "round": self._round_no, "ts": time.time(),
                "actor": actor, "target": target, "action": action, "detail": detail,
            })
            self._log_audit("append_event", {"actor": actor, "target": target, "action": action})
            state_access.record_operation(
                "append_event", "event_log", target=target,
                extra={"actor": actor, "action": action})

    def get_events(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._events[-limit:])

    # ------------------------------------------------------
    # 通用类型化数据（world_foundation / clock / 扩展类型）
    # ------------------------------------------------------
    def set_data(self, type_name: str, key: str, value: Any, source: str = "program") -> None:
        with self._lock:
            # P2 写前硬校验（ENFORCE=0 时 no-op）；越权抛 OwnerViolation，
            # 该次不落盘、不追加 owner 审计。
            state_access.enforce_write("set_data", type_name, target=key,
                                       extra={"source": source})
            if type_name not in self._types:
                raise StateStoreError(
                    f"状态类型 '{type_name}' 未注册（唯一写入路径校验）",
                    detail="请先通过 register_type 注册，禁止使用未注册类型存放状态。")
            # P1 审计（独立开关）：AUDIT=1 → 四键审计缓冲（record_write）；
            # 两个开关都 0 → observe_write 立刻返回（不读表、零开销）。
            # P2 硬校验已在上面由 enforce_write 完成（越权不会走到这里）。
            # 写入值、异常语义、_audit 日志在缺省态一律不变。
            state_access.observe_write(type_name, key)
            # 入参隔离：写入内部的是深拷贝；调用方事后改 value 不反写状态。
            self._typed_data.setdefault(type_name, {})[key] = copy.deepcopy(value)
            self._log_audit("set_data", {"type": type_name, "key": key, "source": source})

    def get_data(self, type_name: str, key: str, default: Any = None) -> Any:
        with self._lock:
            table = self._typed_data.get(type_name)
            if table is None or key not in table:
                return default
            return copy.deepcopy(table[key])

    def clear_data(self, type_name: str, source: str = "program") -> None:
        """清空某扩展类型的全部键（保留类型注册；唯一写入路径的删除面）。

        旧档 `npc_pool` 迁到独立仓库后，
        旧表要从 StateStore 删掉（不双写），而既有接口没有「删 typed_data」
        的公开面。本方法只清数据、不改类型表（类型属于进程级 schema，旧档
        恢复合并后仍在，但不再有池正文）。
        """
        with self._lock:
            state_access.enforce_write(
                "clear_data", type_name, target=type_name,
                extra={"source": source})
            table = self._typed_data.get(type_name)
            if table is None:
                return
            table.clear()
            self._log_audit("clear_data", {"type": type_name, "source": source})
            state_access.record_operation(
                "clear_data", type_name, target=type_name,
                extra={"source": source})

    def write_foundation(self, key: str, value: Any, source: str = "program",
                         layer: str = "global") -> None:
        """世界地基写入（单一事实来源，所有状态变更必须写入地基）。
        layer 缺省 "global" 与历史行为一致；
        layer 仅记入平行侧表，不改动地基 value 结构（零波及）。"""
        state_access.enforce_write(
            "write_foundation", "world_foundation", target=key,
            extra={"key": key, "layer": layer, "source": source})
        self.set_data("world_foundation", key, value, source=source)
        self._foundation_layers[key] = layer
        state_access.record_operation(
            "write_foundation", "world_foundation", target=key,
            extra={"key": key, "layer": layer, "source": source})

    def get_foundation_layer(self, key: str, default: str = "global") -> str:
        """查询地基 key 的 layer（配套只读口；未显式声明过 layer 的 key 返回默认值）。"""
        with self._lock:
            return self._foundation_layers.get(key, default)

    def list_foundation(self, layer: str | None = None) -> dict:
        """按 layer 枚举 world_foundation 的 keys。
        返回 {key: layer} 映射；layer=None → 全部 keys。
        layer 取值约定：\"module\"=本局数据（沙盒语义）/ \"global\"=跨模组数据。
        key 集以 _typed_data 实际存在为准（侧表缺失的 key 记缺省 \"global\"，
        与 get_foundation_layer 同语义）——侧表与数据池理论上同写同源，
        以数据池为基准可容忍侧表漂移，永不漏报真实存在的地基 key。
        与 get_foundation_layer 同款只读口（只读扩展，零写入语义新增）。"""
        with self._lock:
            out: dict = {}
            for key in self._typed_data.get("world_foundation", {}):
                lay = self._foundation_layers.get(key, "global")
                if layer is None or lay == layer:
                    out[key] = lay
            return out

    # ------------------------------------------------------
    # 轮次与审计
    # ------------------------------------------------------
    def set_round(self, round_no: int) -> None:
        with self._lock:
            state_access.enforce_write(
                "set_round", state_access.CORE_OWNER, target=str(round_no),
                extra={"round": round_no})
            self._round_no = round_no
            state_access.record_operation(
                "set_round", state_access.CORE_OWNER, target=str(round_no),
                extra={"round": round_no})

    def get_round(self) -> int:
        """当前轮次（只读；供工具 handler 读取事件时间戳做同轮判断）。"""
        with self._lock:
            return self._round_no

    def _log_audit(self, op: str, payload: dict) -> None:
        self._audit.append({"round": self._round_no, "ts": time.time(), "op": op, **payload})

    def audit_tail(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._audit[-limit:])

    # ------------------------------------------------------
    # 快照 / 恢复（会话管理器依赖：保存/恢复/不丢状态）
    # ------------------------------------------------------
    def reset(self) -> None:
        """清空世界数据但保留已注册的类型表（类型属于进程级 schema，冻结不随局清除）。
        新开游戏局时原地重置——保证工具处理器闭包持有的实例引用始终有效。"""
        with self._lock:
            state_access.enforce_write(
                "reset", state_access.CORE_OWNER, target="")
            self._entities.clear()
            self._id_counters.clear()
            self._tags.clear()
            self._tag_index.clear()
            self._events.clear()
            self._typed_data.clear()
            self._foundation_layers.clear()
            self._audit.clear()
            self._round_no = 0
            state_access.record_operation(
                "reset", state_access.CORE_OWNER, target="")

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "types": {k: dict(v) for k, v in self._types.items()},
                "entities": copy.deepcopy(self._entities),
                "id_counters": dict(self._id_counters),
                "tags": copy.deepcopy(self._tags),
                "tag_index": {k: sorted(v) for k, v in self._tag_index.items()},  # set→list 便于 JSON 存档
                "events": copy.deepcopy(self._events),
                "typed_data": copy.deepcopy(self._typed_data),
                "foundation_layers": dict(self._foundation_layers),
                "audit": copy.deepcopy(self._audit),
                "round_no": self._round_no,
            }

    def restore(self, snap: dict) -> None:
        with self._lock:
            state_access.enforce_write(
                "restore", state_access.CORE_OWNER, target="snapshot",
                extra={"round": snap.get("round_no", 0)})
            # 入参隔离：先深拷贝快照，写入内部的全是新对象；外部事后改 snap 不反写。
            snap = copy.deepcopy(snap)
            # 类型注册表合并：类型属于进程级 schema（reset 同哲学）。
            # 旧存档快照缺少新模块注册的扩展类型时，合并保证新模块在旧存档上可用，
            # 避免"状态类型未注册"故障降级；快照中已有类型以快照为准（冻结语义不变）。
            merged_types = dict(self._types)
            merged_types.update({k: dict(v) for k, v in snap["types"].items()})
            self._types = merged_types
            self._entities = {k: dict(v) for k, v in snap["entities"].items()}
            self._id_counters = dict(snap["id_counters"])
            self._tags = {k: [dict(t) for t in v] for k, v in snap["tags"].items()}
            self._tag_index = {k: set(v) for k, v in snap["tag_index"].items()}
            self._events = list(snap["events"])
            self._typed_data = {k: dict(v) for k, v in snap["typed_data"].items()}
            # 侧表：旧档无 foundation_layers 键时回退空表（全部 key 缺省 "global"，语义不变）
            self._foundation_layers = dict(snap.get("foundation_layers", {}))
            self._audit = list(snap["audit"])
            self._round_no = snap.get("round_no", 0)
            state_access.record_operation(
                "restore", state_access.CORE_OWNER, target="snapshot",
                extra={"round": self._round_no})

    # ------------------------------------------------------
    # 事务（上下文管理器：正常提交 / 异常回滚；不支持嵌套）
    # ------------------------------------------------------
    @contextmanager
    def transaction(self):
        """把一段状态变更包成原子操作（进入时深拷贝快照，退出时提交或回滚）。

        语义：
          · 进入时对全部状态做深拷贝快照（entities / id_counters / tags /
            tag_index / typed_data / events / foundation_layers / round_no /
            audit / types），快照与内部互不共享可变对象；
          · 正常退出 = commit：保留事务内全部写入，追加一条
            ``transaction_commit`` 审计；
          · 异常退出 = rollback：恢复进入前状态，**事务期间新增的审计一并丢弃**
            （审计属于状态的一部分，保留会留下“写过但没发生”的假记录），
            再追加一条 ``transaction_rollback`` 审计；异常原样继续抛；
          · 事务边界记帐（commit/rollback 审计，以及回滚时的 restore）由引擎内部执行，
            owner 审计固定 writer=engine；事务体内各写面仍按进入时的 current_writer 判定；
          · 不支持嵌套：已处于事务中再进入直接抛 ``StateStoreError``。
        读写接口与事务外行为不变；事务只保护 StateStore 状态，不覆盖文件/会话层。
        """
        with self._lock:
            if self._in_transaction:
                raise StateStoreError(
                    "事务不支持嵌套：已有事务正在进行中",
                    detail="嵌套会让回滚边界不可判定；请复用外层事务，或在提交后再开启新事务。")
            snap = self.snapshot()
            self._in_transaction = True
        try:
            yield self
        except BaseException as exc:
            with self._lock:
                self._in_transaction = False
                # 回滚恢复 + rollback 记录是引擎事务边界记帐，不继承调用方模块的 ambient writer。
                with state_access.writer_scope(state_access.CORE_OWNER):
                    self.restore(snap)   # 状态 + 审计一并回到进入前
                    self._log_audit("transaction_rollback", {"error": type(exc).__name__})
                    state_access.record_operation(
                        "transaction_rollback", state_access.CORE_OWNER, target="rollback",
                        extra={"error": type(exc).__name__})
            raise
        else:
            with self._lock:
                self._in_transaction = False
                self._log_audit("transaction_commit", {})
                # commit 记录是引擎事务边界记帐，不继承调用方模块的 ambient writer。
                with state_access.writer_scope(state_access.CORE_OWNER):
                    state_access.record_operation(
                        "transaction_commit", state_access.CORE_OWNER, target="commit")
