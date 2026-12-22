"""
主干模块⑤：工具调用网关（不可拆卸、不可禁用）
==============================================
职责：
  - AI 只能调用注册过的工具
  - 通信原语：register_tool（注册受控工具）、validate_ai_output（验证 AI 输出）
  - 网关是状态"写入路径"的一部分——AI 对世界的影响必须经由受控工具落地
  - 网关 + 输出 schema 校验路径必须从第一天就走通
  - 工具注册表支持动态注册，命名空间前缀（trunk/rule/module 来源标识）
"""
from __future__ import annotations

import copy
import json
import os
from typing import Any, Awaitable, Callable

import jsonschema

from .errors import ToolValidationError
from .settings import (FORMAT_GUARD_SYMBOLS, SENSITIVE_HARD_MARKERS,  # noqa: E402  （机制词表核心缺省直读，核心函数不读实例配置）
                       SENSITIVE_HARD_TERMS, SENSITIVE_WARN_WORDS)
from .tool_spec import ToolSpec, normalize_result  # noqa: E402  （ToolSpec 统一注册 + 结果观测；只 import stdlib 依赖，无循环 import）
from .round_contract import ToolIntent  # noqa: E402  （轮级意图生命周期；纯数据对象）
from . import tool_proposal  # noqa: E402  （工具两阶段提案/提交；TOOL_TWO_PHASE_ENABLED=1 才进入）
from . import round_scope as _round_scope  # noqa: E402  （工具执行期的本轮原文作用域：提案时证据校验用）

# 工具开关：
#   1（缺省）= 旧签名注册内部顺带构造 ToolSpec；execute 额外记 last_result_normalized。
#   0       = 完全旧路径：旧签名注册不构造 ToolSpec、不做归一、last_result_normalized
#             恒 None；_tools 结构与 execute 返回逐字同旧。
#             （唯一例外：显式 `register(ToolSpec)` 是新入口，主动调用仍登记——
#               否则新 API 在关态静默失效更难查；旧调用面零感知。）
# 读 env 而非 config：本模块属 engine/ 核心（零实例 import），且便于运行期回退。
TOOL_SPEC_ENV = "TOOL_SPEC_ENABLED"


def tool_spec_enabled() -> bool:
    """开关判读：`TOOL_SPEC_ENABLED=0` → False（旧路径），其余/缺省 → True。"""
    return os.environ.get(TOOL_SPEC_ENV, "1").strip() != "0"


# ---------------------------------------------------------------------------
# 统一延迟效果（deferred effect）
# ---------------------------------------------------------------------------
# 可延迟失败 reason（时序类：工具先跑、entity_scan 后登记）：
#   item_not_registered / item_not_in_scene / place_not_registered
# 只在 ENTITY_SCAN 开态入队（关态零排队，旧行为逐字不变）；ToolIntent 记录
# 工具名 + 参数 + session/round + 状态。entity_scan 可在登记后兼容触发重放，
# game_loop 的 S5 必须再统一兜底：扫描跳过/失败也能结算，换轮/换会话则 expired。
# 重放期间不重复入队、重放失败不再入队（不循环）。
# 依据宪法：分工原则（时序失败由统一程序机制纠正，不写按工具名的专用重试）/
# 有序度（失败只记报告、不循环、不阻断本轮）/ 剃刀（一个队列替代多套专用队列）/
# 开关法（ENTITY_SCAN 关态不入队，零行为变化）。
DEFERRED_REASONS = frozenset((
    "item_not_registered",
    "item_not_in_scene",
    "place_not_registered",
))


def _result_success(result: dict) -> bool:
    """意图结果口径：显式拒绝/失败不是成功，其余仍兼容旧的“无 error”。"""
    if not isinstance(result, dict) or result.get("error"):
        return False
    return str(result.get("status") or "").strip().lower() not in {
        "rejected", "failed", "error",
    }


def _deferred_queue_enabled() -> bool:
    """仅 ENTITY_SCAN 开态需要排队（运行时读 config，测试可 patch）。"""
    try:
        import config as _cfg
    except Exception:      # noqa: BLE001 - 无实例配置按关态（不排队，零行为）
        return False
    return bool(getattr(_cfg, "ENTITY_SCAN_ENABLED", False))


