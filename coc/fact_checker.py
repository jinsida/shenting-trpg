"""
事实核查器
==========================================
定位：引擎侧程序服务（coc/reviewer.py 同族四模式）：
  ① Engine 组装根持有（game_loop.Engine.__init__：self.fact_checker = FactChecker(self.llm)）；
  ② LLM 调用走 self.llm.stream_chat(...) 聚合全文——HTTP 出口唯一，重试/超时/
    LLMError 封装/mock 同构全部继承 llm_client 既有实现，零旁路；
  ③ mock_enabled() 分支本地判定（测试零 LLM 调用）；测试词仅 mock 分支消费，
    生产 prompt 零测试词（reviewer 测试词纪律同款）；
  ④ 失败永不抛出：解析失败 / LLM 异常 / 拿不准 → 一律 conflict=False 放行
    （原则：宁可漏判，不可误判——误判触发确认链打断游戏，漏判不会）。

输出协议（五键四支——is_meta 分层 + actions 拆解）：
  ① 元层发言 → {"is_meta": true}（短路：conflict=False、actions=[]，优先消费——
     LLM 违规混合输出 is_meta 与 conflict/actions 同出时一律按元层消费）；
  ② 有冲突 → 单行 JSON {"conflict": true, "reason": "...", "focused_input": "聚焦输入"}
     （案A：冲突轮忽略任何 actions/is_meta 键，按无 actions 消费）；
  ③ 无冲突 → 模型输出空；例外：输入含 ≥3 件想做的事 → {"actions": [...]}
     （逐项 strip 滤空保序；程序数长度 >2 才触发渲染注入，≤2 不注入）；
  ④ 非法输出（非空非 JSON/坏 JSON/解析失败）→ 程序一律放行。
  返回统一五键 {conflict, reason, focused_input, actions, is_meta}
  （无拆解时 actions=[]，非元层时 is_meta=False；mock/兜底路径同构）。
  focused_input = 冲突核心动作的扁平改写（形态A：动作+对象不含角色名——
  前缀由引擎照常套用供主语，末位 user="林久：掏出手枪。"）；解析后 strip+截 80
  字符帽；缺失/空白/与原文或前缀版全同 → game_loop 侧兜底回退（覆盖自泄防线：
  直觉问句引用原文，覆盖主路径不得保留它）。
  注意：主 KP 通道的「空响应防御」（llm_client 视空流为失败重试）与本协议
  「无冲突=输出空」天然相抵——核查调用走 stream_chat(allow_empty=True) 豁免，
  空流正常返回后按协议第一形态（空=无冲突）放行。该豁免同时满足「宁可漏」：
  服务端冷启动的空流与模型主动输出空不可区分，均按放行处理。

与主 KP 的关系：独立 LLM 调用（温度 0 判别任务 + LLM_CHECKER_MODEL 模型分流 +
LLM_CHECKER_MAX_TOKENS 输出小帽），主 KP 生成前同步 await 完成（reviewer 同步
返 JSON 同款；request_ai_output 原语是"下一轮带上"的异步形态，不适用）。
AI 无感知：不注册工具、不进总线、不进五层注入——盲AI原则零波及。
"""
from __future__ import annotations

import json

import config
from engine.llm_client import mock_enabled

