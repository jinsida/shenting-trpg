# -*- coding: utf-8 -*-
"""运动污染过滤：引号 / 第三人称 / 身体视角 / 回忆假设

参考：``coc/scene_graph.py``（B 场景图）。

本模块只做**字面过滤**，不判剧情、不判该不该到达、不读写状态：
把 KP 叙事拆成句/分句，先剥引号，再按四类主污染丢弃运动证据：

1. **引号**：``「」/『』/“”/‘’/""`` 内的文本不进运动证据（台词、转述、
   角色说的话都不算 PC 位移）；原文保留在 ``original`` 字段，供 KP/审计用。
2. **主语绑定**：只认 PC 主语（你/你们/我/我们；可选 PC 名）。第三人称
   （他/她/它/他们/她们/它们/NPC 名）不进；无 PC 主语、也不是同句 PC 主语
   延续的句子不进。
3. **身体/视角**：手/脚/眼/视线/目光/头/肩/背/膝/身子等身体部位做动作，或
   “看/望/瞧/盯/抬头/低头/回头/目光/视线”等视角句 → 不是整个人，拒绝。
   例外：整句有 PC 的**整个人位移**（落到/走进/回到/上去/下来…）时保留，
   避免把“身子一翻落到后院”误杀。
4. **回忆/假设**：想起/记得/回忆/如果/假如/要是/仿佛/好像/像/梦/也许/
   似乎… → 不进；整句按模态丢弃。
5. **纯场景**：无 PC 主语的“是/有/一片/墙上/光落在/门开着…” → **不当到达**；
   只作为 ``implicit_candidates`` / ``scene_text``。只有同轮另有 PC 位移
   动词（``pc_movement=True``）时，才把场景句并入 ``arrival_text`` 作
   “隐含到达”候选——即“需上下文”。
6. **义务/未然/否定**：分句里
   「必须/应该/要/将/会/得/需/准备/打算…」出现在整个人位移词前 10 字内，
   或位移词被「没/未/不/别/无」紧邻否定 → 该分句不进；义务句不是已发生
   （「你必须先想办法从地窖出来」不再被当到达）。
7. **把字句/被动**：``把/将/被`` 后（或被前）出现 PC
   （你/我/PC 名）且分句有位移词 → PC 是**宾语**，那个位移不是 PC 自己
   走到；分句不进 arrival_text，记 ``object_pc_dropped``。落点由调用方
   判（scene_graph：有落点只记 Transfer、不建边；无落点不写）。

输出（纯 dict，JSON 可序列化）
--------------------------------
``original``       原文（未改一字，KP 用）
``quote_stripped`` 只剥引号后的全文（给否决/路径证据用：台词不否决 PC，
                   但场景里的“断了/塌了”仍要能看到）
``filtered``       只含 PC 主语、非身体视角、非模态的句子（到达主证据）
``scene_text``     无 PC 主语的纯场景句（implicit 候选）
``arrival_text``   ``filtered`` + （``pc_movement`` 时）``scene_text``
``counts``         quoted_dropped / third_person_dropped / body_view_dropped /
                   modality_dropped / object_pc_dropped / scene_only_dropped /
                   kept
``drops``          逐句丢弃记录（reason(s) + 原句截断）
``implicit_candidates`` 纯场景候选（原句截断）
``object_pc``      把字句/被动：``{"hit", "clauses", "landing"}``；landing 是
                   PC 主语分句里的落点词（落到/站稳/到了…），供调用方判
                   “有落点只记 Transfer、不建边”
``examples``       每类最多 3 条例句（截断），供 trace/report

宪法依据
--------------------------------------------------
· 分工原则 / 程序=物理支柱：只做字面分类（引号、主语、身体词、模态词、
  场景主语），不判“这句话是否真的表示 PC 到了某地”——那是 KP/AI 的判断。
· AI 判断权保留：不替 KP 补到达；纯场景只列候选，不自动写；没有 PC 位移
  上下文就不把场景句并入证据。
· 有序度：任何异常不抛；调用方捕获后回退原文并记 error。
· 剃刀原理：不新增状态类型、不新增开关、不调 LLM；纯函数，scene_graph
  开关关时零调用。
· 开关法：本模块无独立开关，随 ``LOCATION_SCENE_GRAPH_ENABLED``；关态
  不 import 也不调用（scene_graph 关态首行返回）。
· 逻辑锚：counts/drops/examples 可复算；同一输入同一输出，不依赖随机/时间。
"""
from __future__ import annotations

