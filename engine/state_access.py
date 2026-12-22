"""
状态写入 owner 审计（P1，只记录）与 opt-in 硬校验（P2，默认关闭）
=================================================
本模块回答「模块有没有写别人的类型」：P1 只记录、不阻断；P2 在
`STATE_OWNER_ENFORCE=1` 时按同一判定写前拒绝（缺省 0 = 不判、零行为变化）。

设计
----------------
· `current_writer`（ContextVar）：当前正在执行的写入方。模块钩子由
  ModuleBus.run_hook 设为模块名；工具执行由 game_loop 工具循环设为工具归属
  模块（gen__ 模块工具）或 None（核心/coc/trunk 工具 = engine）；其余核心
  写入（轮末守卫 / provider 结算 / new_game 等）不设 = engine。
· owner 表（OWNER_DEFAULTS）：核心状态类型（config.CORE_STATE_TYPES）→
  "engine"；模块类型 → 声明该类型的模块名（来源 = BaseModule.writes，模块经
  ModuleBus.register 登记，模块总线是唯一注册口）。同一类型被多个模块声明时，
  owner 字段取首个注册者（表的"视图"），但**每个声明者都算合法写入方**——
  声明过 writes 的模块写它不算跨模块（否则 wildcard 这类两模块共声明类型会
  产生假阳性）。
· 「声明即许可」：核心类型恒为 engine；模块在
  writes 里**显式声明**某核心类型后，该模块写它也算合法（不再记跨 owner），
  未声明的模块写核心类型仍违规。声明不改变 owner 字段（仍 engine）——它只是
  "本模块承认会写这个核心类型"的登记，补的是声明缺口而不是抢归属。
· `check_owner(state_type, writer)` → `(owner, violation)`；writer 省略/为空按
  engine 计；未注册类型保守按 engine 归属（= 不是任何模块的自留地）。
· 审计缓冲：`record_write` 只在 `config.STATE_OWNER_AUDIT=1` 时追加
  `(writer, state_type, owner, violation)`；`take_owner_audit()` 取走本轮全部
  记录。**不阻断、不改写入值**。
· P2 硬校验（`STATE_OWNER_ENFORCE=1`，缺省 0）：统一入口 `enforce_write` 与
  P1 `record_operation` 共用 `evaluate_write` 判定（engine 根 / 模块声明 /
  控制面 engine-only）。越权在写前抛 `OwnerViolation`，该次不落盘、不追加该次
  owner 审计；`STATE_OWNER_AUDIT` 可独立于 enforce 开启。

边界（刻意不做）
----------------
· P1 起全写面接审计：set_data 仍走 `observe_write` / `record_write` 四键记录；
  register_type / create_entity / update_entity / set_entity_field / delete_entity /
  add_tag / reinforce_tag / remove_tag / append_event / clear_data / write_foundation
  (layer 侧表) / set_round / reset / restore 经 `record_operation` 追加扩展记录。
  结构控制面（delete_entity / set_round / reset / restore）以 engine 归属类型审计，
  模块写记 violation；AUDIT 路径仍只记录，不阻断。
· 上表（`owner_table` / `check_owner` / `record_write`）是**模块自留地**视角；
  它回答「模块有没有写别人的类型」，不回答「同一事实有几个写者」。

声明式 owner 表（已退役，无表恒关闭）
----------------------------------------------------
上面那套「只记录」的地基原样保留。声明式 owner 表已退役：

· 没有表文件 = 无声明 = 无检查：`check_write(type, key, writer)` 对任何
  (type, key) 恒返回 role=unscoped 放行；
· P2 硬校验不再走这张退役表：`STATE_OWNER_ENFORCE=1` 的判定源是统一的
  `evaluate_write`（engine 根 / 模块声明 / 控制面 engine-only）；退役的
  `owner_declarations` / `check_write` / `_OWNER_LOG` 符号保留但不复活；
· `STATE_OWNER_AUDIT=1` 时仍走原 `record_write`：四键
  (writer, state_type, owner, violation) 形状与语义一字不变（老回归钉死了它）；
· 开关全 0 → 直接 return（不判、不记录，= 现行为）。

无表恒关闭：开关缺省 0 = 现行为（与表不存在时逐字等价）。
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterable, Iterator, Optional

import config

logger = logging.getLogger(__name__)

CORE_OWNER = "engine"

# 控制面写面：只允许 engine（不看模块 writes 声明）
CONTROL_PLANE_OPS = frozenset({"delete_entity", "set_round", "reset", "restore"})

# 当前写入方（None = 核心/引擎；模块名 = 该模块正在写）
current_writer: ContextVar[Optional[str]] = ContextVar("state_current_writer", default=None)

_MODULE_WRITES: dict[str, tuple[str, ...]] = {}
_MODULE_ORDER: list[str] = []
_OWNER_TABLE: Optional[dict[str, str]] = None
_DECLARED: dict[str, tuple[str, ...]] = {}
_AUDIT: list[dict] = []
_LOCK = threading.RLock()


# ------------------------------------------------------
# owner 表
# ------------------------------------------------------
def build_owner_table(modules: Iterable[Any]) -> dict[str, str]:
    """从模块对象序列构建 owner 表（纯函数，不写全局）。

    modules 里每项需具备 name / writes（BaseModule 协议）；核心类型恒 engine，
    模块类型归属首个声明它的模块（重复声明保持首个）。
    """
    table = {str(t): CORE_OWNER for t in (getattr(config, "CORE_STATE_TYPES", {}) or {})}
    for m in modules or ():
        name = getattr(m, "name", None)
        if not isinstance(name, str) or not name:
            continue
        for t in sorted(str(x) for x in (getattr(m, "writes", ()) or ())):
            table.setdefault(t, name)
    return table


def register_module_writes(name: str, writes: Iterable[str]) -> None:
    """模块注册时登记写入类型（ModuleBus.register 调用；同模块重复登记以最新为准）。"""
    if not isinstance(name, str) or not name:
        return
    global _OWNER_TABLE
    with _LOCK:
        _MODULE_WRITES[name] = tuple(sorted(str(t) for t in (writes or ())))
        if name in _MODULE_ORDER:
            _MODULE_ORDER.remove(name)
        _MODULE_ORDER.append(name)
        _OWNER_TABLE = None


def owner_table() -> dict[str, str]:
    """当前进程的 owner 表（只读视图；模块注册后自动重建）。

    模块类型只在首次登记时定 owner 字段（同类型多模块声明 → 首个注册者）；判定
    "是否跨模块"要看 declared_owners()（所有声明者都合法），不要只看本表。
    核心类型始终是 engine。返回的 dict 供只读消费，调用方不要就地修改。
    """
    global _OWNER_TABLE, _DECLARED
    with _LOCK:
        if _OWNER_TABLE is None:
            core_keys = {str(t) for t in (getattr(config, "CORE_STATE_TYPES", {}) or {})}
            table = {t: CORE_OWNER for t in core_keys}
            declared: dict[str, list] = {}
            for name in _MODULE_ORDER:
                for t in _MODULE_WRITES.get(name, ()):
                    declared.setdefault(t, []).append(name)
                    table.setdefault(t, name)
            # 核心类型不改变 owner 字段（恒 engine），但保留声明者集合：check_owner
            # 用它实现「声明即许可」（模块显式声明过核心类型 → 该模块写它不记违规）。
            _DECLARED = {t: tuple(v) for t, v in declared.items()}
            _OWNER_TABLE = table
        return _OWNER_TABLE


def declared_owners(state_type: str) -> tuple[str, ...]:
    """声明过该类型 writes 的模块（注册序）。未声明类型 → ()。

    核心类型也会返回声明者（供「声明即许可」判定）；owner_of 仍是 engine。
    """
    owner_table()   # 确保 _DECLARED 已建
    with _LOCK:
        return _DECLARED.get(state_type, ())


def owner_of(state_type: str) -> str:
    """某状态类型的 owner（未登记 → engine，保守语义）。"""
    return owner_table().get(state_type, CORE_OWNER)


def check_owner(state_type: str, writer: Optional[str] = None) -> tuple[str, bool]:
    """(owner, violation)。

    writer 省略/为空按 engine 计。违规判定（engine 根）：
      · 核心类型（owner=engine）→ engine 合法；模块在 writes 里显式声明过该类型
        的，该模块也合法（「声明即许可」）；未声明的模块写即违规；
      · 模块类型 → engine 合法（engine 根：核心编排者可写任意类型）；任何声明过
        writes 的模块都合法（共声明不算跨模块）；未声明的模块写即违规；
      · 未声明类型（owner=engine）→ 模块写即违规。
    owner 字段始终是"首个声明者"/核心恒 engine（展示/排序用），可能不是当前 writer；
    engine 写模块类型不改变 owner 字段与 declared_owners。
    """
    owner = owner_of(state_type)
    w = writer or current_writer.get() or CORE_OWNER
    owners = declared_owners(state_type)
    if owner == CORE_OWNER:
        # 核心类型：engine 恒合法；显式声明者合法；其余模块违规。
        return owner, (w != CORE_OWNER and w not in owners)
    # 模块类型：engine 根合法；声明者合法；其余模块违规。
    return owner, (w != CORE_OWNER and w not in (owners or (owner,)))


@contextmanager
def writer_scope(writer: Optional[str]) -> Iterator[None]:
    """临时把 current_writer 设为 writer（None = engine），退出即复位（异常也复位）。

    工具执行用（game_loop 工具循环）：handler 内的 set_data 归到工具所属模块。
    只改归属标记，不改变任何执行/异常语义。"""
    token = current_writer.set(writer)
    try:
        yield
    finally:
        current_writer.reset(token)


# ------------------------------------------------------
# 统一 owner 判定（P1 审计与 P2 硬校验共用）
# ------------------------------------------------------
def evaluate_write(op: str, state_type: str, target: str = "",
                   writer: Optional[str] = None,
                   extra: Optional[dict] = None,
                   engine_only: Optional[bool] = None) -> dict:
    """一次写入的 owner 判定（纯判定、不改状态、不抛）。

    规则（engine 根）：
      · engine 恒合法写任意类型（不改变 owner 字段/声明者集合）；
      · 模块类型：声明过 writes 的模块合法；未声明/跨模块违规；
      · 核心类型：engine 合法；显式声明该核心类型的模块合法；其余违规；
      · 控制面 op（delete_entity/set_round/reset/restore）：仅 engine，
        不因任何模块 writes 声明放行（`engine_only=True` 可显式指定）。
    `source=` 不在判定输入里：writer 只取 current_writer 显式传入。
    返回记录含 writer/state_type/owner/violation + op/target/role + extra。
    """
    w = writer or current_writer.get() or CORE_OWNER
    if engine_only is None:
        engine_only = str(op) in CONTROL_PLANE_OPS
    if engine_only:
        owner = CORE_OWNER
        violation = (w != CORE_OWNER)
    else:
        owner, violation = check_owner(state_type, w)
    if w == owner:
        role = "owner"
    elif not violation:
        role = "declared"
    else:
        role = "violation"
    rec = {
        "writer": w, "state_type": str(state_type), "owner": owner,
        "violation": bool(violation), "op": str(op),
        "target": "" if target is None else str(target), "role": role,
    }
    if extra:
        rec.update(extra)
    return rec


def enforce_write(op: str, state_type: str, target: str = "",
                  extra: Optional[dict] = None,
                  engine_only: Optional[bool] = None) -> Optional[dict]:
    """统一 owner 硬校验入口（P2，opt-in）。

    · `STATE_OWNER_ENFORCE=0`（缺省）→ 直接返回 None（不读 owner 表、零行为变化）；
    · `=1` → 按 `evaluate_write` 写前判定：越权抛 `OwnerViolation`（不追加该次
      owner 审计）；合法返回判定记录供调用方使用。
    """
    if not enforce_enabled():
        return None
    rec = evaluate_write(op, state_type, target=target, extra=extra,
                         engine_only=engine_only)
    if rec["violation"]:
        raise OwnerViolation(rec)
    return rec


# ------------------------------------------------------
# 开关
# ------------------------------------------------------
def audit_enabled() -> bool:
    """开关判读：config.STATE_OWNER_AUDIT（运行期读，测试可 patch；缺属性按关）。"""
    return bool(getattr(config, "STATE_OWNER_AUDIT", False))


# ------------------------------------------------------
# 轮级审计缓冲（只记录，不阻断）
# ------------------------------------------------------
def record_write(state_type: str, writer: Optional[str] = None) -> Optional[dict]:
    """记录一次 set_data 的写入归属。开关关 → 不记录（返回 None）。"""
    if not audit_enabled():
        return None
    w = writer or current_writer.get() or CORE_OWNER
    owner, violation = check_owner(state_type, w)
    rec = {"writer": w, "state_type": str(state_type),
           "owner": owner, "violation": bool(violation)}
    with _LOCK:
        _AUDIT.append(rec)
    return rec


def record_operation(op: str, state_type: str, target: str = "",
                     extra: Optional[dict] = None) -> Optional[dict]:
    """记录一次非 set_data 公开写面的归属（只记录，不阻断）。

    开关关 → 不记录（返回 None，不读 owner 表、不改任何状态）。
    开关开 → 以 `evaluate_write` 判定（与 P2 硬校验共用同一规则），记录四键
    (writer, state_type, owner, violation) + op / target / role + extra。
    `set_data` 仍走原 `record_write` 四键记录，形状/语义不变。
    """
    if not audit_enabled():
        return None
    rec = evaluate_write(op, state_type, target=target, extra=extra)
    with _LOCK:
        _AUDIT.append(rec)
    return rec


def take_owner_audit() -> list[dict]:
    """取走并清空本轮审计缓冲（轮末汇总用；开关关时恒 []）。"""
    with _LOCK:
        out = list(_AUDIT)
        _AUDIT.clear()
    return out


def reset_owner_registry() -> None:
    """清空模块写入登记、owner 表与审计缓冲（仅供单测隔离；运行期不调用）。"""
    global _OWNER_TABLE, _DECLARED
    with _LOCK:
        _MODULE_WRITES.clear()
        _MODULE_ORDER.clear()
        _OWNER_TABLE = None
        _DECLARED = {}
        _AUDIT.clear()
        _OWNER_LOG.clear()


# ==============================================================
# 地点族声明式 owner 表 + 可失败检查（已退役）
# ==============================================================
# 与上面「模块自留地」那套的区别：
#   · 上面：模块 writes 声明 → 判断「有没有写别人的类型」（动态、进程内注册）；
#   · 这里：判断基于一张静态 JSON 表；该表已退役，无表即无声明、无检查。

# 条目上的 role 取值
ROLE_OWNER = "owner"
ROLE_LEGACY = "legacy"
ROLE_CALL_THROUGH = "call_through"
ROLE_VIOLATION = "violation"
ROLE_UNSCOPED = "unscoped"      # 表里没声明这个 (type, key) → 不在声明范围

_DECL: Optional[dict] = None          # 声明表缓存（无表恒空；reset_declarations 可清）
_DECL_INDEX: Optional[dict] = None    # (state_type, key) → family
_OWNER_LOG: list[dict] = []           # 检查开启时的地点族写点日志（rich 记录）
_OWNER_LOG_MAX = 500                  # 环形上限：measurement 态没人每轮取走，防无界增长
_OWNER_LOCK = threading.RLock()


class OwnerViolation(RuntimeError):
    """STATE_OWNER_ENFORCE=1 时，非合法 owner/声明者的写入。"""

    def __init__(self, rec: dict):
        self.record = dict(rec or {})
        if "op" in self.record or "target" in self.record:
            target = self.record.get("target") or ""
            obj = self.record.get("state_type") or ""
            if target:
                obj = f"{obj}.{target}"
            super().__init__(
                f"状态写入越权：op={self.record.get('op')} 对象 {obj} 的 owner 是"
                f"「{self.record.get('owner')}」，本次写者"
                f"「{self.record.get('writer')}」不在 owner 规则允许的写者里。"
                f"（STATE_OWNER_ENFORCE=1 硬检查，写入未落盘）")
        else:
            fam = self.record.get("family") or "?"
            super().__init__(
                f"状态写入越权：{self.record.get('state_type')}."
                f"{self.record.get('key')} 的 owner 是「{self.record.get('owner')}」，"
                f"本次写者「{self.record.get('writer')}」不在 owner 表 "
                f"(family={fam}) 的 owner/legacy/call_through 里。"
                f"（STATE_OWNER_ENFORCE=1 硬检查，写入未落盘）")


def _read_declarations() -> dict:
    """无表恒关闭：不读任何表文件；缺表 = 无声明 = 无检查。"""
    return {"families": []}


def owner_declarations() -> dict:
    """返回并缓存声明表（无表恒空；reset_declarations 可清缓存）。"""
    global _DECL, _DECL_INDEX
    with _OWNER_LOCK:
        if _DECL is None:
            _DECL = _read_declarations()
            index = {}
            for fam in _DECL.get("families") or ():
                st = str(fam.get("state_type") or "")
                for key in fam.get("keys") or ():
                    index[(st, str(key))] = fam
            _DECL_INDEX = index
        return _DECL


def reset_declarations() -> None:
    """丢掉 owner 表缓存（仅供单测/改表后重读；运行期不调用）。"""
    global _DECL, _DECL_INDEX
    with _OWNER_LOCK:
        _DECL = None
        _DECL_INDEX = None


def enforce_enabled() -> bool:
    """开关判读：config.STATE_OWNER_ENFORCE（运行期读；缺属性按关）。"""
    return bool(getattr(config, "STATE_OWNER_ENFORCE", False))


def owner_check_active() -> bool:
    """检查是否活跃：enforce 或 audit 任一开（全 0 → 连表都不读）。"""
    return enforce_enabled() or audit_enabled()


def family_for(state_type: str, key: str = "") -> Optional[dict]:
    """按 (type, key) 精确查族；未声明 → None（= 不在声明范围）。"""
    owner_declarations()
    with _OWNER_LOCK:
        return (_DECL_INDEX or {}).get((str(state_type), str(key)))


def _writer_names(family: dict, section: str) -> list:
    out = []
    for item in family.get(section) or ():
        w = item.get("writer") if isinstance(item, dict) else item
        if isinstance(w, str) and w:
            out.append(w)
    return out


def check_write(state_type: str, key: str = "",
                 writer: Optional[str] = None) -> dict:
    """按地点族 owner 表判一次写入归属（不改任何状态、不抛）。

    返回 {declared, family, state_type, key, writer, owner, role, legacy}：
      · role=unscoped   ：(type, key) 不在表里 → 本批不管，放行；
      · role=owner      ：写者是该族 owner；
      · role=legacy     ：写者在 legacy 清单（记录 + warn，不失败）；
      · role=call_through：写者在 call_through（执行的是 owner 的写实现）；
      · role=violation  ：三者都不是。
    """
    w = writer or current_writer.get() or CORE_OWNER
    fam = family_for(state_type, key)
    if fam is None:
        return {"declared": False, "family": "", "state_type": str(state_type),
                "key": str(key), "writer": w, "owner": CORE_OWNER,
                "role": ROLE_UNSCOPED, "legacy": None}
    owner = str(fam.get("owner") or CORE_OWNER)
    if w == owner:
        role, legacy = ROLE_OWNER, None
    elif w in _writer_names(fam, "legacy"):
        role = ROLE_LEGACY
        legacy = next((i for i in fam.get("legacy") or () if isinstance(i, dict)
                       and i.get("writer") == w), {"writer": w})
    elif w in _writer_names(fam, "call_through"):
        role = ROLE_CALL_THROUGH
        legacy = next((i for i in fam.get("call_through") or () if isinstance(i, dict)
                       and i.get("writer") == w), {"writer": w})
    else:
        role, legacy = ROLE_VIOLATION, None
    return {"declared": True, "family": str(fam.get("id") or ""),
            "state_type": str(state_type), "key": str(key), "writer": w,
            "owner": owner, "role": role, "legacy": legacy}


def _warn(rec: dict) -> None:
    """legacy / call_through 写点的唯一 warn 出口（logging，可被测试捕获）。"""
    logger.warning(
        "state_owner[%s] %s.%s 由「%s」写（owner=%s，role=%s；登记在案，不失败）",
        rec.get("family"), rec.get("state_type"), rec.get("key"),
        rec.get("writer"), rec.get("owner"), rec.get("role"))


def _log_owner(rec: dict) -> None:
    """地点族写点入环形日志（上限 _OWNER_LOG_MAX；锁内追加）。"""
    with _OWNER_LOCK:
        _OWNER_LOG.append(rec)
        if len(_OWNER_LOG) > _OWNER_LOG_MAX:
            del _OWNER_LOG[:-_OWNER_LOG_MAX]


def observe_write(state_type: str, key: str = "") -> Optional[dict]:
    """`StateStore.set_data` 的 P1 审计接线点（四键缓冲；不承担 P2 硬校验）。

    · AUDIT=0 → 直接 None（不记录、零开销）；
    · AUDIT=1 → 原 `record_write` 四键记录，形状/语义不变；
    · P2 硬校验由 `StateStore.set_data` 在调用本函数前经 `enforce_write` 完成；
      退役声明式表 `check_write` 不再参与（无表恒空、不复活）。
    """
    if not audit_enabled():
        return None
    record_write(state_type)          # 四键 (writer,state_type,owner,violation)
    return None


def take_owner_log() -> list[dict]:
    """取走并清空地点族写点日志（开关全 0 时恒 []）。"""
    with _OWNER_LOCK:
        out = list(_OWNER_LOG)
        _OWNER_LOG.clear()
    return out