class ToolGateway:
    """AI 与程序之间唯一的受控通道：注册 → 校验 → 执行 → 回填结果。"""

    def __init__(self) -> None:
        # name -> {name, source, description, parameters, handler}
        self._tools: dict[str, dict] = {}
        # name -> ToolSpec（与 _tools 同步；开关 0 时旧签名注册不写这里）
        self._specs: dict[str, ToolSpec] = {}
        # 观测：最近一次 execute 的归一结果 {ok,status,error,keys}（不替代返回）
        self.last_result_normalized: dict | None = None
        # 统一延迟效果队列：ToolIntent.deferred_record() 的兼容视图。
        self._deferred: list[dict] = []
        # 重放进行中：期间 execute 失败不再入队（不重复入队/不循环）。
        self._deferred_replaying: bool = False
        self._active_replay_intent: str = ""
        # 轮级意图账本：只存当前 gateway 实例；轮末/换轮把未结算项置 expired。
        self._intents: list[ToolIntent] = []
        self._session_id: str = ""
        self._round_no: int | None = None
        # name -> 归属模块名。
        # 只读旁路（唯一消费方 = game_loop 工具循环给 current_writer 取值）；
        # 不进 _tools 字典，故 list_tools()/openai_tools() 形状不变。
        self._tool_owners: dict[str, str] = {}
        # ---- 工具两阶段（P1；TOOL_TWO_PHASE_ENABLED=1 才进入）----
        # name -> write_mode（缺省 direct；只有显式声明 proposal 且开关开才提案分派）
        self._write_modes: dict[str, str] = {}
        # 轮内工具调用序号（幂等键的 call_seq；重放复用原 intent 的序号）
        self._call_seq: int = 0
        self._intent_seq: dict[str, int] = {}
        # 当前轮提案作用域（内存；轮末/回滚/提交完成后清理）
        self._proposal_scope: Any = None
        self._last_proposal_scope: Any = None
        self.last_commit_report: Any = None
        # 资源写者通道（rules）：Engine 在 rules 装配后注入，begin_proposal_scope
        # 传给 ProposalScope，提交段 apply_event 透传给 coc.event_apply
        # （缺省 None：不注入 → 未迁移的工具/测试行为不变）。
        self._rules: Any = None
        # 本轮工具义务（强制 tool_choice）：模块声明 → game_loop 首个模型调用
        # 一次性取用；轮末/换轮清空（begin_round/close_round）。None = 无义务，
        # 旧调用不传 tool_choice（开关法：无声明时零行为变化）。
        self._required_tool: str | None = None

    # ------------------------------------------------------
    # 轮级 ToolIntent 生命周期
    # ------------------------------------------------------
    def _intent(self, intent_id: str) -> ToolIntent | None:
        return next((x for x in self._intents if x.intent_id == intent_id), None)

    def _expire_deferred(self) -> list[dict]:
        expired: list[dict] = []
        kept: list[dict] = []
        for row in self._deferred:
            intent = self._intent(str(row.get("_intent_id") or ""))
            if intent is None:
                # 兼容外部手工构造的旧队列行：丢弃但不伪造工具结果。
                expired.append(dict(row, status="expired"))
                continue
            if intent.status != "deferred":
                continue
            intent.status = "expired"
            expired.append(intent.public())
        self._deferred = kept
        return expired

    def begin_round(self, *, session_id: str, round_no: int) -> dict:
        """开启真实轮次；旧轮未结算 intent 全部 terminal=expired。

        每次 process_round 只调用一次。返回过期报告，调用方负责 trace；不直接写
        StateStore，避免引擎核心持有 COC 类型。
        """
        if tool_proposal.two_phase_enabled():
            if self._proposal_scope is not None:
                self.rollback_proposals(restore=True)
            self._call_seq = 0
            self._intent_seq.clear()
        # 换轮清除上一轮残留的工具义务（模块 on_player_input 在本函数之后声明
        # 本轮义务，所以不会误清本轮新声明）。
        self._required_tool = None
        expired = self._expire_deferred()
        self._session_id = str(session_id or "")
        self._round_no = int(round_no)
        self._active_replay_intent = ""
        return {"expired": len(expired), "results": expired}

    def bind_round(self, *, session_id: str = "", round_no: int) -> None:
        """给旧直调/扫描调用补绑轮次；不覆盖引擎已绑定的 session。"""
        r = int(round_no)
        if self._round_no is None:
            self._round_no = r
            self._session_id = str(session_id or self._session_id or "")
        for intent in self._intents:
            if intent.status == "deferred":
                intent.bind(session_id=self._session_id, round_no=r)
        for row in self._deferred:
            intent = self._intent(str(row.get("_intent_id") or ""))
            if intent is not None:
                row.update(intent.deferred_record())

    def close_round(self, *, session_id: str, round_no: int) -> dict:
        """轮末兜底：仍未结算的 deferred 不得泄漏到下一 session/round。"""
        if (tool_proposal.two_phase_enabled()
                and self._proposal_scope is not None
                and self._proposal_scope.status == "open"):
            # 未提交的提案作用域在轮末丢弃（已提交的保留到存档确认后清理）
            self.rollback_proposals(restore=False)
        # 轮末清除工具义务：未取用的强制不得泄漏到下一轮。
        self._required_tool = None
        expired = self._expire_deferred()
        return {"round": int(round_no), "session_id": str(session_id or ""),
                "expired": len(expired), "results": expired}

    def intent_snapshot(self) -> list[dict]:
        """测试/轨迹只读视图；不暴露可变内部对象。"""
        return [x.public() for x in self._intents]

    def _start_intent(self, name: str, args: dict) -> ToolIntent:
        if self._deferred_replaying and self._active_replay_intent:
            intent = self._intent(self._active_replay_intent)
            if intent is not None:
                intent.attempts += 1
                return intent
        intent = ToolIntent(tool=name, args=args, session_id=self._session_id,
                            round_no=self._round_no)
        intent.attempts = 1
        self._intents.append(intent)
        if tool_proposal.two_phase_enabled():
            self._call_seq += 1
            self._intent_seq[intent.intent_id] = self._call_seq
        return intent

    @staticmethod
    def _finish_intent(intent: ToolIntent, result: dict) -> None:
        intent.result = copy.deepcopy(result)
        intent.status = "applied" if _result_success(result) else "rejected"

    # ------------------------------------------------------
    # 动态注册（主干通用工具 / 规则专属工具 / 模块工具共用入口）
    # ------------------------------------------------------
    def register_tool(self, name: str, description: str, parameters: dict,
                      handler: Callable[[dict], Any], source: str = "trunk") -> None:
        """注册受控工具。命名规范：来源前缀 + 双下划线，如 coc__check / gen__register_entity。

        签名/异常/缺省 source 逐字不变（这是 26 模块 + coc/ + game_loop 的
        唯一注册入口）。开关开时内部构造 ToolSpec 走 `register(spec)`；
        开关 0 时走下方原样旧路径（零 spec 构造）。"""
        if not re_ok_name(name):
            raise ToolValidationError(
                f"工具名 '{name}' 不合法（需形如 xxx__yyy 的命名空间前缀格式）")
        if name in self._tools:
            raise ToolValidationError(f"工具 '{name}' 已注册，禁止重复注册")
        _owner = getattr(handler, "_state_owner", None)
        if _owner:
            self._tool_owners[name] = str(_owner)
        if tool_spec_enabled():
            self.register(ToolSpec(name=name, description=description,
                                   parameters=parameters, handler=handler,
                                   source=source))
            return
        # ---- 开关 0：旧路径逐字保留（唯一写入 _tools，无 ToolSpec、无归一）----
        self._tools[name] = {
            "name": name, "source": source, "description": description,
            "parameters": parameters, "handler": handler,
        }

    def register(self, spec: ToolSpec) -> None:
        """新入口：整对象注册（显式调用，不受开关约束）。

        校验口径与 `register_tool` 一致（名字格式 / 重复注册），异常类型与文本同款；
        写入 `_tools` 的字典与旧路径逐字同形（name/source/description/parameters/
        handler 五键，顺序同旧），所以 `list_tools()/openai_tools()/execute` 读到的
        结构零变化。"""
        if not isinstance(spec, ToolSpec):
            raise ToolValidationError(
                f"register() 只接受 ToolSpec，收到 {type(spec).__name__}")
        if not re_ok_name(spec.name):
            raise ToolValidationError(
                f"工具名 '{spec.name}' 不合法（需形如 xxx__yyy 的命名空间前缀格式）")
        if spec.name in self._tools:
            raise ToolValidationError(f"工具 '{spec.name}' 已注册，禁止重复注册")
        _owner = getattr(spec.handler, "_state_owner", None)
        if _owner:
            self._tool_owners[spec.name] = str(_owner)
        self._tools[spec.name] = {
            "name": spec.name, "source": spec.source, "description": spec.description,
            "parameters": spec.parameters, "handler": spec.handler,
        }
        self._specs[spec.name] = spec

    def unregister_tool(self, name: str) -> None:
        self._tools.pop(name, None)
        self._specs.pop(name, None)
        self._tool_owners.pop(name, None)
        self._write_modes.pop(name, None)
        if self._required_tool == name:
            self._required_tool = None

    def set_tool_write_mode(self, name: str, mode: str) -> None:
        """声明工具写入模式（``direct`` 缺省 / ``proposal`` 提案模式）。

        只登记声明，不注册/注销工具、不改参数 schema 与 AI 可见面；开关 0 时
        声明不生效（execute 走旧路径）。"""
        mode = str(mode or "direct").strip().lower()
        if mode not in ("direct", "proposal"):
            raise ToolValidationError(
                f"工具 '{name}' 的 write_mode 只能是 direct/proposal，收到 {mode!r}")
        self._write_modes[str(name)] = mode

    def write_mode_of(self, name: str) -> str:
        return self._write_modes.get(str(name), "direct")

    def set_rules(self, rules: Any) -> None:
        """注入资源写者通道（rules）；Engine 在 rules 装配后调用。

        只保存引用，不注册/注销工具、不改参数与执行语义；未注入保持 None。"""
        self._rules = rules

    def get_rules(self) -> Any:
        """只读取回已注入的 rules 通道（未注入 → None）。"""
        return self._rules

    # ------------------------------------------------------
    # 工具两阶段提案作用域（P1；仅 TOOL_TWO_PHASE_ENABLED=1）
    # ------------------------------------------------------
    def current_proposal_scope(self):
        return self._proposal_scope

    def begin_proposal_scope(self, *, session_id: str, round_no: int, state: Any):
        if self._proposal_scope is not None:
            tool_proposal.rollback_scope(self._proposal_scope, restore=False)
            self._last_proposal_scope = self._proposal_scope
            self._proposal_scope = None
        if not tool_proposal.two_phase_enabled():
            return None
        scope = tool_proposal.ProposalScope(
            session_id=str(session_id or ""), round_no=int(round_no), state=state,
            rules=self._rules)
        self._proposal_scope = scope
        return scope

    def commit_proposals(self, *, state: Any = None, final_text: str = "",
                         decision: bool = True, persist: Any = None):
        """S6 提交口：把当前作用域提案提交到 StateStore；返回 RoundCommitReport。"""
        scope = self._proposal_scope
        if not tool_proposal.two_phase_enabled() or scope is None:
            return None
        report = tool_proposal.commit_round(
            scope, final_text, decision=decision,
            state=state if state is not None else scope.state, persist=persist)
        self.last_commit_report = report
        self._last_proposal_scope = scope
        return report

    def rollback_proposals(self, *, restore: bool = True):
        scope = self._proposal_scope
        if scope is None:
            return None
        report = tool_proposal.rollback_scope(scope, restore=restore)
        self.last_commit_report = report
        self._last_proposal_scope = scope
        self._proposal_scope = None
        return report

    def finish_proposal_scope(self) -> None:
        """存档成功后确认本轮提案作用域退场（未提交的按回滚清理）。"""
        scope = self._proposal_scope
        if scope is None:
            return
        if scope.status == "open":
            self.rollback_proposals(restore=False)
            return
        self._last_proposal_scope = scope
        self._proposal_scope = None

    def _proposal_dispatch_active(self, name: str) -> bool:
        scope = self._proposal_scope
        return (tool_proposal.two_phase_enabled()
                and scope is not None and scope.status == "open"
                and self.write_mode_of(name) == "proposal")

    def _begin_proposal(self, name: str, args: dict, intent: ToolIntent):
        if not self._proposal_dispatch_active(name):
            return None
        seq = self._intent_seq.get(intent.intent_id)
        if seq is None:
            seq = self._call_seq
        return tool_proposal.ProposalBuilder(
            self._proposal_scope, tool=name, intent_id=intent.intent_id,
            args=args if isinstance(args, dict) else {},
            writer=self.writer_of(name) or "", call_seq=int(seq or 0),
            draft_text=_round_scope.get_text())

    def _finish_proposal(self, builder, result: dict) -> dict:
        if not _result_success(result) or not builder.ops:
            return result
        draft = builder.draft_text
        for quote in builder.evidence_quotes:
            if not quote or quote not in draft:
                return {"error": "evidence_not_in_text",
                        "reason": "evidence_not_in_text"}
        proposal = builder.build()
        builder.scope.add_proposal(proposal)
        return result

    # ------------------------------------------------------
    # 钩子提案通道（S4/S5 最小切口：仅 on_round_end；仅开关开 + 作用域 open）
    # ------------------------------------------------------
    def begin_hook_proposal(self, *, module: str, hook: str):
        """为一次模块钩子创建提案 builder（当前提案作用域存在时）。

        与工具提案共用同一 ProposalScope / commit_round；只在
        TOOL_TWO_PHASE_ENABLED=1 且当前作用域 open 时返回 builder，
        开关 0 / 无作用域 → None（钩子旧路径逐字不变；开关法）。
        tool / intent_id / writer / call_seq 均按钩子调用唯一：
        · tool = ``hook__<module>__<hook>``；
        · intent_id = ``hook:<module>:<hook>:r<round>:<call_seq>``；
        · writer = 模块名（owner 审计）；
        · call_seq 与工具调用共用同一计数器，每次钩子调用递增，幂等键不撞车。
        只创建 builder，不执行钩子；登记提案由 finish_hook_proposal 做。
        """
        if not tool_proposal.two_phase_enabled():
            return None
        scope = self._proposal_scope
        if scope is None or scope.status != "open":
            return None
        mod = str(module or "").strip()
        hook_name = str(hook or "").strip()
        if not mod or not hook_name:
            return None
        self._call_seq += 1
        seq = self._call_seq
        return tool_proposal.ProposalBuilder(
            scope, tool=f"hook__{mod}__{hook_name}",
            intent_id=f"hook:{mod}:{hook_name}:r{int(scope.round_no)}:{seq}",
            args={"module": mod, "hook": hook_name},
            writer=mod, call_seq=seq,
            draft_text=_round_scope.get_text())

    def finish_hook_proposal(self, builder):
        """钩子执行后收口：有 ops → build 并登记到同一作用域；无 ops → 不改作用域。

        证据（system_record）由调用方在收口前按钩子契约追加；本方法不伪造证据、
        不直接写 StateStore，提交仍由既有 commit_round 统一做。
        """
        if builder is None or not builder.ops:
            return builder
        builder.scope.add_proposal(builder.build())
        return builder

    def writer_of(self, name: str) -> str | None:
        """工具归属模块（owner 审计用）：模块经 ctx.ai.register_tool 注册的工具
        带 BaseModule 打的 `_state_owner` 标记 → 返回模块名；核心/coc/trunk 工具无标记 →
        None（= 由调用方按 engine 计）。只读旁路，不参与注册/执行语义。"""
        return self._tool_owners.get(name)

    def set_tool_owner(self, name: str, owner: str | None) -> None:
        """显式标注工具归属模块。

        只写 `_tool_owners` 这张旁路表：不注册/不注销工具，不碰 `_tools`/`_specs`，
        不改参数校验、执行、返回与事件——`list_tools()/openai_tools()/execute` 零感知。
        用途：「由核心注册、但语义上属某模块域」的工具（如 game_loop 注册的
        gen__note_time_context / gen__note_location 写 time_flow 的 clock）在注册后
        声明归属，使 owner 审计把 handler 内的 set_data 归到该模块。
        owner 为空 → 清除标注（回退到注册时 `_state_owner` 的既有语义）。
        唯一消费者仍是 `writer_of()`（game_loop 工具循环的 writer_scope）。"""
        if owner:
            self._tool_owners[name] = str(owner)
        else:
            self._tool_owners.pop(name, None)

    def list_specs(self) -> list[ToolSpec]:
        """按注册顺序返回 ToolSpec 清单（工具清单可枚举）。
        开关 0 时旧签名注册不产生 spec，清单为空；显式 register(spec) 仍在此列出。"""
        return list(self._specs.values())

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    # ------------------------------------------------------
    # 工具义务（本轮强制调用）：模块声明，game_loop 首跳一次性取用
    # ------------------------------------------------------
    def require_tool(self, name: str) -> None:
        """登记本轮必须调用的工具（仅允许已注册工具）。

        只做客观登记：工具名必须已在 `_tools` 注册，否则抛
        `ToolValidationError`（不静默忽略、不改任何状态）。同一轮已有另一
        义务时同样拒绝——两个强制无法同时一次性取用，不静默覆盖丢失其一；
        重复声明同一工具为幂等。义务只在本轮有效，轮末/换轮清空。"""
        tool_name = str(name or "")
        if not self.has_tool(tool_name):
            raise ToolValidationError(
                f"工具 '{tool_name}' 未注册，不能声明工具义务")
        if self._required_tool is not None and self._required_tool != tool_name:
            raise ToolValidationError(
                f"本轮已有工具义务 '{self._required_tool}'，"
                f"不能再声明 '{tool_name}'（不静默覆盖）")
        self._required_tool = tool_name

    def take_required_tool(self) -> str | None:
        """一次性取用本轮工具义务：返回工具名并清空；无义务返回 None。

        game_loop 只在主工具循环首个模型调用取用一次——义务不会在后续跳
        重复强制，也不会泄漏到下一轮。"""
        name = self._required_tool
        self._required_tool = None
        return name

    def required_tool(self) -> str | None:
        """只读窥视当前未取用的义务（测试/诊断用，不消费）。"""
        return self._required_tool

    def list_tools(self) -> list[dict]:
        return [{k: v for k, v in t.items() if k != "handler"} for t in self._tools.values()]

    # ------------------------------------------------------
    # 输出为 OpenAI 兼容 tools 协议（DeepSeek 兼容）
    # ------------------------------------------------------
    def openai_tools(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t["description"],
                    "parameters": t["parameters"],
                },
            }
            for t in self._tools.values()
        ]

    # ------------------------------------------------------
    # 执行：schema 校验 → handler（同步或异步）
    # ------------------------------------------------------
    _NO_RAW = object()   # 哨兵：未单独传入 handler 原始返回（此时观测对象 = 返回 dict 本身）

    def _observe(self, result: dict, raw=_NO_RAW) -> dict:
        """观测层：开关开时把结果归一写入 `last_result_normalized`，**原对象原样返回**。

        归一对象优先取 `raw`（handler 的原始返回，含非 dict 的裸值），否则取
        `result`（网关错误 dict）。归一失败只影响观测（记 normalize_error），绝不
        影响执行返回值——观测层不允许改变行为（仅用于观测，不改返回值）。
        开关 0 时本函数不写任何东西（`last_result_normalized` 保持 None）。"""
        if tool_spec_enabled():
            value = result if raw is self._NO_RAW else raw
            try:
                self.last_result_normalized = normalize_result(value)
            except Exception as e:  # noqa: BLE001  观测层兜底：绝不外抛
                self.last_result_normalized = {
                    "ok": False, "status": "normalize_error",
                    "error": f"{type(e).__name__}: {e}", "keys": []}
        return result

    async def execute(self, name: str, arguments: str | dict) -> dict:
        """执行 AI 请求的工具调用。校验失败会返回 error 结果（交还 AI 自行修正），不抛出。

        返回对象逐字同旧（handler 的 dict 原对象透传、非 dict 仍包
        `{"result": ...}`、四类网关错误文本不变）；只多一个观测副作用
        `last_result_normalized`（可关）。"""
        raw_args = arguments if isinstance(arguments, dict) else {}
        intent = self._start_intent(name, raw_args)
        tool = self._tools.get(name)
        if tool is None:
            result = {"error": f"工具 '{name}' 未注册。AI 只能调用注册过的工具，请改用可用工具或继续叙事。"}
            self._finish_intent(intent, result)
            return self._observe(result)
        # 1) 参数 JSON 解析
        if isinstance(arguments, str):
            try:
                args = json.loads(arguments) if arguments.strip() else {}
            except json.JSONDecodeError as e:
                result = {"error": f"工具参数不是合法 JSON：{e}"}
                self._finish_intent(intent, result)
                return self._observe(result)
        else:
            args = arguments
        intent.args = copy.deepcopy(args) if isinstance(args, dict) else {}
        # 2) schema 校验（输出必须经过 schema 校验）
        try:
            jsonschema.validate(instance=args, schema=tool["parameters"])
        except jsonschema.ValidationError as e:
            result = {"error": f"工具 '{name}' 参数校验失败：{e.message}（schema 路径：{'/'.join(map(str, e.absolute_path))}）"}
            self._finish_intent(intent, result)
            return self._observe(result)
        # 3) 执行
        _builder = None
        try:
            _builder = self._begin_proposal(name, args, intent)
            if _builder is not None:
                with tool_proposal.bind_builder(_builder):
                    result = tool["handler"](args)
                    if hasattr(result, "__await__"):
                        result = await result
            else:
                result = tool["handler"](args)
                if hasattr(result, "__await__"):
                    result = await result
            if isinstance(result, dict):
                if _builder is not None:
                    result = self._finish_proposal(_builder, result)
                self._finish_intent(intent, result)
                self._record_deferred_failure(name, args, result, intent=intent)
                return self._observe(result)
            # 非 dict：返回仍包 {"result": ...}（旧行为），但观测对象 = handler 原始返回
            wrapped = {"result": result}
            self._finish_intent(intent, wrapped)
            return self._observe(wrapped, raw=result)
        except Exception as e:  # 工具内部错误也以结果形式回填，保证对话不中断
            result = {"error": f"工具 '{name}' 执行失败：{type(e).__name__}: {e}"}
            self._finish_intent(intent, result)
            return self._observe(result)

    def _record_deferred_failure(self, name: str, args: dict, result: dict,
                                 *, intent: ToolIntent) -> None:
        """只记录三个既定时序原因；意图/队列共用同一身份，不改变返回值。"""
        if self._deferred_replaying:
            return
        reason = str(result.get("reason") or "").strip()
        if reason not in DEFERRED_REASONS or not _deferred_queue_enabled():
            return
        try:
            intent.status = "deferred"
            row = intent.deferred_record()
            row["reason"] = reason
            self._deferred.append(row)
        except Exception:      # noqa: BLE001 - 入队失败保持原拒绝语义
            intent.status = "rejected"

    async def replay_deferred(self, *, session_id: str | None = None,
                              round_no: int | None = None) -> dict:
        """S5 唯一重放口：当前轮每个 deferred intent 最多再执行一次。

        不传过滤参数保留旧直调行为。传 session/round 时，其他归属的项直接
        expired，不跨轮执行；重放期间复用原 ToolIntent，不新建、不重复入队。
        """
        rep: dict = {"attempted": 0, "succeeded": 0, "failed": 0,
                     "expired": 0, "results": [], "expired_results": [],
                     "error": ""}
        if self._deferred_replaying:
            rep["error"] = "replay_in_progress"
            return rep
        if round_no is not None:
            self.bind_round(session_id=session_id or self._session_id,
                            round_no=round_no)
        entries = list(self._deferred)
        self._deferred.clear()
        runnable: list[tuple[dict, ToolIntent]] = []
        for entry in entries:
            intent = self._intent(str(entry.get("_intent_id") or ""))
            if intent is None:
                rep["expired"] += 1
                rep["expired_results"].append(dict(entry, status="expired"))
                continue
            if not intent.matches(session_id=session_id, round_no=round_no):
                intent.status = "expired"
                rep["expired"] += 1
                rep["expired_results"].append(intent.public())
                continue
            runnable.append((entry, intent))
        self._deferred_replaying = True
        try:
            for entry, intent in runnable:
                tool_name = intent.tool
                args = copy.deepcopy(intent.args)
                rep["attempted"] += 1
                self._active_replay_intent = intent.intent_id
                try:
                    res = await self.execute(tool_name, args)
                except Exception as e:      # noqa: BLE001 - 单次重放异常只记结果
                    res = {"error": f"{type(e).__name__}: {e}",
                           "status": "rejected", "reason": "replay_error"}
                    self._finish_intent(intent, res)
                finally:
                    self._active_replay_intent = ""
                ok = _result_success(res) if isinstance(res, dict) else False
                # execute 已复用并终结 intent；这里只汇总，不再改状态。
                if ok:
                    rep["succeeded"] += 1
                else:
                    rep["failed"] += 1
                rep["results"].append({
                    "intent_id": intent.intent_id,
                    "session_id": intent.session_id, "round_no": intent.round_no,
                    "tool": tool_name, "name": tool_name,
                    "args": args, "reason": str(entry.get("reason") or ""),
                    "ok": ok, "status": intent.status, "result": res})
        except Exception as e:      # noqa: BLE001 - 重放面异常不阻断本轮
            rep["error"] = f"{type(e).__name__}: {e}"
        finally:
            self._active_replay_intent = ""
            self._deferred_replaying = False
        return rep

    # ------------------------------------------------------
    # 通信原语：validate_ai_output
    # ------------------------------------------------------
    def validate_ai_output(self, data: Any, schema: dict) -> tuple[bool, str]:
        """验证 AI 输出是否满足约束。返回 (ok, message)。
        敏感词校验叠加（签名不变）：开关开启且 data 为文本时，schema 校验通过后
        检测 H 级敏感词，命中 → (False, 提示)——阻断，由调用方要求 AI 重写；
        W 级不阻断（警告语义=只记录，由轮末 trace 承担）。结构化 data（dict/list）
        不扫——schema 字段名可能合法含内部术语，扫描会造成结构性误伤；
        开关关闭时保持纯 jsonschema 语义（现状零变化）。"""
        try:
            jsonschema.validate(instance=data, schema=schema)
        except jsonschema.ValidationError as e:
            return False, e.message
        import config as _cfg
        # 本分支按两层劈显式传 26 模块名，
        # 行为不变（validate H 级阻断面零变化）。
        if _cfg.SENSITIVE_WORD_SCAN_ENABLED and isinstance(data, str):
            for h in scan_sensitive_words(data, hard_modules=_cfg.SENSITIVE_HARD_MODULES):
                if h["category"] == "hard":
                    return False, f"命中硬违规敏感词: {h['hit']}"
        return True, "ok"