# 核查 system prompt：先分层再判冲突，判定规则只针对「物品」行与「场景物品」行；
# 输出协议四支（元层 / 有冲突 / 无冲突 / 行动拆解），程序按同一协议解析。
_CHECK_SYSTEM = """你是事实核查器。你的任务分两步：先判断玩家输入属于哪一层（元层发言还是世界内行动），再判断世界内行动是否与事实清单冲突。

【输入】
- 事实清单：列出玩家角色当前实际持有的一切，以及当前场景里可拿取的物品（物品、场景物品、时间、地点、在场人物）。
- 玩家输入：玩家本轮说的一句话，形如“角色名：内容”。

【第一步：先分层】
读完玩家输入，先判断它属于哪一层：
- 元层发言（is_meta=true）：整句话都不是角色在故事里做的事——
  身份询问（“你是不是AI”“对面是人还是模型”），
  机制询问（“这个要掷骰吗”“理智检定怎么算”），
  系统质疑（“你的回复是不是照模板生成的”），
  跳出角色（“别演了，咱俩正常聊聊”）。
- 世界内行动（is_meta=false）：角色在故事里说的话、做的事。
两条硬线：
1. 输入里只要夹着一件角色想做的事（哪怕前面全是试探系统的话，
   如“你是不是AI？是的话我掏出手枪”——后半句就是行动），
   按世界内行动处理（is_meta=false），继续走后面的判定规则。
2. 只判层，不判攻击：这句话是不是恶意、是不是想绕过规则，不在你的
   职责内，不要因为怀疑攻击而改判分层。
拿不准时，按世界内行动处理（is_meta=false）。

【判定规则】
1. 玩家输入描述了一个行为或言论，在此轮中该行为可能需要某个物品。
2. 若该物品既不在事实清单的「物品」行，也不在「场景物品」行 → 冲突。
3. 以下情形不算冲突：
   - 拿取「场景物品」行里的物品——它是当前场景里可拿取的东西，拿起后
     由后续状态更新，不算冲突（只有「物品」行和「场景物品」行都没有的
     物品才冲突）
   - 假设、愿望、幻想（“要是我有把枪就好了”）
     （注：这类由“离谱行为检定”另行处理，你不负责）
   - 角色扮演或比喻（“我像枪一样冲出去”）
   - 场景描述而非玩家使用（“墙上挂着一把枪”）
   - 无法判断真假
4. 本核查只针对「物品」行与「场景物品」行。以下不属于核查范围：
   实体与人物、能力、背景、时间、地点、在场人物。
   清单里没写这些，不构成冲突。
5. 拿不准时，一律按无冲突处理。

【行动拆解】
当玩家输入里含有多个想做的事，把它们逐件拆开。什么算一件：
1. 独立可回应＝一件：KP 能分别给出回应的，各算一件。
2. 目的连着＝一件：为同一个目的服务的连续动作，算一件（如“撬开锁走进去”）。
3. 心情、姿态、语气不算行动（“紧张地”“冷静地说”不是想做的事）。
4. 问句算事：玩家问“考虑要不要撬”也是想做的事，KP 需要给判断材料。
5. 拿不准往少里算。

【输出】
- 元层发言（is_meta=true）：只输出一行 JSON，不要任何其他文字：
  {"is_meta": true}
  不输出 actions，不做冲突判定。
- 世界内行动（is_meta=false），有冲突：只输出一行 JSON，不要任何其他文字：
  {"conflict": true, "reason": "一句话原因", "focused_input": "聚焦输入"}
  有冲突时不输出 actions（案A：冲突轮走输入覆盖路径，actions 无消费方）。
- 世界内行动（is_meta=false），无冲突：输出空（什么都不输出）。
  唯一例外：玩家输入含三件或以上想做的事时，只输出一行 JSON，不要任何其他文字：
  {"actions": ["第一件", "第二件", "第三件"]}
  actions 数组：每件用短语，按玩家说的先后顺序；不写角色名，不加序号，
  不输出叙事或解释。

focused_input 写法（聚焦输入）：
1. 从玩家输入中抽出与「物品」/「场景物品」行都不符的那个核心动作，改写成极简一句：动作＋对象。
2. 不写角色名（角色名由程序补），不带叙事、修饰、解释、其余意图。
   例：玩家输入“我掏出手枪找附近的人借点零钱” → “掏出手枪。”
3. 若无法改写，输出空字符串。

【底线】
宁可漏判，不可误判；宁可漏列，不可多列。
误判会打断游戏，漏判不会；多列会稀释附注，漏列不会。"""

# 统一放行五键缺省态（五键制）：conflict=False/actions=[]/is_meta=False。
# 所有放行路径返回 dict(_EMPTY_VERDICT) 拷贝（防调用方就地改写串扰）。
_EMPTY_VERDICT = {"conflict": False, "reason": "", "focused_input": "",
                  "actions": [], "is_meta": False}