import re

MAX_EXAMPLE_CHARS = 120
MAX_EXAMPLES_PER_KIND = 3

TRACE_CATEGORIES = (
    "quoted_dropped",
    "third_person_dropped",
    "body_view_dropped",
    "modality_dropped",
    "object_pc_dropped",
)

# 引号对：开 → 闭。ASCII " / ' 用同字符开闭（成对切换）。
_QUOTE_PAIRS = (
    ("「", "」"),
    ("『", "』"),
    ("“", "”"),
    ("‘", "’"),
    ('"', '"'),
    ("'", "'"),
)
_OPEN_TO_CLOSE = dict(_QUOTE_PAIRS)
_CLOSE_TO_OPEN = {v: k for k, v in _QUOTE_PAIRS if k != v}

# 句末：。！？!?… 与换行；引号已先剥掉。
_SENT_SPLIT = re.compile(r"[。！？!?…]+|\n+")
_CLAUSE_SPLIT = re.compile(r"[，,；;、]+")
_LEAD_PUNCT = " \t\r\n，,；;、。！？!?…\"'“”‘’「」『』()（）[]【】"

# PC 主语：只认你/你们；“我/我们”在 KP 第一人称里同样是 PC，
# 保留。名字只认调用方传入的 PC 名。
_PC_PRONOUNS = ("你们", "你", "我们", "我")
# 第三人称：代词与外显名字（NPC 名由调用方传入）。
_THIRD_PRONOUNS = ("他们", "她们", "它们", "他", "她", "它")

# 句首状语：去掉后再判主语（只做字面，不猜语义）。
_LEAD_ADVERBS = (
    "慢慢地", "缓缓地", "轻轻地", "悄悄地", "静静地", "默默地", "匆匆地",
    "慢慢地", "慢慢", "缓缓", "轻轻", "悄悄", "静静", "默默", "匆匆",
    "忽然", "突然", "猛地", "猛然", "随即", "随后", "然后", "接着",
    "这时", "那时", "此刻", "当下", "马上", "立刻", "立即", "赶紧",
    "连忙", "终于", "仍然", "仍旧", "依然", "还是", "已经", "一边",
    "一面", "同时", "而后", "之后", "于是", "所以", "因此", "不过",
    "但是", "可是", "然而", "只是", "可是", "又", "便", "就", "也",
    "还", "只", "正", "却", "才", "再", "先", "已", "曾", "将", "把",
)
_LEAD_ADVERB_RE = re.compile(
    "^(?:" + "|".join(sorted((re.escape(x) for x in _LEAD_ADVERBS),
                             key=len, reverse=True)) + ")+")

# 模态/非现实：想起/记得/如果/仿佛/像/梦/回忆，再加常用
# 假设/传闻/未来计划标记。整句命中即不进运动证据。
_MODALITY_RE = re.compile(
    r"想起|记得|记起|回忆|回想|梦到|梦见|梦里|梦中|梦一般|梦一样|"
    r"如果|假如|要是|若是|倘若|万一|假设|设想|想象|幻想|憧憬|"
    r"仿佛|好像|似乎|好似|如同|犹如|宛如|就像|像是|像一|像被|像在|"
    r"也许|或许|大概|可能|说不定|恐怕|传闻|听说|据说|据传|"
    r"当年|那年|那时|从前|以前|小时候|曾经|上回|上次|"
    r"原本|本来|本该|原该|将来|以后|将来|下一次|下次|"
    r"打算|计划|准备去|想去|要去|该去|本该去|若能|若能|要是能")