# ------------------------------------------------------
# 敏感词检测（开关 config.SENSITIVE_WORD_SCAN_ENABLED，默认关闭）
# 只扫调用方传入的文本（轮末只传 AI 叙事全文 round_text——玩家输入与工具
# 结构数据不进此函数，即 I 级"忽略"规则）。
# 词表两层劈：
#   · 机制词表（H 结构标记/协议术语 + W 语义短语）= 核心知识 → settings 缺省
#     直读（本模块不再 lazy import config——「核心函数读实例 config」病根拔除）；
#   · 26 蛇形模块名 = 实例知识 → hard_modules 参数传入（COC 缺省 = config.
#     SENSITIVE_HARD_MODULES，由消费端实例侧注入；缺省 ()=机制词表-only，
#     Fail-Safe 退化方向：漏注入只损失模块名扫描，H 级主体仍在）。
# ------------------------------------------------------
_MASK = "[已屏蔽]"


def scan_sensitive_words(text: str, *, hard_modules: tuple | list = ()) -> list[dict]:
    """扫描 AI 输出文本，返回命中清单 [{hit, category}]（category ∈ hard/warn）。
    H 级=纯字符串包含（结构标记+协议术语）；W 级语义短语包含匹配、
    pending 用词边界（防 impending 误伤）。命中条目按词表顺序，不排序不去重
    （同词只记一次——词表本身无重复）。hard_modules=实例蛇形模块名清单
    （两层劈：缺省 () 只扫机制词表；COC 消费端传 config.SENSITIVE_HARD_MODULES，
    行为不变）。"""
    import re as _re
    hits: list[dict] = []
    for w in (SENSITIVE_HARD_MARKERS + SENSITIVE_HARD_TERMS + tuple(hard_modules)):
        if w in text:
            hits.append({"hit": w, "category": "hard"})
    for w in SENSITIVE_WARN_WORDS:
        if w == "pending":
            if _re.search(r"\bpending\b", text):
                hits.append({"hit": w, "category": "warn"})
        elif w in text:
            hits.append({"hit": w, "category": "warn"})
    return hits


