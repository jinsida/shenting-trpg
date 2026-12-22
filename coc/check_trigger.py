"""
可插拔模块：检定触发（精确词表匹配器）
==============================================
- 定位：只做"玩家输入 → 技能候选"的精确
  翻译，不做场景分析；是否检定由 AI 决定（AI 判断权完全保留）
- 第 2 层检定候选：on_player_input 精确子串命中词表（coc/trigger_words.py）
  → on_round_end 注入【检定候选】——机会提示，不是命令；命中 ≠ 必须检；
  时序：轮末注入、次轮消费（与频率兜底同款）
- 频率兜底：N 轮无检定 → 温和提醒（机制不变）
- 明确不做：不做"看"→"侦查"式泛化、不做词根/模糊匹配、未命中不给默认候选、
  不分析场景状态、引擎不因"注入了但 AI 没检"而报错/降级/重试
- 第 2' 层主动检定入口：元表述命中 → 当轮注入必响应指令（玩家主权；
  双通路抑制：元表述命中时候选不注入——按成品口径固定，测试断言锁定）
"""
from __future__ import annotations

from config import TUNABLE  # noqa: E402
from modules.base_module import BaseModule, ModuleContext  # 跨包绝对导入（base_module 在 modules/ 包内）
from coc.trigger_words import TRIGGER_WORDS, PLAYER_ROLL_WORDS  # noqa: E402（同包直连：trigger_words 在 coc/ 包内）


def _is_dice_result_input(text: str) -> bool:
    """骰点结果续轮：引擎把「（骰点结果：…）请继续」当新一轮输入送回，
    它不是玩家新发言，不应产生检定候选/主动要求。"""
    s = (text or "").lstrip()
    return s.startswith("（骰点结果：") or s.startswith("(骰点结果:")