# 整个人位移：用于判断“这句是 PC 在动”，而不是身体部位/视角。
# 长词在前；只收字面位移/方向，不收“站在/停在”（presence 不是到达）。
_STRONG_MOVE_RE = re.compile(
    r"走进|走入|进入|跨进|踏进|推门进|闯进|冲进|跑进|跳进|翻进|落进|"
    r"走进|进去|进来|出来|出去|上来|下去|"
    r"走到|来到|到达|抵达|赶到|前往|赶往|回到|返回|走回|绕回|退回到|"
    r"折回|退回|撤回|退出|离开|走出|出了|爬出|逃出|"
    r"上到|上了|爬上|登上|踩上|翻上|往上爬|向下爬|下到|下了|下回|爬下|跳下|"
    r"翻过|越过|穿过|绕过|绕到|落到|落地|站稳|翻过去|到了|"
    r"上去|下来|上楼|下楼|楼上|楼下|隔层|屋内|门外|"
    r"往里走|往外走|往下走|往上走|往前走|往后走|往东走|往西走|"
    r"往南走|往北走|往岸上走|走过去|走了过去|冲过去|跑过去|"
    r"往里挪|往外挪|往下挪|往上挪|往前走|往后走|往东挪|往西挪|"
    r"挪过去|挪到|挪向|挪进|挪出|"
    r"探进去|钻进去|爬进去|踏进去|迈进去")

# 否定：紧挨在位移词前两字内出现则不把该句算作“PC 真的在动”。
_NEGATION_RE = re.compile(r"[没未不别无]")

# 视角/身体动作：不是整个人。整句有 _STRONG_MOVE_RE 时保留（如“身子一翻
# 落到后院”），避免把整个人位移误杀。
# “希望/渴望/失望/指望” 里的“望”不是视角。
_VIEW_RE = re.compile(
    r"看|(?<!希)(?<!渴)(?<!失)(?<!指)望|瞧|盯|瞥|扫视|注视|打量|张望|"
    r"凝望|仰望|俯视|环视|抬头|低头|仰头|回头|转头|侧头|偏头|探头|"
    r"抬眼|垂眼|目光|视线|视野|眼前|眼眶|眼底|眼角|眼神|"
    r"看见|看到|望见|瞧见|瞥见|端详|审视|观察")

# 姿态：站/坐/蹲/跪/趴/躺/靠/贴/抵 等整体姿势；不是位移。
_POSTURE_RE = re.compile(
    r"站在|站定|站住|站着|站起|坐下|坐着|坐定|蹲在|蹲下|蹲着|"
    r"跪在|跪下|跪着|趴在|趴下|趴着|躺在|躺下|躺着|"
    r"靠在|靠着|贴着|贴住|抵在|抵着|蜷在|缩在|缩回|"
    r"蹲|跪|趴|躺|坐|站|靠|贴|抵")

# 身体部位做动作：手/脚/眼/肩/背/头/脸/膝/手指/手腕/身子/身体/腰/腿/
# 脖子 + 动作。用负向环视排除“墙头/桥头/码头/石头/木头/前头/后头/里头/
# 外头/上头/下头/尽头/山脚/墙脚/梯脚/坡脚/手电/顺手/随手/背后/背面”
# 这类地点/复合词。
_BODY_ACTION_RE = re.compile(
    r"(?:(?<!墙)(?<!桥)(?<!码)(?<!石)(?<!木)(?<!前)(?<!后)(?<!里)"
    r"(?<!外)(?<!上)(?<!下)(?<!街)(?<!村)(?<!尽)(?<!两)头|"
    r"(?<!顺)(?<!随)手(?!电|段|续|记|表|帕|绢|套|术|机)"
    r"(?:指|腕|掌|臂|肘)?|"
    r"(?<!山)(?<!墙)(?<!梯)(?<!坡)(?<!岸)(?<!船)脚"
    r"(?!印|步|掌|跟|尖|踝|迹|气)|"
    r"眼(?:睛)?|肩(?:头|膀)?|背(?:脊|部)?|脸|膝(?:盖)?|"
    r"身子|身体|腰|腿|脖子|下巴)"
    r"(?:上|下|里|中|边|前|后|侧|底|尖|尖上|头)?"
    r"(?:一|猛地|忽然|轻轻|慢慢|微微|正|还|又|已|就|便|也|才|仍|却|"
    r"停|落|移|抬|低|转|伸|缩|抖|颤|握|抓|按|扶|摸|碰|踩|踏|沉|"
    r"蜷|缩|贴|抵|垂|皱|抽|甩|挥|踢|蹬|蹭|滑|磕|撞|撑|压|顶|拿|提|放)")