def mask_hard_hits(text: str, *, hard_modules: tuple | list = ()) -> str:
    """H 级命中的重写：命中片段替换为 [已屏蔽] 后返回（W 级一律不动）。
    前缀形态词（module_/gen__/trunk__）连带后续标识符整体替换，避免留下尾巴
    （如 module_config_parser 只替换前缀会残留 config_parser）；模块名为完整词
    直接替换（module_* 已先被前缀替换覆盖，此处处理其余蛇形名）。
    hard_modules 与 scan_sensitive_words 同参（两层劈：蛇形名走实例传入）。"""
    import re as _re
    for w in SENSITIVE_HARD_MARKERS:
        if w in text:
            text = text.replace(w, _MASK)
    for w in tuple(hard_modules):
        if w in text:
            text = text.replace(w, _MASK)
    for w in SENSITIVE_HARD_TERMS:
        if w not in text:
            continue
        if w.endswith("_"):
            text = _re.sub(_re.escape(w) + r"[A-Za-z0-9_]*", _MASK, text)
        else:
            text = text.replace(w, _MASK)
    return text


def detect_check_violation(round_text: str, tool_log: list[dict], *,
                           check_tools: tuple = ("coc__check", "coc__san_check",
                                                 "coc__offer_dice"),
                           spec: dict | None = None) -> list[str]:
    """检定纪律输出校验（开关 config.CHECK_DISCIPLINE_ENABLED
    由调用方 game_loop 轮末守卫读取，本函数不查开关——与 scan_sensitive_words 同款分工）。
    交叉核对：结果判词句式（词表 TUNABLE["check_discipline"]，完整短语包含匹配）
    × 工具日志（coc__check 或 coc__san_check 任一即算"有检定"——与 check_trigger 口径一致）。
    返回命中的判词句式清单（空 = 无违规）。
    明确不做：不匹配单字"成功/失败"（误伤率高）；不检测语义（AI 暗示结果但无关键词
    → 漏过，接受）；不拦截"未检定的正常叙事"。
    参数化（coc__ 前缀 + check_discipline 判词表 = 实例知识）：
    check_tools/spec 显式传入即实例值；缺省维持 COC 值（COC 缺省暂住核心，
    随 DI 化上移；spec=None → 运行时读
    config.TUNABLE，测试可 patch 语义不变）。
    缺省集合加 `coc__offer_dice`——交棒轮
    是“骰子已经递到玩家手里、还没掷”，此时 AI 不写结果判词；若写了，属于
    交棒前的抢答，由段级/5.6 守卫处置，不该被 5.5 当成“未走检定”整轮重写
    （重写会把叙事续到骰子之后，破坏“本轮干净结束”）。"""
    if not round_text:
        return []
    for tc in tool_log:
        if tc.get("name") in check_tools:
            return []
    import re as _re
    if spec is None:
        import config as _cfg
        spec = _cfg.TUNABLE["check_discipline"]
    hits = [p for p in spec["result_phrases"] if p in round_text]
    if _re.search(spec["dice_pattern"], round_text):
        hits.append("骰出[数字]")
    return hits