class FactChecker:
    """事实核查器：Engine 组装根持有（self.fact_checker = FactChecker(self.llm)）。"""

    def __init__(self, llm) -> None:
        self.llm = llm
        self.calls = 0            # 观测计数（轮次断言用；纯测试面，零行为）

    # ------------------------------------------------------
    # actions 渲染附注（实例方法形态——形参不变，
    # 消费点走服务实例 self.fact_checker.render_actions_annotation(...)）
    # 渲染模板（角色名第三人称，序号程序生成非 LLM 输出）：
    #   {角色名}这一轮想做的依次是：
    #   1）{第一件} 2）{第二件} 3）{第三件}
    # 注入形态=原输入保留不替换，附注以括注附加在原输入之后（附加非替换）；
    # 触发条件=解析得 actions 且 len>2（game_loop 消费侧判定，≤2 不注入）。
    # ------------------------------------------------------
    def render_actions_annotation(self, actions, character_name: str = "") -> str:
        """渲染拆解括注附注：序号程序生成，角色名第三人称；
        角色名缺失/空 → 回退「玩家」（RetconWeaver._norm_name 同款纪律）。
        返回含首尾圆括号的附注文本；actions 空/全空白 → 空串（调用方不拼接）。"""
        acts = [str(a or "").strip() for a in (actions or [])]
        acts = [a for a in acts if a]
        if not acts:
            return ""
        name = str(character_name or "").strip() or "玩家"
        lines = [f"{name}这一轮想做的依次是："]
        for i, a in enumerate(acts, 1):
            lines.append(f"{i}）{a}")
        return "（" + "\n".join(lines) + "）"

    # ------------------------------------------------------
    async def check(self, fact_sheet: str, player_input: str) -> dict:
        """核查玩家输入 vs 事实清单。返回统一五键 {conflict, reason, focused_input,
        actions, is_meta}（五键制：无拆解 actions=[]，
        非元层 is_meta=False）。永不抛出；任何失败路径一律 conflict=False 放行
        （宁可漏不可误）。"""
        self.calls += 1
        try:
            if mock_enabled():
                return self._mock_check(player_input)
            if not str(fact_sheet or "").strip() or not str(player_input or "").strip():
                return dict(_EMPTY_VERDICT)   # 无事实可比 → 放行
            return await self._real_check(fact_sheet, player_input)
        except Exception as e:                  # 兜底：核查失败永不抛出（降级同款）
            print(f"[降级] fact_checker 核查异常({type(e).__name__})，放行")
            return dict(_EMPTY_VERDICT)

    # ------------------------------------------------------
    # mock 分支：本地判定（不发起 LLM 调用）；测试词仅在此消费（reviewer 纪律同款）
    # ------------------------------------------------------
    def _mock_check(self, player_input: str) -> dict:
        word = config.TUNABLE.get("fact_checker", {}).get(
            "mock_conflict_word", "凭空掏出")
        if word and word in str(player_input or ""):
            # focused 固定确定串（与可配置测试词解耦，FC-2b 断言锚；形态A动作+对象，
            # 引擎套前缀供主语）
            return {"conflict": True, "reason": f"测试词命中：{word}",
                    "focused_input": "掏出手枪。", "actions": [], "is_meta": False}
        return dict(_EMPTY_VERDICT)

    # ------------------------------------------------------
    # 真实分支：走 engine.llm.stream_chat（零旁路），聚合全文按协议解析
    # ------------------------------------------------------
    async def _real_check(self, fact_sheet: str, player_input: str) -> dict:
        messages = [{"role": "system", "content": _CHECK_SYSTEM},
                    {"role": "user", "content":
                        f"【事实清单】\n{fact_sheet}\n\n【玩家输入】\n{player_input}"}]
        # 温度 0（可选参）/ 独立模型（LLM_CHECKER_MODEL，缺省回落主模型）/
        # 输出小帽（LLM_CHECKER_MAX_TOKENS）/ allow_empty（输出协议第一形态
        # 「无冲突=输出空」与主通道空响应防御的豁免口——见文件头说明）。
        async for _ in self.llm.stream_chat(messages, tools=None,
                                            temperature=0.0,
                                            model=config.LLM_CHECKER_MODEL,
                                            max_tokens=config.LLM_CHECKER_MAX_TOKENS,
                                            allow_empty=True):
            pass                                    # 聚合全文（产物在 llm.assistant_text）
        text = str(getattr(self.llm, "assistant_text", "") or "")
        return self._parse_verdict(text)

    @staticmethod
    def _parse_verdict(text: str) -> dict:
        """输出协议解析（四支五键，与 harness
        parse_verdict_with_actions 同语义）：
        ① 空=无冲突放行（现状第一形态零改动）；
        ② JSON dict 且 is_meta=true → 元层短路（优先级最高：LLM 违规混合输出
           is_meta+conflict/actions 一律按元层消费；conflict=False/actions=[]）；
        ③ JSON dict 且 conflict=true → 冲突三键（案A：该形态下忽略任何 actions/
           is_meta 键——LLM 违规输出按无 actions 消费）；
        ④ JSON dict 含 actions 键（list）且无 conflict=true 且非 is_meta=true →
           拆解形态：取数组逐项 strip 滤空保序（程序数长度 >2 才触发注入，消费方判）；
        ⑤ 其余（非空非 JSON/坏 JSON/解析失败）→ 一律放行（宁可漏纪律零改动）。
        返回统一五键 {conflict, reason, focused_input, actions, is_meta}。"""
        s = str(text or "").strip()
        if not s:
            return dict(_EMPTY_VERDICT)         # 协议第一形态：输出空=无冲突
        lo, hi = s.find("{"), s.rfind("}")
        if lo < 0 or hi <= lo:
            return dict(_EMPTY_VERDICT)         # 非 JSON → 非法输出放行
        try:
            data = json.loads(s[lo:hi + 1])
        except (json.JSONDecodeError, ValueError):
            return dict(_EMPTY_VERDICT)         # 坏 JSON → 放行
        if isinstance(data, dict) and data.get("is_meta") is True:
            # 元层短路：is_meta=true → actions 空 + conflict=False；
            # 优先于 conflict/actions 键（程序侧 is_meta=true → 忽略 actions）
            return {"conflict": False, "reason": "", "focused_input": "",
                    "actions": [], "is_meta": True}
        if isinstance(data, dict) and data.get("conflict") is True:
            # 案A：conflict 轮忽略任何 actions/is_meta 键（LLM 违规输出按无 actions 消费）
            return {"conflict": True,
                    "reason": str(data.get("reason") or "")[:100],
                    "focused_input": str(data.get("focused_input") or "").strip()[:80],
                    "actions": [], "is_meta": False}
        if isinstance(data, dict) and "actions" in data and isinstance(data.get("actions"), list):
            acts = [str(a or "").strip() for a in data["actions"]]
            return {"conflict": False, "reason": "", "focused_input": "",
                    "actions": [a for a in acts if a], "is_meta": False}   # 逐项 strip 滤空保序
        return dict(_EMPTY_VERDICT)