# 纯场景主语（句首/分句首）：不是 PC，也不是 NPC 动作。只作 implicit 候选。
_SCENE_HEADS = (
    "光", "灯光", "月光", "日光", "火光", "汽灯", "灯", "雾", "海雾",
    "风", "海风", "雨", "水", "海水", "潮", "潮水", "浪", "海", "海面",
    "门", "门帘", "窗", "窗台", "墙", "墙头", "墙上", "楼", "楼上",
    "楼下", "屋", "屋顶", "房", "院子", "巷", "街", "路", "桥", "栈桥",
    "船", "桅灯", "码头", "堤", "岸", "石阶", "台阶", "楼梯", "木梯",
    "甲板", "板", "木板", "地板", "绳", "箱子", "木箱", "袋", "麻袋",
    "布", "灰", "尘", "影", "影子", "声", "声音", "气", "味", "血",
    "尸", "铁", "铁门", "木", "纸", "书", "笔", "枪", "刀", "杯", "碗",
    "锅", "灶", "床", "柜", "桌", "椅", "墙根", "墙角", "草", "树",
    "芦苇", "湿印", "印子", "草痕", "痕迹", "桥桩", "桩", "石", "泥",
    "沙", "土", "天", "云", "月", "星", "塔", "暗门", "地窖", "仓库",
    "茶馆", "灯塔", "旧宅", "沈家旧宅", "柜台", "帘", "脚步", "脚步",
    "脚", "手电", "灯罩", "水汽", "手腕", "口袋", "衣", "袖", "裤",
    "鞋", "帽", "围巾", "竹篓", "算盘", "抹布", "茶", "杯沿", "炉子",
    "水壶", "门缝", "缝", "铰链", "锁", "钥匙", "铜子", "找零", "盘子",
    "空气", "灰白", "地形", "地势", "前方", "四周", "四下", "里面",
    "外头", "外面", "里头", "远处", "近处", "身后", "手边", "身上",
    "脚下", "眼前", "背后", "前面", "后面", "旁边", "一处", "一片",
    "一道", "一条", "一截", "一排", "一堆", "一层", "一边", "半扇",
    "半截", "两", "三", "四", "五", "六", "七", "八", "九", "十",
    "有人", "没有人", "人", "那", "这", "它", "它们", "木板", "铁皮",
    "钉子", "木头", "钉子", "砖", "砖缝", "盐碱", "海风", "巷道",
)
_SCENE_HEAD_RE = re.compile(
    "^(?:" + "|".join(sorted((re.escape(x) for x in _SCENE_HEADS),
                             key=len, reverse=True)) + ")")


def _text(value) -> str:
    return str(value if value is not None else "")


def _clip(text, limit: int = MAX_EXAMPLE_CHARS) -> str:
    s = re.sub(r"\s+", " ", _text(text)).strip()
    return s if len(s) <= limit else s[:limit] + "…"


def _strip_leading(s: str) -> str:
    """去掉句首标点/空白/常见状语，返回用于判主语的后半。"""
    cur = s.strip(_LEAD_PUNCT)
    while True:
        nxt = _LEAD_ADVERB_RE.sub("", cur).strip(_LEAD_PUNCT)
        if nxt == cur:
            return cur
        cur = nxt


