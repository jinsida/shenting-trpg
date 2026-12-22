"""
NPC 性格池：值池 + 加权抽取 + 判断倾向合成（纯函数零依赖）
==========================================================================
设计原则：
- 值池 18 值五维（情绪/社交/决策/道德/表达），权重内嵌；总偏置 ≈ 2/3 正面、1/3 温和负面；
  激进负面（暴力/虐待）不进池——是剧情事件不是底色。
- 判断倾向句 = 「纯倾向」风格：不给行为触发条件，只给倾向本身——
  例：悲观 → 「对未来的默认预期是负面的」（不要「事情模糊时先看坏的一面」）。
  本表是注入层资产：句表冻结，改句 = 改资产（需重新评估注入面）。
- 「改状态不改池」：本文件只负责抽取时刻的一次性生成；seed 落卡后全库零写点
  （运行期变化只发生在状态账本 npc_location，见 structured_extraction 交流轮扫描）。
- 盲AI：AI 只见 tendency_text（判断倾向句），永不见池/权重/五维键名/结构化数据。

消费方：coc/structured_extraction.py（转正/直登挂点调用 draw_seed）。
状态信号红线：前台/后台判定只用事实字段（在场组/轮次/last_interact_round），
本文件不做任何场景类型判断。
"""
from __future__ import annotations

import random

# 五维值池（[值, 权重]；抽取=每维 random.choices 加权一抽）
PERSONALITY_POOL: dict[str, list[tuple[str, int]]] = {
    "emotion": [("乐观", 2), ("平静", 2), ("悲观", 1), ("阴郁", 1)],
    "social": [("外向", 2), ("内向", 2), ("选择性", 2), ("疏离", 1)],
    "decision": [("谨慎", 2), ("冲动", 1), ("犹豫", 2), ("拖延", 1)],
    "moral": [("善良", 2), ("实用主义", 2), ("自私", 1)],
    "expression": [("直白", 2), ("含蓄", 2), ("讽刺", 1)],
}

# 五维合成序（tendency_text 固定维度顺序，抽取与合成解耦）
_DIM_ORDER = ("emotion", "social", "decision", "moral", "expression")

# 判断倾向句表（纯倾向风格；★悲观句为原例逐字）
TENDENCY_LINES: dict[str, str] = {
    "乐观": "对未来的默认预期是正面的",
    "平静": "情绪面稳定，少有大起大落",
    "悲观": "对未来的默认预期是负面的",
    "阴郁": "眼里的世界总蒙一层灰",
    "外向": "倾向与人相处，热闹里更自在",
    "内向": "倾向自己待着，安静处更自在",
    "选择性": "只对少数人敞开",
    "疏离": "和谁都隔着一层",
    "谨慎": "凡事先想风险",
    "冲动": "先做再想",
    "犹豫": "决定下得慢，反复掂量",
    "拖延": "能拖就拖",
    "善良": "默认愿意帮人",
    "实用主义": "先掂量值不值",
    "自私": "自己的利益排在前面",
    "直白": "有话直说",
    "含蓄": "有话不直说",
    "讽刺": "话总带点刺",
}


def draw_seed(round_no: int, rng: random.Random | None = None) -> dict:
    """转正/直登时刻一次抽取，一抽定终身（当模组内；已登记不重抽由唯一写点保证）。
    返回 entity.data.personality_seed 全形；rng 参数供测试固定种子。"""
    _rng = rng or random
    seed: dict = {}
    for dim in _DIM_ORDER:
        names = [n for n, _ in PERSONALITY_POOL[dim]]
        weights = [w for _, w in PERSONALITY_POOL[dim]]
        seed[dim] = _rng.choices(names, weights=weights, k=1)[0]
    seed["tendency_text"] = compose_tendency_text(seed)
    seed["created_round"] = round_no
    return seed


def compose_tendency_text(seed: dict) -> str:
    """五维判断倾向合成：按固定维度序「；」连接成单段（前台注入行内芯）。"""
    return "；".join(TENDENCY_LINES[seed[d]] for d in _DIM_ORDER)