class CheckTrigger(BaseModule):
    name = "check_trigger"
    description = "检定触发：精确词表候选提示 + 频率兜底提醒"
    reads = {"check_meta"}
    writes = {"check_meta", "event_log"}        # 通过 register_type 注册的扩展类型（演示动态注册）
    execution_order = 30
    priority = 0                   # 类接口保持不变；候选/频率兜底注入均为提醒级 priority=4

    def __init__(self) -> None:
        super().__init__()
        self.candidate_skills_this_round: list[str] = []   # 本轮命中的技能候选（表定义顺序）
        self._rounds_since_check = 0
        self.roll_request_hit = False        # 第 2' 层：本轮元表述命中标记
        self._roll_request_word = ""         # 命中的词形（事件记录/留痕用）
        self._dice_continuation = False

    # ---- 扩展类型动态注册（A.1.2-5：新增走扩展，不修改主干）----
    def on_register(self, ctx: ModuleContext) -> None:
        ctx.state.register_type("check_meta", version=1,
                                description="检定触发模块元数据：频率兜底计数等")
        self._rounds_since_check = ctx.state.get_data("check_meta", "rounds_since_check", 0)

    # ---- 第 2 层：精确词表匹配（只翻译语言，不判断剧情）----
    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        self.candidate_skills_this_round = []
        self.roll_request_hit = False
        self._roll_request_word = ""
        self._dice_continuation = _is_dice_result_input(text)
        if self._dice_continuation:
            return
        # ---- 第 2' 层：玩家主动要求掷骰（双词表双通路）----
        # 元表述精确子串命中（英文词条大小写不敏感）→ 当轮注入必响应指令（主动要求是
        # 即时请求，不走次轮时序；priority=2 与默认隐藏指令同档、强于候选 p4）。
        for word in PLAYER_ROLL_WORDS:
            hit = word.lower() in text.lower() if word.isascii() else (word in text)
            if hit:
                self.roll_request_hit = True
                self._roll_request_word = word
                # 文案沿护栏：只报告词形命中，不判断场景；软失败出口内置（疑问/反问
                # 形态不入词表，AI 可按临场判断消歧）
                ctx.ai.inject_hidden_instruction(
                    f"【检定触发】玩家已明确要求掷骰（表述命中：{word}）。"
                    f"请照常响应：把骰子交给玩家——正文写完后另起一行，"
                    f"用 OOC 通道写 //骰子给你"
                    f"（幕后自行判定才用 coc__check），"
                    f"具体技能按玩家行动判断；"
                    f"若玩家语义实为询问或反问，按 KP 临场判断。",
                    priority=2)
                break   # 命中即注入一次，不叠加
        # ---- 双通路抑制：元表述命中 → 动作词候选不识别 ----
        # 理由：玩家显式要求 = 决策已做出，AI 无需再判断"要不要检"；场景："我要掷个侦查，
        # 看看周围有没有人"不应同时注入候选【侦查】与硬指令。测试断言锁定。
        if self.roll_request_hit:
            return
        hit_skills: list[str] = []
        for word, skills in TRIGGER_WORDS.items():
            if word in text:               # 精确子串匹配；不做泛化/词根/模糊
                hit_skills.extend(skills)
        if hit_skills:
            seen: set[str] = set()         # 合并去重，保持表定义顺序
            self.candidate_skills_this_round = [s for s in hit_skills
                                                if not (s in seen or seen.add(s))]

    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """当前 on_round_end 钩子绑定的提案 builder（无作用域 → None）。"""
        return ctx.ai.current_proposal_builder()

    def _round_end_via_builder(self, builder, ctx: ModuleContext,
                               tool_calls: list[dict]) -> None:
        """钩子提案态：check_meta 读取、set_data、append_event 只经 builder。

        实例镜像 / 隐藏注入 / 提醒 / trace 保留；证据由 game_loop 在钩子收口时
        统一追加 system_record。无 builder 旧直接路径见 on_round_end。
        """
        rounds_since_check = int(
            builder.get_data("check_meta", "rounds_since_check", 0) or 0)
        # 交棒也算“本轮进行了检定”——否则交棒轮会把“无检定”计数推高一格，
        # 频率兜底提前误触发。标记协议的交棒没有工具调用，改读
        # dice_offer 落在 state 里的 handoff_round（引擎流式命中标记时写入）。
        called_check = any(tc.get("name") in ("coc__check", "coc__san_check", "coc__offer_dice")
                           for tc in tool_calls)
        if not called_check:
            try:
                from coc import dice_offer as _dice_offer   # 同包直连（COC 实例侧）
                _hr = _dice_offer.handoff_round(ctx.state)
                called_check = (_hr == ctx.round_no)
                # 骰点结果续轮：交棒登记在上一引擎轮（marker 在 N 轮，结果在 N+1 轮回来）
                if not called_check and self._dice_continuation:
                    called_check = (_hr == ctx.round_no - 1)
            except Exception:
                called_check = False
        if called_check:
            rounds_since_check = 0
        else:
            rounds_since_check += 1
        self._rounds_since_check = rounds_since_check          # 实例镜像（与 state 同值）
        builder.set_data("check_meta", "rounds_since_check", rounds_since_check)
        builder.set_data("check_meta", "candidates_last_round", self.candidate_skills_this_round)
        # 第 2' 层轮末观测：主动要求事件记录 + 违背留痕（必做）。
        if self.roll_request_hit:
            builder.append_event("检定触发", "控制层", "主动检定要求识别",
                                 f"命中表述: {self._roll_request_word}")
            if not called_check:
                ctx.bus.trace(self.name, "warn",
                              f"玩家主动要求掷骰但 AI 未交棒（未写 OOC 标记 / 未调用检定工具）"
                              f"（检定触发留痕；命中表述：{self._roll_request_word}）")
        # 第 2 层注入：机会提示，不是命令；命中 ≠ 必须检（是否检定由 AI 决定）。
        if self.candidate_skills_this_round:
            skills_str = "、".join(self.candidate_skills_this_round)
            ctx.ai.inject_hidden_instruction(
                f"【检定候选】上一轮玩家行为命中关键词，可能涉及：{skills_str}。是否检定由你决定。",
                priority=4)
            builder.append_event("检定触发", "控制层", "检定候选提示", f"候选技能: {skills_str}")
        # 观测兜底：本轮有候选但 AI 未调用 → 仅写轨迹/日志（不进上下文）。
        if self.candidate_skills_this_round and not called_check:
            ctx.bus.trace(self.name, "warn",
                          f"本轮命中检定候选词表但 AI 未调用检定工具（技能候选：{self.candidate_skills_this_round}）")
        # 频率兜底：N 轮无检定 → 温和提醒（机制不变）
        n = TUNABLE["check_trigger"]["frequency_reminder_rounds"]
        if rounds_since_check >= n:
            ctx.ai.inject_hidden_instruction(
                f"【频率兜底】已经 {rounds_since_check} 轮没有进行过检定。"
                f"若接下来出现成败存疑的行动，请记得把骰子交给玩家（另起一行 OOC 写 //骰子给你）。",
                priority=4)

    # ---- 轮末：候选注入（次轮消费）+ 频率兜底提醒 ----
    def on_round_end(self, ctx: ModuleContext, ai_text: str, tool_calls: list[dict]) -> None:
        _hook = self._hook_proposal(ctx)
        if _hook is not None:
            self._round_end_via_builder(_hook, ctx, tool_calls)
            return
        # `_rounds_since_check` 是实例字段——模块实例
        # 在引擎进程内只建一次（state 每局 reset/restore），计数会跨 session 带进下一局
        # （A 连跑 N 轮后，B 新局第一次检定前的"无检定轮数"就从 N 起算，频率兜底提前误触发）。
        # 所以**每轮开头从本局 state 读、轮末写回**：真源是 state（随存档走），实例只留镜像。
        # 依据：分工原则（"这笔计数属于哪一局"是客观事实，程序强制标定）+ 状态存储
        # 唯一写入（真源在 state，实例不再当账本）。轮内字段（candidate_skills_this_round /
        # roll_request_hit）不动。
        rounds_since_check = int(ctx.state.get_data("check_meta", "rounds_since_check", 0) or 0)
        # 交棒也算“本轮进行了检定”——否则交棒轮会把“无检定”计数推高一格，
        # 频率兜底提前误触发。标记协议的交棒没有工具调用，改读
        # dice_offer 落在 state 里的 handoff_round（引擎流式命中标记时写入）。
        called_check = any(tc.get("name") in ("coc__check", "coc__san_check", "coc__offer_dice")
                           for tc in tool_calls)
        if not called_check:
            try:
                from coc import dice_offer as _dice_offer   # 同包直连（COC 实例侧）
                _hr = _dice_offer.handoff_round(ctx.state)
                called_check = (_hr == ctx.round_no)
                # 骰点结果续轮：交棒登记在上一引擎轮（marker 在 N 轮，结果在 N+1 轮回来）
                if not called_check and self._dice_continuation:
                    called_check = (_hr == ctx.round_no - 1)
            except Exception:
                called_check = False
        if called_check:
            rounds_since_check = 0
        else:
            rounds_since_check += 1
        self._rounds_since_check = rounds_since_check          # 实例镜像（与 state 同值）
        ctx.state.set_data("check_meta", "rounds_since_check", rounds_since_check, source=self.name)
        ctx.state.set_data("check_meta", "candidates_last_round", self.candidate_skills_this_round,
                           source=self.name)
        # 第 2' 层轮末观测：主动要求事件记录 + 违背留痕（必做）。
        # warn 只写 trace/日志不进上下文。
        if self.roll_request_hit:
            ctx.state.append_event("检定触发", "控制层", "主动检定要求识别",
                                   f"命中表述: {self._roll_request_word}")
            if not called_check:
                ctx.bus.trace(self.name, "warn",
                              f"玩家主动要求掷骰但 AI 未交棒（未写 OOC 标记 / 未调用检定工具）"
                              f"（检定触发留痕；命中表述：{self._roll_request_word}）")
        # 第 2 层注入：机会提示，不是命令；命中 ≠ 必须检（是否检定由 AI 决定）。
        # 文案保留"命中关键词"归因（护栏 C3：程序只报告词形命中，不判断剧情适合什么）
        if self.candidate_skills_this_round:
            skills_str = "、".join(self.candidate_skills_this_round)
            ctx.ai.inject_hidden_instruction(
                f"【检定候选】上一轮玩家行为命中关键词，可能涉及：{skills_str}。是否检定由你决定。",
                priority=4)
            ctx.state.append_event("检定触发", "控制层", "检定候选提示", f"候选技能: {skills_str}")
        # 观测兜底：本轮有候选但 AI 未调用 → 仅写轨迹/日志（不进上下文），
        # 供开发期观察；引擎不因"注入了但 AI 没检"而报错、降级、重试
        if self.candidate_skills_this_round and not called_check:
            ctx.bus.trace(self.name, "warn",
                          f"本轮命中检定候选词表但 AI 未调用检定工具（技能候选：{self.candidate_skills_this_round}）")
        # 频率兜底：N 轮无检定 → 温和提醒（机制不变）
        n = TUNABLE["check_trigger"]["frequency_reminder_rounds"]
        if rounds_since_check >= n:
            ctx.ai.inject_hidden_instruction(
                f"【频率兜底】已经 {rounds_since_check} 轮没有进行过检定。"
                f"若接下来出现成败存疑的行动，请记得把骰子交给玩家（另起一行 OOC 写 //骰子给你）。",
                priority=4)