def _quote_spans(text: str) -> list[tuple[int, int]]:
    """返回引号区间（含引号本身）；未闭合的开引号到文末算一段。"""
    spans: list[tuple[int, int]] = []
    stack: list[tuple[str, int]] = []
    for i, ch in enumerate(text):
        if ch in _OPEN_TO_CLOSE:
            op = ch
            cl = _OPEN_TO_CLOSE[op]
            if op == cl:
                # ASCII 单/双引号：成对切换；词内 apostrophe 不当引号。
                if op == "'" and 0 < i < len(text) - 1 \
                        and text[i - 1].isalnum() and text[i + 1].isalnum():
                    continue
                if stack and stack[-1][0] == op:
                    _, st = stack.pop()
                    spans.append((st, i))
                else:
                    stack.append((op, i))
                continue
            stack.append((op, i))
        elif ch in _CLOSE_TO_OPEN:
            op = _CLOSE_TO_OPEN[ch]
            # 找最近同开引号（允许中间有别的引号时先不破坏栈）。
            if stack and stack[-1][0] == op:
                _, st = stack.pop()
                spans.append((st, i))
            else:
                # 错位/游离闭引号：忽略（不把正文当引号）。
                continue
    for op, st in stack:
        spans.append((st, len(text) - 1))
    return spans


def strip_quotes(text) -> tuple[str, list[tuple[int, int]]]:
    """剥掉引号内容（含引号），返回 ``(cleaned, spans)``。"""
    s = _text(text)
    spans = _quote_spans(s)
    if not spans:
        return s, []
    # 合并重叠区间（嵌套引号时可能重叠；相邻但不重叠的引号保持独立）。
    spans = sorted(spans)
    merged: list[list[int]] = []
    for st, en in spans:
        if merged and st <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], en)
        else:
            merged.append([st, en])
    out = list(s)
    for st, en in merged:
        for i in range(max(0, st), min(len(out), en + 1)):
            out[i] = " "
    return "".join(out), [(st, en) for st, en in merged]


def split_sentences(text) -> list[str]:
    """按句末标点/换行切句；不跨段合并。"""
    s = _text(text)
    parts: list[str] = []
    last = 0
    for m in _SENT_SPLIT.finditer(s):
        seg = s[last:m.start()].strip()
        if seg:
            parts.append(seg)
        last = m.end()
    seg = s[last:].strip()
    if seg:
        parts.append(seg)
    return parts


def _clauses(sentence: str) -> list[str]:
    return [x.strip() for x in _CLAUSE_SPLIT.split(sentence) if x.strip()]


def _starts_with_any(s: str, items) -> bool:
    return any(x and s.startswith(x) for x in items)


def _subject_of(clause: str, pc_name: str, npc_names) -> str:
    """分句主语粗分：pc / third / body / scene / none。"""
    s = _strip_leading(clause)
    if not s:
        return "none"
    # “你的手电/你的身后”= 物/景，不是 PC 主语；“你的手/你的视线”= 身体/视角。
    for poss in ("你们的", "我们的", "你的", "我的"):
        if s.startswith(poss):
            rest = _strip_leading(s[len(poss):])
            if _BODY_ACTION_RE.match(rest) or _VIEW_RE.match(rest):
                return "body"
            return "scene"
    if _starts_with_any(s, _PC_PRONOUNS):
        return "pc"
    if pc_name and s.startswith(pc_name):
        return "pc"
    if _starts_with_any(s, _THIRD_PRONOUNS):
        return "third"
    for name in npc_names or ():
        if name and s.startswith(name):
            return "third"
    if _BODY_ACTION_RE.match(s) or _VIEW_RE.match(s) or _POSTURE_RE.match(s):
        return "body"
    if _SCENE_HEAD_RE.match(s):
        return "scene"
    return "none"


def _has_strong_move(clause: str) -> bool:
    return bool(_STRONG_MOVE_RE.search(clause))


def _has_non_negated_move(text: str) -> bool:
    """文本里是否有未被“没/未/不/别/无”紧邻否定的整个人位移词。"""
    for m in _STRONG_MOVE_RE.finditer(text):
        prefix = text[max(0, m.start() - 2):m.start()]
        if not _NEGATION_RE.search(prefix):
            return True
    return False