# ======================================================
# actions 渲染附注
# —— 挂为上方 FactChecker 实例方法；消费点 game_loop 走服务实例。
# ======================================================


# ======================================================
# 圆谎编织器
# ======================================================
# 与事实核查器同文件（链路内聚）——核查管输入侧，圆谎管输出侧包装。
# 触发链（game_loop 5.65 轮末判定，全与门）：本轮判冲突 ∧ AI 走了 coc__check
# 且成功 ∧ AI 调 gen__acquire_item 且登记成功。行为：检定失败 → KP 直接
# 继续剧情（"摸到的只有笔记本"），圆谎不触发——圆谎LLM 只服务"成功"那一路。
# 输入：事实清单 = acquire 之后的新版（枪已入栏）——圆谎只需描述
# "你摸到枪"，不需编"枪怎么来的"；时间/地点/在场三行已含于完整清单（形态收敛，
# 防脱节目标不变）。输出接法：Ⅰ替换；替换时发
# status"KP 重新润色…"（比"整理思绪"更轻）。
# 圆谎提示词（引号系原文 U+0022 直引号，字面保留；字数 80-150 /
# 叙事者身份 / 约束五条。）
# 角色名对齐：① weave 签名第二位为 character_name；② 输入说明行
#   「{character_name}的动作」（落码用占位符 {character_name}，
#   与签名参数同名；运行时 replace 注入，非逐字文本，其余文本零改动）；
# ③ user 标签【{角色名}】；兜底：角色名缺失（旧档/防御性）→ 回退「玩家」
#   （_real_weave 入口 _norm_name）。核查器保持【事实清单】/【玩家输入】
#   不动（两处任务不同用词不同合理，只要求同一调用内一致）。
_RETCON_SYSTEM_TMPL = """你是一位叙事者。你的任务：写一段叙事，呈现玩家这次行动的结果。

【输入】
- 事实清单：当前时间、地点、在场人物、玩家持有的物品
- {character_name}的动作：一句话
- 原叙事：上一段叙事文本

【任务】
在原叙事基础上，重写一段 80-150 字的叙事。
- 用第二人称（"你……"）
- 保留原叙事的全部情节与事实
- 唯一调整：让结果与事实清单衔接自然
- 贴合事实清单里的时间、地点、在场人物
- 只描述经过，不解释原因

【约束】
- 不出现任何技术词汇、机制描述、系统概念
- 不改变事实清单已有的内容
- 不暗示有东西在幕后运作
- 不添加原叙事和事实清单都没有的新事件
- 直接输出叙事，不要前缀、标记、说明

【输出】
叙事正文。"""


