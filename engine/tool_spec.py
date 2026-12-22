"""
ToolSpec 统一工具注册对象
==================================================

本模块只做两件事，**不改变任何 handler 的返回值**：

1. `ToolSpec`：把「散装注册参数」（name/description/parameters/handler/source）
   收成一个不可变对象，供 `ToolGateway.register(spec)` 与 `list_specs()` 使用。
   `gate` 字段只登记、不接执行链（门禁仍在 `modules/base_module.guarded`
   与各 handler 内）——只要求「能被枚举」，不要求接管门禁。

2. `normalize_result`：把既有 8 套成功键与 3 套错误形态归一成观测用
   `{ok, status, error, keys}`。它**只写进 `ToolGateway.last_result_normalized`**，
   原返回对象逐字原样交还调用方（行为零变化）。

约束：`engine/` 零实例 import——本模块只 import stdlib，不读 config/实例配置。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

# ---------------------------------------------------------------------------
# 既有 8 套成功键（顺序即归一优先级，来源 = 各 handler 的真实返回键）
#   registered : coc__register_clue / gen__register_entity / gen__register_content
#   updated    : gen__update_npc_state / gen__note_time_context / gen__note_location
#   bonded     : gen__bond_event
#   logged     : gen__log_imprint
#   staged     : gen__stage_major_event
#   advanced   : gen__advance_time
#   allowed    : gen__acquire_item / gen__npc_depart（结构化抽取三族）
#   ok         : gen__note_temp / trunk__* / coc__check 等
# ---------------------------------------------------------------------------
SUCCESS_KEYS: tuple[str, ...] = (
    "registered", "updated", "bonded", "logged",
    "staged", "advanced", "allowed", "ok",
)

# 观测状态里非「成功键」的三种值
STATUS_ERROR = "error"              # 错误形态②：返回值带真值 error 键
STATUS_REJECTED = "allowed"         # 错误形态③：allowed:false（status 仍记通道名）
STATUS_UNCLASSIFIED = "unclassified"  # 查询类返回：无上述任何键（未观测到失败迹象）
STATUS_RAW = "raw"                  # 非 dict 返回（网关会包 {"result": ...}，此处兜底）
STATUS_NORMALIZE_ERROR = "normalize_error"  # 归一自身异常（仅观测层兜底，不改执行）


@dataclass(frozen=True)
class ToolSpec:
    """一个受控工具的完整声明。字段与旧 `register_tool` 参数一一对应，零语义漂移。

    - `source` 缺省 "module"；旧 `register_tool` 缺省是 "trunk"，
      两者已分别保留——旧签名不改缺省，避免既有工具 source 漂移。
    - `gate` 预留：未来「网关前置门禁」回调；不接执行链，只登记。
    """

    name: str
    description: str
    parameters: dict
    handler: Callable[[dict], Any]
    source: str = "module"
    gate: Callable[..., Any] | None = None


def normalize_result(raw: Any) -> dict:
    """把 handler 返回值归一成观测用 `{ok, status, error, keys}`。

    识别（判定顺序 = 错误形态优先于成功键，因为 `allowed:false` 的返回里
    往往同时带 `registered:false`，先按错误收）：

    ① 错误形态 `error`：`raw["error"]` 为真值 → `ok=False, status="error"`,
       `error=str(raw["error"])`（工具未注册 / 参数非 JSON / schema 不符 /
       handler 抛异常被网关兜住——三类网关错误同形）。
    ② 错误形态 `allowed:false`：`ok=False, status="allowed"`,
       `error` 取 `reason` 或 `error`，都没有则空串。
    ③ 8 套成功键：按 `SUCCESS_KEYS` 顺序取第一个出现的键 →
       `status=该键名`，`ok=bool(raw[status])`。
       （`updated:false` / `advanced:false` 这类「通道在、但没生效」记为
       `ok=False,status="updated"`——通道与结果分开看，观测者不丢信息。）
    ④ 其余 dict（查询类，如 `gen__query_pc_profile`）→ `ok=True,
       status="unclassified"`（未观测到任何失败迹象）。
    ⑤ 非 dict → `ok=True, status="raw"`（原值仍由网关按旧规则包 `{"result": ...}`）。

    `keys` = 排序后的原始键名清单（dict 才有；非 dict 为 `[]`），便于人读与断言。

    错误形态①「handler 抛异常」不进本函数——异常由 `ToolGateway.execute` 的
    `except` 兜成 `{"error": ...}` 后，按形态① 曝光。
    """
    if not isinstance(raw, dict):
        return {"ok": True, "status": STATUS_RAW, "error": "", "keys": []}

    keys = sorted(raw.keys())

    # ① error 形态
    err = raw.get("error")
    if err:
        return {"ok": False, "status": STATUS_ERROR,
                "error": err if isinstance(err, str) else str(err), "keys": keys}

    # ② allowed:false 形态（显式拒绝）
    if "allowed" in raw and not raw["allowed"]:
        reason = raw.get("reason") or raw.get("error") or ""
        return {"ok": False, "status": STATUS_REJECTED,
                "error": reason if isinstance(reason, str) else str(reason),
                "keys": keys}

    # ③ 8 套成功键（按固定优先级取第一个）
    for key in SUCCESS_KEYS:
        if key in raw:
            return {"ok": bool(raw[key]), "status": key, "error": "", "keys": keys}

    # ④ 查询类返回：无成功键、也无失败迹象
    return {"ok": True, "status": STATUS_UNCLASSIFIED, "error": "", "keys": keys}