def _body_view_clause(clause: str) -> bool:
    """分句是否身体/视角（不是整个人）——整句有强位移时由调用方豁免。

    视角词可在分句中段（“只能看见…”）；姿态/身体部位只在**主语后开头**才算，
    避免把“靠墙”“顺手”“二楼靠墙”里的字面词误判成身体动作。
    """
    s = _strip_leading(clause)
    # 去掉句首 PC 主语，检查其后的谓语部分。
    for p in _PC_PRONOUNS:
        if s.startswith(p):
            s = s[len(p):].strip(_LEAD_PUNCT)
            break
    if _VIEW_RE.search(s):
        return True
    if _POSTURE_RE.match(s):
        return True
    if _BODY_ACTION_RE.match(s):
        return True
    return False


def _has_modality(sentence: str) -> bool:
    return bool(_MODALITY_RE.search(sentence))


_CONDITIONAL_RE = re.compile(
    r"^(?:如果|假如|要是|若是|倘若|万一|假设|设想|若)")


def _starts_conditional(sentence: str) -> bool:
    return bool(_CONDITIONAL_RE.match(_strip_leading(sentence)))


# 义务/未然/将来标记：出现在整个人位移词前 10 字内 → 位移未发生。
# 「得」排除 记得/觉得/取得/获得/使得/晓得/值得… 这类复合词里的得。
_OBLIGATION_RE = re.compile(
    r"必须|必需|务必|应该|应当|理应|本应|该当|"
    r"(?<![觉记取获使得晓值舍赢懂懒免])得|"
    r"要|将|会|需要|需|准备|打算|计划|将要|即将|快要|最好|不妨|"
    r"若|如果|假如|倘若|要是|万一")


def _has_obligation_move(clause: str) -> bool:
    """分句里是否有「义务/未然标记 + 整个人位移」。"""
    for m in _STRONG_MOVE_RE.finditer(clause):
        prefix = clause[max(0, m.start() - 10):m.start()]
        if _OBLIGATION_RE.search(prefix):
            return True
    return False


def _only_negated_move(clause: str) -> bool:
    """分句里的整个人位移是否**全被否定**（没/未/不/别/无 紧邻）。"""
    if not _STRONG_MOVE_RE.search(clause):
        return False
    return not _has_non_negated_move(clause)


def _has_unreal_move(clause: str) -> bool:
    """义务/未然/否定下的位移：不是已发生的到达。"""
    return _has_obligation_move(clause) or _only_negated_move(clause)


def _mentions_pc(seg: str, pc_name: str = "") -> bool:
    return bool(seg) and (any(p in seg for p in _PC_PRONOUNS)
                          or bool(pc_name and pc_name in seg))


def _object_pc_clause(clause: str, pc_name: str = "") -> bool:
    """把字句/被动里 PC 作宾语：``把/将/被`` 近旁有 PC 且分句有位移词。

    只认字面结构，不判谁对谁错：
    · 把/将 + …（≤16 字）+ 你/我/PC 名 + 位移；
    · 被字句只认 PC 在句首的「你（们）/我（们）/PC名 + 被 + … + 位移」
      （「石缝里出来的——你听见有东西被擦过」里的「被」不是 PC 被动）。
    分句无位移词 → 不算（「把钥匙给你」不是位移）。
    """
    s = _text(clause)
    if not s or not _STRONG_MOVE_RE.search(s):
        return False
    for m in re.finditer(r"[把将]", s):
        if _mentions_pc(s[m.end():m.end() + 16], pc_name):
            return True
    stripped = _strip_leading(s)
    names = list(_PC_PRONOUNS) + ([pc_name] if pc_name else [])
    for p in names:
        if stripped.startswith(p) and re.match(
                re.escape(p) + r"(?:们)?(?:刚才|忽然|猛地|一下|又|就|也|便|正)?被",
                stripped):
            return True
    return False