def detect_format_violation(round_text: str) -> list[dict]:
    """输出格式白名单校验（过渡期程序兜底，认知改造生效后可放宽；开关
    config.CHECK_DISCIPLINE_ENABLED 由调用方 game_loop 步 5.6 读取，本函数不查开关
    ——与 detect_check_violation 同款分工）。逐行扫描 AI 叙事（符号表
    FORMAT_GUARD_SYMBOLS，全/半角同类符号同拦；// 通道语义+
    符号表归核心，settings 机制区直读，不再 lazy import config）：
      - 禁则符号出现即违规；OOC 行内容不豁免（// 只是通道前缀，内容仍须纯文本，
        // 非逃逸口——剥掉 // 前缀后按普通行同一规则扫描内容）；
      - 圆括号只拦"独立成行"：整行（或 OOC 剥前缀后的内容）剥首尾空白后完整被一对
        圆括号包住（全/半角同口径）；行内/行尾圆括号、带尾注（（观察）。）、
        不配对独立行（（判定）均放行；
      - "//" 单独成行=违规（分隔符，不是 OOC）；"// 后接内容"=OOC（内容纯净时放行）。
    返回违规清单 [{line, hit}]（line 为 1 起始行号，hit 为该行首个命中符号/结构标记；
    空=无违规）。明确不拦：单 ~ 与全角 ～（防误伤；删除线仅 ~~、无全角变体）、
    —— 破折号、引号、「」、…… 省略号、空行、正常标点。"""
    violations: list[dict] = []
    for i, raw in enumerate(round_text.splitlines(), 1):
        s = raw.strip()
        if not s:
            continue                                    # 空行不拦
        if s.startswith("//"):
            # OOC 判定：// 后接内容 = OOC 通道；// 单独成行 = 违规。
            # 通道放行 ≠ 内容豁免——剥前缀后与普通行同规则扫描。
            s = s[2:].strip()
            if not s:
                violations.append({"line": i, "hit": "//（单独成行）"})
                continue
        hit = next((sym for sym in FORMAT_GUARD_SYMBOLS if sym in s), None)
        if hit is None and s[0] in "（(" and s[-1] in "）)":
            hit = "（独立成行圆括号）"                   # 仅整行完整包住才拦
        if hit is not None:
            violations.append({"line": i, "hit": hit})  # 每行记首个命中（诊断用，不影响判定）
    return violations


def re_ok_name(name: str) -> bool:
    import re
    return bool(re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]*__[a-zA-Z0-9_]{1,48}", name))