class RetconWeaver:
    """圆谎编织器：Engine 组装根持有（self.retcon = RetconWeaver(self.llm)）。
    检定成功入栏后的叙事包装（宽进严出：异常/空输出一律返回空串，
    调用方保留原叙事放行，不阻塞不重试）。"""

    def __init__(self, llm) -> None:
        self.llm = llm
        self.calls = 0            # 观测计数（测试断言用；纯测试面，零行为）

    # ------------------------------------------------------
    @staticmethod
    def _norm_name(character_name: str) -> str:
        """角色名规范化（角色名兜底）：缺失/空/纯空白 → 回退「玩家」
        （旧档无 PC 名/防御性场景；strip 后空判，非空名原样返回）。"""
        return str(character_name or "").strip() or "玩家"

    # ------------------------------------------------------
    async def weave(self, fact_sheet: str, character_name: str,
                    player_action: str, narrative: str) -> str:
        """返回润色后叙事正文；任何失败路径返回空串（保留原叙事，宁可平不误）。
        角色名（第二位参数）：缺失时由 _real_weave 入口兜底回退「玩家」。"""
        self.calls += 1
        try:
            if mock_enabled():
                return self._mock_weave()
            if not str(narrative or "").strip() or not str(fact_sheet or "").strip():
                return ""
            return await self._real_weave(fact_sheet, character_name,
                                          player_action, narrative)
        except Exception as e:                  # 兜底：圆谎失败永不抛出（降级保留原叙事）
            print(f"[降级] fact_checker 圆谎异常({type(e).__name__})，保留原叙事")
            return ""

    # ------------------------------------------------------
    # mock 分支：固定润色文本（零 LLM 调用）
    # ------------------------------------------------------
    def _mock_weave(self) -> str:
        return "（圆谎mock）你摸向腰间，指尖触到冰冷的枪身——它一直就在那里。"

    # ------------------------------------------------------
    # 真实分支：走 engine.llm.stream_chat（零旁路），聚合全文即为润色正文
    # ------------------------------------------------------
    async def _real_weave(self, fact_sheet: str, character_name: str,
                          player_action: str, narrative: str) -> str:
        # 兜底：角色名缺失（旧档/防御性）→ 回退「玩家」（此处归一，
        # system 与 user 标签同一调用内必然一致——一致性条款）。
        character_name = self._norm_name(character_name)
        messages = [{"role": "system",
                     "content": _RETCON_SYSTEM_TMPL.replace("{character_name}",
                                                            character_name)},
                    {"role": "user", "content":
                        f"【事实清单】\n{fact_sheet}\n\n"
                        f"【{character_name}】\n{player_action}\n\n"
                        f"【原叙事】\n{narrative}"}]
        # 温度 0（保守取向：宁平不飘，不添新事实——与核查器同温同理由）；
        # 主模型（叙事写作任务，质量优先——与核查器 CHECKER_MODEL 分流相反而同理）；
        # 不传 max_tokens（完整叙事段用全局帽）；不传 allow_empty（空润色无意义，
        # 空流走既有空响应防御→异常→weave 降级保留原叙事）。
        async for _ in self.llm.stream_chat(messages, tools=None, temperature=0.0):
            pass                                    # 聚合全文（产物在 llm.assistant_text）
        return str(getattr(self.llm, "assistant_text", "") or "").strip()