# 落点词：把字句/被动里 PC 被搬到某处后**站稳/落到**才算到达。
_LANDING_RE = re.compile(
    r"落到|落地|落进|站稳|站定|站住|到了|走到了|停在|躺在|坐在|摔在|"
    r"落在|抵在|搁在|踩到|踏上|上岸|上了岸|停下|立住")


def _landing_marker(text) -> str:
    m = _LANDING_RE.search(_text(text))
    return m.group(0) if m else ""


def _sentence_pc_strong(clauses, subj_list) -> bool:
    """整句是否有“PC 主语 + 整个人位移”的分句（豁免身体/视角误杀）。

    身体部位分句（“身子一翻落到后院”）在句内已有 PC 主语时也算整体位移：
    “落到”是整个人落点，不是手/眼单独动作。纯物体/场景分句不算。
    """
    if not any(s == "pc" for s in subj_list):
        return False
    for clause, subj in zip(clauses, subj_list):
        if subj in ("pc", "body") and _has_strong_move(clause) \
                and _has_non_negated_move(clause):
            return True
    return False


def filter_narrative(kp_text, pc_name: str = "", npc_names=()) -> dict:
    """KP 叙事 → 过滤结果 dict（见模块 docstring）。永不抛（调用方可再兜底）。"""
    original = _text(kp_text)
    npc_names = tuple(sorted({_text(x).strip() for x in (npc_names or ())
                              if _text(x).strip()}, key=len, reverse=True))
    pc_name = _text(pc_name).strip()

    cleaned, spans = strip_quotes(original)
    quote_examples = [_clip(original[st:en + 1]) for st, en in spans]

    counts = {k: 0 for k in TRACE_CATEGORIES}
    counts.update({"scene_only_dropped": 0, "kept": 0})
    drops: list[dict] = []
    implicit: list[dict] = []
    examples: dict[str, list[str]] = {k: [] for k in TRACE_CATEGORIES}
    examples["scene_only_dropped"] = []
    kept: list[str] = []
    scene_sentences: list[str] = []
    object_all: list[str] = []

    for sent in split_sentences(cleaned):
        if not sent:
            continue
        clauses = _clauses(sent)
        if not clauses:
            continue
        subj_list: list[str] = []
        prev = "none"
        for clause in clauses:
            subj = _subject_of(clause, pc_name, npc_names)
            if subj == "none" and prev == "pc":
                subj = "pc"
            subj_list.append(subj)
            if subj in ("pc", "third", "body", "scene"):
                prev = subj
            # none 不覆盖 prev（继续继承上一个明确主语）

        # 4) 模态：条件句整句不进（避免只留后半句）；非条件句只丢命中模态的
        #    分句（「回到一楼…雾似乎散了一些」不能因后半句的“似乎”丢掉到达）。
        #    modality 类同时收「义务/未然/否定下的位移」。
        mod_clauses = [c for c in clauses
                       if _has_modality(c) or _has_unreal_move(c)]
        unreal_hit = any(_has_unreal_move(c) for c in clauses)
        if mod_clauses and _starts_conditional(sent):
            counts["modality_dropped"] += 1
            drops.append({"reason": "modality_dropped", "sentence": _clip(sent),
                          "detail": "条件/假设整句"})
            if len(examples["modality_dropped"]) < MAX_EXAMPLES_PER_KIND:
                examples["modality_dropped"].append(_clip(sent))
            continue
        modality_hit = bool(mod_clauses)

        pc_strong = _sentence_pc_strong(clauses, subj_list)
        kept_clauses: list[str] = []
        scene_clauses: list[str] = []
        object_clauses: list[str] = []
        third_hit = False
        body_hit = False
        object_hit = False
        for clause, subj in zip(clauses, subj_list):
            if _has_modality(clause) or _has_unreal_move(clause):
                continue
            if _object_pc_clause(clause, pc_name):
                # 把字句/被动：PC 是宾语，这个位移不是 PC 自己走到。
                object_hit = True
                object_clauses.append(clause)
                continue
            if subj == "third":
                third_hit = True
                continue
            if subj == "scene" or subj == "none":
                scene_clauses.append(clause)
                continue
            if subj == "body":
                # 身体部位不是整个人；只有同句已有 PC 整个人位移时保留，
                # 作为 PC 位移的句内主语锚（落到/走进…）。
                if pc_strong:
                    kept_clauses.append(clause)
                else:
                    body_hit = True
                continue
            # subj == "pc"
            if pc_strong:
                kept_clauses.append(clause)
                continue
            if _body_view_clause(clause):
                body_hit = True
                continue
            kept_clauses.append(clause)

        if modality_hit:
            counts["modality_dropped"] += 1
            drops.append({"reason": "modality_dropped", "sentence": _clip(sent),
                          "detail": ("义务/未然/否定分句" if unreal_hit
                                     else "模态/回忆/假设分句")})
            if len(examples["modality_dropped"]) < MAX_EXAMPLES_PER_KIND:
                examples["modality_dropped"].append(_clip(sent))
        if object_hit:
            counts["object_pc_dropped"] += 1
            object_all.extend(object_clauses)
            drops.append({"reason": "object_pc_dropped", "sentence": _clip(sent),
                          "detail": "把字句/被动：PC 作宾语，位移非 PC 到达"})
            if len(examples["object_pc_dropped"]) < MAX_EXAMPLES_PER_KIND:
                examples["object_pc_dropped"].append(_clip(sent))
        if third_hit:
            counts["third_person_dropped"] += 1
            drops.append({"reason": "third_person_dropped", "sentence": _clip(sent),
                          "detail": "第三人称/NPC 主语"})
            if len(examples["third_person_dropped"]) < MAX_EXAMPLES_PER_KIND:
                examples["third_person_dropped"].append(_clip(sent))
        if body_hit:
            counts["body_view_dropped"] += 1
            drops.append({"reason": "body_view_dropped", "sentence": _clip(sent),
                          "detail": "身体部位/视角/姿态，非整个人"})
            if len(examples["body_view_dropped"]) < MAX_EXAMPLES_PER_KIND:
                examples["body_view_dropped"].append(_clip(sent))
        if scene_clauses:
            counts["scene_only_dropped"] += 1
            scene_sent = "，".join(scene_clauses) + "。"
            scene_sentences.append(scene_sent)
            implicit.append({"sentence": _clip(scene_sent), "reason": "scene_only"})
            if len(examples["scene_only_dropped"]) < MAX_EXAMPLES_PER_KIND:
                examples["scene_only_dropped"].append(_clip(scene_sent))

        if kept_clauses:
            kept_sent = "，".join(kept_clauses) + "。"
            kept.append(kept_sent)
            counts["kept"] += 1

    filtered = "\n".join(kept).strip()
    scene_text = "\n".join(scene_sentences).strip()
    pc_movement = _has_non_negated_move(filtered) if filtered else False
    arrival_text = filtered
    if pc_movement and scene_text:
        arrival_text = (filtered + "\n" + scene_text).strip()
    object_pc = {
        "hit": bool(object_all),
        "clauses": [_clip(x) for x in object_all[:MAX_EXAMPLES_PER_KIND]],
        # 落点只认 filtered（PC 主语分句）里的词；把/被分句本身不算落点。
        "landing": _landing_marker(filtered) if object_all else "",
    }

    if spans:
        counts["quoted_dropped"] = len(spans)
        for ex in quote_examples[:MAX_EXAMPLES_PER_KIND]:
            examples["quoted_dropped"].append(ex)

    return {
        "original": original,
        "quote_stripped": cleaned,
        "filtered": filtered,
        "scene_text": scene_text,
        "arrival_text": arrival_text,
        "pc_movement": bool(pc_movement),
        "counts": counts,
        "drops": drops,
        "implicit_candidates": implicit,
        "object_pc": object_pc,
        "examples": examples,
        "original_chars": len(original),
        "filtered_chars": len(filtered),
        "quote_spans": len(spans),
    }
