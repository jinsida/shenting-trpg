# -*- coding: utf-8 -*-
"""NPC 内层池与 play_brief
================================================================

定位
----
把「预生成的人物**内层**」当库存存放，并提供五个纯后台面：

1. **存**：`save_card`（只追加，不改）；
2. **绑**：`bind_pool_card`（卡侧写 card_id↔entity_id；实体侧只写
   `pool_card_id` 一个字段；**不写名字、不转写**）；
   接线入口 `bind_next_unused`（无卡才取池中下一张 unused；池空/已有卡 → None）；
3. **读**：`has_cards` / `get_card` / `list_cards` / `next_unused_card` / `find_bound_card`；
4. **渲染**：`play_brief` / `render_play_brief`（给 KP 的四行短笺）；
5. **持久化**：池正文走 `coc/npc_pool_store` 的**每会话独立文件**
   （`<SAVES_DIR>/npc_pool/<session_id>/npc_pool.json`），**不进 StateStore 快照**。

存储落点与原因
--------------
池正文放在每会话独立文件，不进会话快照：若池随会话快照落档，补池晚于存档
写卡就会在下一轮 `restore` 时丢，落档前只能靠收尾钩子等后台补池。改成
**独立仓库**后：

- 池正文只在会话文件里，`state.snapshot()` 不再有池；
- 实体侧只留 `pool_card_id`（会话快照里唯一与池相关的字段）；
- 消费（绑卡）与生产（补池）各自立即写仓库，**落档不再 flush 补池**；
- 引擎每轮 `restore` 只还原 StateStore，不动池文件 → 池不会因「存档早于
  补池完成」而缩水；
- 旧档 `state.typed_data.npc_pool` 在 `_load_session` 时一次性迁移到文件并从
  StateStore 删除（不双写；迁移入口在 `coc/npc_pool_store.migrate_legacy`）。

宪法依据
-------------------------------------------------
· 分工原则（程序管客观是否，AI 管叙事应该）：模块只做 schema、枚举校验、
  引用校验、读写落库。内层内容由预生成阶段（人写 / 别处生成）给出；程序**不
  生成、不改写、不补全**人物内容，也不判断卡里写得好不好。「这个名字、这个
  外貌」由 KP 在叙事里给，程序不代写。
· 第一设计原则（只预设状态，不预设剧情）：池里存的是**状态**（过去、恐惧、
  习惯、说话方式、表面/底下的矛盾），不是剧情走向；play_brief 只陈述状态。
· AI 判断权保留（引擎不预判、不接管、不兜底）：绑定只落关联，不把 inner /
  secret 转写成事实条目；要成事实仍走既有提取 / `declare_change` 那条唯一
  事实写入路径（「无转写」）。冲突时 entry 为准：实体已有名字时程序
  一个字都不写——名字归 KP。
· 盲 AI 原则：play_brief 只出现「KP 给的名字 / 内层综合的演法 / 台词 / 边界」
  四类世界内描述，不出现键名、权重、池、卡、秘密这些系统零件；secret 只以
  flag + hints 露面，content 永远不进短笺。
· 剃刀原理：只改存储与绑定落点；不接生成器 LLM、不接 KP 提示、不注册
  工具、不做 UI、不做解绑/改卡/池索引。「底色」只用结构胶
  （过去 / 矛盾 / 最怕 / 平时）连作者写好的材料，**不新造性格句表**。
· 有序度：坏档/缺字段/未知枚举按显式校验处理（写面抛 ValueError，不静默猜）；
  读面（get/list/next/find/play_brief）一律容错返回空，不因坏卡抛异常炸调用方；
  池文件读失败 → 空池、文件写失败才抛（由接线层记错，不阻断本轮叙事）。
· 开关法：没有任何调用时零读取、零写入、零 trace；不读 config 开关、不注册
  模块/工具、不注入上下文——删掉本模块即逐字回到加它之前。
· 状态存储唯一写入：StateStore 侧的写入只有实体 `pool_card_id`
  （`state.set_entity_field` 公开面）；池正文走独立仓库，不碰 StateStore 私有
  字段；旧档删除走 `state.clear_data` 公开删除面。

数据模型
--------
**池文件**（card_id → 卡；`coc/npc_pool_store` 负责原子读写）::

    {"card_id": str,
     "depth": flat|ordinary|complex,
     "inner": {"history": str,          # 过去（可空）
               "fears": [str],           # 恐惧
               "habits": [str],          # 习惯
               "voice": str,             # 说话方式
               "contradiction": str},    # 表面/底下的矛盾点（可空）
     "secret": null | {"content": str,
                       "visibility": never|hook|conditional|always,
                       "hints": [str], "stages": [str], "reveal_state": str},
     "status": unused|bound,
     "bound_entity_id": str}

**会话快照**（StateStore 实体 data 顶层）只多一个字段::

    "pool_card_id": str        # 该 NPC 绑定的池卡 id（无卡 = 字段不存在）

· **只追加，不改**：卡正文一经 `save_card` 落库不再改写；同一个
  card_id 再存 → ValueError（原卡一字不动）。schema 外字段不落库。
· 唯一「改」的例外是绑定记录本身：`bind_pool_card` 只写
  `status=bound` / `bound_entity_id=<实体>` 两个字段——inner / secret 一字不动。
· **flat 可以没有 history、可以没有 secret**：二者都按「空」
  表示（history="" / secret=null），不编造占位内容。深度只是标注，不做内容
  配比校验（程序不判内容好坏——分工原则）；「3 flat / 1 ordinary / 1 complex」
  是预生成阶段的目标分布，不是本模块的运行时约束。
· **不预生成配对**：卡里没有 role_fit / role_slot / archetype，绑定也不看职业
  或剧情（「无匹配」）。卡与实体的关系只有一条：谁绑了谁。

绑定
------------------
`bind_pool_card(state, entity_id, card_id="")`：

- KP 引入新 NPC 时先给 role / name / appearance，程序只负责**取卡**：
  - 显式给 card_id → 用这张 unused 卡；
  - 不给 → `next_unused_card`（池里按 card_id 排序的第一张 unused，「下一张」）。
- 写入两处、只写关联：
  - 卡侧 `status=bound` / `bound_entity_id=entity_id`（写会话文件）；
  - 实体侧 `pool_card_id=card_id`（写 StateStore；**只有这一个字段**）。
  inner / secret 内容不写实体、不写条目、不转写。
- 校验（任一不通过 → ValueError、不落库、两边都不动）：实体已注册、实体已有
  KP 给的名字（没有名字就不该绑：程序不代写名字）、卡已登记、卡未绑定、实体
  未绑别的池卡、重复绑定报错（不幂等）。
- 读档旧实体：实体没有 `pool_card_id` 时 `find_bound_card` 回退扫池（按卡侧
  `bound_entity_id`），旧档迁移会顺手补写该字段（幂等）。

play_brief
------------------------
::

    【NPC】KP 给的名字
    【底色】内层综合成「怎么演」
    【台词】voice 1–2 句
    【边界】flag + hints（无 secret 不写）

· 【NPC】取实体的 `core.name`（KP 给的）；实体无名 → 整张不渲染（返回 ""）。
· 【底色】把 inner 里**作者写好的**材料按固定顺序用结构胶连成一句：
  过去（history）→ 矛盾（contradiction）→ 最怕（fears）→ 平时（habits），
  `；` 连接。程序只加这四个结构前缀、去掉句末标点避免「。；」，不新增、
  推断、补写人物内容；空段跳过（flat 因此更短——flat 卡也可以
  有 brief，只是短）。
· 【台词】取 voice 的前 1–2 句（按 。！？!?… 切句，纯结构截取，不改写、不补
  句）；voice 为空 → 该行省略。
· 【边界】secret.visibility 渲染成一句白话 flag，再接最多 2 条 hints；
  **不出现 secret.content**；**secret 为 null（flat 常见）→ 不写边界**；
  secret 在但没有任何材料（content/hints/stages/reveal_state 全空）→ 同样不写
  （不替作者编边界）。flag 一律无主语（卡 schema 没有性别字段，写「他/她」就
  是程序替作者猜——分工原则）。
· 无机制词：渲染文本不含 card_id / depth / inner / history / fears / habits /
  voice / contradiction / secret / content / visibility / hints / stages /
  reveal_state / status / unused / bound / npc_pool / pool / card / flat /
  ordinary / complex 等字样（模块内 `BRIEF_BANNED` + `brief_has_banned()`
  提供字面核对口）。
· 无 card（没绑卡 / 卡不存在 / 实体无名）→ ""（不渲染）。
"""
from __future__ import annotations

from typing import Any

from coc import npc_pool_store as _store  # noqa: E402  （池正文每会话一个文件，不进 StateStore 快照）

MODULE_NAME = "npc_pool"
# 旧档池类型名（只读兼容/迁移用；本模块**不再注册**这个 StateStore 类型）
LEGACY_STATE_TYPE = "npc_pool"

# ---- 枚举 ----
# 深度三枚举：薄 / 普通 / 复杂（只是标注，不做内容配比校验——分工原则）
DEPTHS = ("flat", "ordinary", "complex")
# 卡状态二枚举：未绑定库存 / 已绑定实体
CARD_STATUSES = ("unused", "bound")
# 内层段（顺序即落库顺序）：过去 / 恐惧 / 习惯 / 说话方式 / 矛盾点
INNER_KEYS = ("history", "fears", "habits", "voice", "contradiction")
INNER_LIST_KEYS = ("fears", "habits")
# 底细可见性四枚举（play_brief 只渲染成 flag，不渲染 content）
VISIBILITIES = ("never", "hook", "conditional", "always")
SECRET_KEYS = ("content", "visibility", "hints", "stages", "reveal_state")

# ---- 卡字段（schema 冻结，顺序即落库顺序）----
CARD_FIELDS = ("card_id", "depth", "inner", "secret", "status", "bound_entity_id")
# ---- 会话侧唯一相关字段（实体 data 顶层；不存池正文）----
POOL_CARD_FIELD = "pool_card_id"

# ---- play_brief 渲染参数 ----
# 恐惧 / 习惯各取前几条（底色要短；再多是说明书）
MAX_INNER_ITEMS = 3
# 台词句数（1–2 句）
MAX_SPEECH_SENTENCES = 2
# 边界 hints 条数（再多就是清单，不是短笺）
MAX_HINTS = 2
# 单行保底字符上限（防作者写超长段；只截断，不改写）
MAX_LINE_CHARS = 200
# 边界 flag 白话句（visibility → 一句话；不含「秘密/权重/卡」这类系统词）。
# 一律**无主语**：卡 schema 没有性别字段，写「他/她」就是程序替作者猜（分工原则）。
VISIBILITY_LINES = {
    "never": "这事不会主动提，也问不出来。",
    "hook": "只有被人挑明，才可能松一点口。",
    "conditional": "要等一个具体的由头，才可能开口。",
    "always": "自己就会提起。",
}
# play_brief 里**绝不允许**出现的字样（无键名/权重/pool/card/secret）
BRIEF_BANNED = ("card_id", "depth", "inner", "history", "fears", "habits",
                "voice", "contradiction", "secret", "content", "visibility",
                "hints", "stages", "reveal_state", "status", "unused", "bound",
                "npc_pool", "pool", "card", "flat", "ordinary", "complex",
                "权重", "特质", "性格池")
# 句末标点（台词截句与底色结构胶的标点卫生；只按标点处理，不判语义）
_SENTENCE_ENDS = "。！？!?…"
# 句末后仍归本句的收尾符号（引号/括号；防止「“按规矩来。”」被拆成两句）
_SENTENCE_CLOSERS = "”’」』）)》】"


# ============================================================
# 归一 / 校验（写面：不合法直接 ValueError，不静默猜）
# ============================================================
def _as_str(value: Any, limit: int = 0) -> str:
    """任意值 → 去两端空白的字符串（None → ""）；limit>0 时截断（只截不改写）。"""
    text = str(value if value is not None else "").strip()
    return text[:limit] if limit > 0 else text


def _as_str_list(value: Any, limit: int = 0) -> list[str]:
    """任意值 → 字符串列表（非列表 → []；逐项去空白、丢空项、保序不合并）。"""
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        text = _as_str(item, limit)
        if text:
            out.append(text)
    return out


def _one_line(value: Any) -> str:
    """把文本压成单行（空白/换行折成一个空格）；只做卫生，不改字。"""
    return " ".join(_as_str(value).split())


def _strip_end(text: str) -> str:
    """去掉句末标点（底色各段用 `；` 连接，避免出现「。；」）。"""
    return _as_str(text).rstrip(_SENTENCE_ENDS)


def _normalize_inner(raw: Any) -> dict:
    """inner 归一成五段；非 dict → ValueError；至少要有一段可演的东西。

    · history / contradiction 是字符串（可空）；fears / habits 是字符串列表；
    · voice 是字符串；
    · 五段全空 → ValueError：一张什么都没有的卡没有库存价值，也渲染不出 brief
      （这是**完备性**检查，不判内容好坏——分工原则）。
    """
    if raw is None:
        data: dict = {}
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ValueError("inner 必须是 dict（含 history/fears/habits/voice/contradiction）")
    inner = {
        "history": _as_str(data.get("history")),
        "fears": _as_str_list(data.get("fears")),
        "habits": _as_str_list(data.get("habits")),
        "voice": _as_str(data.get("voice")),
        "contradiction": _as_str(data.get("contradiction")),
    }
    if not (inner["history"] or inner["fears"] or inner["habits"]
            or inner["voice"] or inner["contradiction"]):
        raise ValueError(
            "inner 至少要有一段（history / fears / habits / voice / contradiction）")
    return inner


def _normalize_secret(raw: Any) -> dict | None:
    """secret 归一：None / 空 dict → None（无底细）；其余必须 dict。

    visibility 必须四枚举之一（缺省 never）。本函数只做类型/枚举校验与卫生，
    不判 content 写得好不好。
    """
    if raw is None or raw == {}:
        return None
    if not isinstance(raw, dict):
        raise ValueError("secret 必须是 dict 或 null")
    visibility = _as_str(raw.get("visibility")) or "never"
    if visibility not in VISIBILITIES:
        raise ValueError(
            f"未知可见性 '{visibility}'（合法：{list(VISIBILITIES)}）")
    return {
        "content": _as_str(raw.get("content")),
        "visibility": visibility,
        "hints": _as_str_list(raw.get("hints")),
        "stages": _as_str_list(raw.get("stages")),
        "reveal_state": _as_str(raw.get("reveal_state")),
    }


def normalize_card(raw: Any) -> dict:
    """把外部给的卡归一成 schema 全形（只保留 schema 内字段），非法值抛 ValueError。

    校验（只校验客观合法性与 schema 完整性，不判内容好坏——分工原则）：
      · card_id 必填；
      · depth 必须三枚举之一；
      · inner 必须能归一且至少有一段（见 `_normalize_inner`）；
      · secret 可空；给了就必须是 dict，visibility 四枚举（缺省 never）；
      · 新卡 status 只能是 unused（"" 也行）——bound 只能由 `bind_pool_card`
        写，不允许外部伪造绑定态。
    归一（只做类型/卫生，不改写内容）：列表去空白丢空项；schema 外字段丢弃
    （含误塞的 role / name / appearance / persona / goals / relations / stats /
    entity_card——「不存外层」）。`bound_entity_id` 一律写 ""。
    """
    if not isinstance(raw, dict):
        raise ValueError("card 必须是 dict")
    card_id = _as_str(raw.get("card_id"))
    if not card_id:
        raise ValueError("card_id 不能为空")
    depth = _as_str(raw.get("depth"))
    if depth not in DEPTHS:
        raise ValueError(f"未知深度 '{depth}'（合法：{list(DEPTHS)}）")
    status = _as_str(raw.get("status")) or "unused"
    if status not in CARD_STATUSES or status == "bound":
        raise ValueError(
            f"新卡状态只能是 unused（'{card_id}' 给的是 '{status}'；"
            f"绑定请走 bind_pool_card）")

    return {
        "card_id": card_id,
        "depth": depth,
        "inner": _normalize_inner(raw.get("inner")),
        "secret": _normalize_secret(raw.get("secret")),
        "status": "unused",
        "bound_entity_id": "",
    }


def _copy_card(card: dict) -> dict:
    """返回卡副本（嵌套段深一层拷贝，防调用方就地改污染仓库）。"""
    out = dict(card)
    inner = out.get("inner")
    if isinstance(inner, dict):
        inner = dict(inner)
        for key in INNER_LIST_KEYS:
            if isinstance(inner.get(key), list):
                inner[key] = list(inner[key])
        out["inner"] = inner
    secret = out.get("secret")
    if isinstance(secret, dict):
        secret = dict(secret)
        for key in ("hints", "stages"):
            if isinstance(secret.get(key), list):
                secret[key] = list(secret[key])
        out["secret"] = secret
    return out


# ============================================================
# 存（只追加，不改；池正文写每会话独立文件）
# ============================================================
def save_card(state, card: dict) -> dict:
    """把一张内层卡存进池，返回落库后的卡副本。

    落点：`coc/npc_pool_store`（每会话一个 npc_pool.json；原子写）。
    只追加：同一个 card_id 已存在 → ValueError，**原卡一字不动**；
    schema 外字段不落库；新卡 status 恒为 unused、bound_entity_id 恒为 ""。
    """
    normalized = normalize_card(card)
    card_id = normalized["card_id"]
    if get_card(state, card_id) is not None:
        raise ValueError(
            f"池只追加不改：卡 '{card_id}' 已存在（改卡不在本批范围）")
    try:
        _store.put(state, normalized, only_add=True)
    except ValueError as exc:
        if "已存在" in str(exc):
            raise ValueError(
                f"池只追加不改：卡 '{card_id}' 已存在"
                f"（改卡不在本批范围）") from exc
        raise
    return _copy_card(normalized)


def get_card(state, card_id: str) -> dict | None:
    """按 card_id 读一张卡；不存在/坏档 → None（读面容错，不抛）。"""
    cid = _as_str(card_id)
    if not cid:
        return None
    try:
        raw = _store.get_card(state, cid)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到就当没有
        return None
    return raw if isinstance(raw, dict) and raw else None


def has_cards(state) -> bool:
    """池里是否有卡（只读探针；**不注册类型、不建文件、不写 audit**）。

    「池空」是整套功能的天然关态：生成器没开 / 生成失败 / 新会话没开池 →
    这里返回 False，绑定与 play_brief 注入都在第一步直接返回。
    判据 = 会话仓库里的卡表非空（文件不存在 = 空池）；读失败按「没有池」处理。
    """
    try:
        return bool(_store.cards(state))
    except Exception:      # noqa: BLE001 - 只读防呆：探测失败按空池
        return False


def list_cards(state) -> list[dict]:
    """列出池里的卡（按 card_id 排序）。坏档跳过，不抛。"""
    try:
        table = _store.cards(state)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到 = 空池
        return []
    # `_store.cards` 已返回深拷贝；这里不再二次拷贝（绑卡热路径）。
    out = [c for c in table.values() if isinstance(c, dict) and c]
    out.sort(key=lambda c: _as_str(c.get("card_id")))
    return out


def next_unused_card(state) -> dict | None:
    """取池里按 card_id 排序的第一张 unused 卡（「下一张」）；没有 → None。

    确定性：排序键是 card_id，不掺随机、不按职业/剧情（「无匹配」）。
    """
    for card in list_cards(state):
        if _as_str(card.get("status")) != "bound":
            return card
    return None


def _entity_pool_card_id(state, entity_id: str) -> str:
    """读实体 data 顶层 `pool_card_id`（会话里唯一与池相关的字段）；坏档 → ""。"""
    try:
        ent = state.get_entity(entity_id)
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    data = ent.get("data") if isinstance(ent, dict) else None
    return _as_str(data.get(POOL_CARD_FIELD)) if isinstance(data, dict) else ""


def find_bound_card(state, entity_id: str) -> dict | None:
    """按实体反查其绑定的池卡；没绑/坏档 → None（读面容错，不抛）。

    快路径读实体 `pool_card_id`（会话快照里只有这一个字段），再核对卡侧
    `bound_entity_id`；旧实体没有该字段时回退扫池（按卡侧绑定），做兼容读。
    """
    eid = _as_str(entity_id)
    if not eid:
        return None
    cid = _entity_pool_card_id(state, eid)
    if cid:
        card = get_card(state, cid)
        if (card is not None
                and _as_str(card.get("status")) == "bound"
                and _as_str(card.get("bound_entity_id")) == eid):
            return card
    for card in list_cards(state):
        if (_as_str(card.get("status")) == "bound"
                and _as_str(card.get("bound_entity_id")) == eid):
            return card
    return None


def _entity_name(state, entity_id: str) -> str:
    """读实体 KP 给的名字（core.name）；实体不存在/坏档 → ""（读面容错）。"""
    try:
        ent = state.get_entity(entity_id)
    except Exception:      # noqa: BLE001 - 只读防呆
        return ""
    data = ent.get("data") if isinstance(ent, dict) else None
    core = data.get("core") if isinstance(data, dict) else None
    return _as_str(core.get("name")) if isinstance(core, dict) else ""


# ============================================================
# 绑（卡侧 card_id↔entity_id；实体侧只写 pool_card_id）
# ============================================================
def bind_pool_card(state, entity_id: str, card_id: str = "") -> dict:
    """把池卡绑到一个已登记实体上，返回 `{card_id, entity_id, depth, card, name}`。

    写入面（**只有两处、只写关联**）：
      · 卡侧（池文件）：`status="bound"`、`bound_entity_id=entity_id`
        （inner/secret 一字不动）；
      · 实体侧（StateStore）：`pool_card_id=card_id`（顶层一个字段；名字/简介/
        条目一个字节不改，inner / secret 不转写）。
    会话快照里因此只有 card_id，没有池正文。

    取卡：
      · 给了 card_id → 用这张（必须是 unused）；
      · 没给 → `next_unused_card`（按 card_id 排序的第一张 unused）。
      不按 role / name / 职业 / 剧情匹配——无 role_fit、无槽位。

    校验（不通过抛 ValueError、不落库、两边都不动）：
      · entity_id 非空、实体已注册、实体已有 KP 给的名字（程序不代写名字）；
      · 卡已登记、卡未绑定、实体未绑定别的池卡；
      · 重复绑定（同一对）→ 报错（重复绑定报错，**不幂等**）。
    写失败（磁盘）→ 抛出；卡侧回滚到绑定前，实体侧未写。
    """
    eid = _as_str(entity_id)
    cid = _as_str(card_id)
    if not eid:
        raise ValueError("entity_id 不能为空")
    if state.get_entity(eid) is None:
        raise ValueError(f"引用冲突：实体 '{eid}' 未注册")

    name = _entity_name(state, eid)
    if not name:
        raise ValueError(
            f"实体 '{eid}' 还没有名字：名字由 KP 给，程序不代写")

    if cid:
        card = get_card(state, cid)
        if card is None:
            raise ValueError(f"引用冲突：池里没有卡 '{cid}'")
    else:
        card = next_unused_card(state)
        if card is None:
            raise ValueError("池里没有 unused 的卡（绑定需要一张未用卡）")
        cid = _as_str(card.get("card_id"))

    bound_to = _as_str(card.get("bound_entity_id"))
    if _as_str(card.get("status")) == "bound" or bound_to:
        if bound_to == eid:
            raise ValueError(f"重复绑定：卡 '{cid}' 已经绑定实体 '{eid}'")
        raise ValueError(
            f"卡 '{cid}' 已绑定实体 '{bound_to or '(空)'}'，不能再绑 '{eid}'")

    other = find_bound_card(state, eid)
    if other is not None:
        raise ValueError(
            f"实体 '{eid}' 已绑定卡 '{_as_str(other.get('card_id'))}'，"
            f"不能再绑 '{cid}'")

    # 卡侧只动绑定两字段（其余字段原样写回，等价于一字不动）
    bound = _copy_card(card)
    bound["status"] = "bound"
    bound["bound_entity_id"] = eid

    def _apply(cards: dict) -> None:
        current = cards.get(cid)
        if not isinstance(current, dict) or not current:
            raise ValueError(f"引用冲突：池里没有卡 '{cid}'")
        if (_as_str(current.get("status")) == "bound"
                or _as_str(current.get("bound_entity_id"))):
            raise ValueError(f"卡 '{cid}' 已被绑定（同池并发写保护）")
        cards[cid] = _copy_card(bound)

    _store.transaction(state, _apply)

    # 会话侧只写 card_id；失败则把卡侧回滚，保持「两边要么都有、要么都没有」
    try:
        state.set_entity_field(eid, POOL_CARD_FIELD, cid, source=MODULE_NAME)
    except Exception:
        def _rollback(cards: dict) -> None:
            cards[cid] = _copy_card(card)
        try:
            _store.transaction(state, _rollback)
        except Exception:      # noqa: BLE001 - 回滚失败也不掩盖原始异常
            pass
        raise
    return {"card_id": cid, "entity_id": eid,
            "depth": _as_str(bound.get("depth")),
            "card": _copy_card(bound), "name": name}


def bind_next_unused(state, entity_id: str) -> dict | None:
    """接线用：实体还没有卡、池里还有 unused → 绑「下一张」；否则返回 None。

    返回 `bind_pool_card` 的结果（card_id / entity_id / depth / card / name）；
    下面三种情况是**正常关态，返回 None、不报错**（开关法：无池即无行为）：
      · 池里没有卡（生成器没开 / 生成失败 / 旧档无池 / 新会话未开池）；
      · 实体已经绑了卡（`pool_card_id` 快路径，旧档回退扫池）；
      · 池里没有 unused 的卡（发完了）。
    其余非法（实体未登记 / 无名等）照旧抛 ValueError——接线方（entity_scan）
    自己决定吞不吞，本函数不擅自吞错。
    """
    if not has_cards(state):
        return None
    # 一遍读池完成三件事：池空 / 实体已绑 / 取下一张 unused（避免多次整池拷贝）。
    eid = _as_str(entity_id)
    cards = list_cards(state)
    if not cards:
        return None
    for card in cards:
        if (_as_str(card.get("status")) == "bound"
                and _as_str(card.get("bound_entity_id")) == eid):
            return None
    card = next((c for c in cards if _as_str(c.get("status")) != "bound"), None)
    if card is None:
        return None
    return bind_pool_card(state, entity_id, _as_str(card.get("card_id")))


# ============================================================
# play_brief 渲染（纯函数；不读 state、不写 state、不生成内容）
# ============================================================
def background_text(inner: Any) -> str:
    """inner → 【底色】「怎么演」一句：过去 → 矛盾 → 最怕 → 平时，`；` 连接。

    · 只连**作者写好的**材料，程序只加四个结构前缀（过去不加前缀、矛盾不加
      前缀、「最怕」「平时」是结构胶），不新增、不推断、不补写；
    · 各段先压单行、去句末标点（避免「。；」），空段跳过；
    · fears / habits 各取前 MAX_INNER_ITEMS 条；整句截到 MAX_LINE_CHARS；
    · 无任何材料 → ""。
    """
    data = inner if isinstance(inner, dict) else {}
    parts: list[str] = []
    history = _strip_end(_one_line(data.get("history")))[:MAX_LINE_CHARS]
    if history:
        parts.append(history)
    contradiction = _strip_end(_one_line(data.get("contradiction")))[:MAX_LINE_CHARS]
    if contradiction:
        parts.append(contradiction)
    fears = [_strip_end(_one_line(item)) for item in
             _as_str_list(data.get("fears"))[:MAX_INNER_ITEMS]]
    fears = [item for item in fears if item]
    if fears:
        parts.append("最怕" + "、".join(fears))
    habits = [_strip_end(_one_line(item)) for item in
              _as_str_list(data.get("habits"))[:MAX_INNER_ITEMS]]
    habits = [item for item in habits if item]
    if habits:
        parts.append("平时" + "、".join(habits))
    return "；".join(parts)[:MAX_LINE_CHARS]


def speech_text(voice: Any,
                max_sentences: int = MAX_SPEECH_SENTENCES) -> str:
    """voice 截成前 1–2 句台词（纯结构截句，不改写、不补全）。

    按 ``。！？!?…`` 切句并保留句末标点；连续句末标点（「……」「！？」）算一个
    句末，句末后的收尾引号/括号归本句（避免把「“按规矩来。”」拆成两句）；句子
    不足 max_sentences 句就原样给（**不补**——补一句就得编内容）；voice 为空 →
    ""。
    """
    text = _one_line(voice)[:MAX_LINE_CHARS]
    if not text:
        return ""
    limit = max(1, int(max_sentences))
    out: list[str] = []
    buf = ""
    i = 0
    while i < len(text):
        ch = text[i]
        buf += ch
        i += 1
        if ch not in _SENTENCE_ENDS:
            continue
        # 连续句末标点（…… / ！？）算同一个句末
        while i < len(text) and text[i] in _SENTENCE_ENDS:
            buf += text[i]
            i += 1
        # 句末后的收尾引号/括号归本句
        while i < len(text) and text[i] in _SENTENCE_CLOSERS:
            buf += text[i]
            i += 1
        out.append(buf.strip())
        buf = ""
        if len(out) >= limit:
            return "".join(out)
    if buf.strip() and len(out) < limit:
        out.append(buf.strip())
    return "".join(out)


def boundary_text(secret: Any) -> str:
    """secret → 边界一句：visibility 渲染成白话 flag + 最多 MAX_HINTS 条 hints。

    · **不出现 secret.content**（只给 flag/hints）；不写「秘密/卡/
      池」这类系统词；
    · **secret 为 null → ""（整行省略）**：flat 卡常见，「无 secret
      不写边界」；
    · **secret 在但没有任何材料 → ""**：只有 visibility 一个默认值、content /
      hints / stages / reveal_state 全空时，说明作者压根没写这条底细，此时给
      一句「这事不会主动提」就是程序替作者编边界（分工原则）——宁可不渲染；
    · 坏档（非 dict）同样返回 ""（不编造）。
    """
    if not isinstance(secret, dict) or not secret:
        return ""
    hints = [_one_line(item) for item in
             _as_str_list(secret.get("hints"))[:MAX_HINTS]]
    hints = [item for item in hints if item]
    has_material = bool(_as_str(secret.get("content")) or hints
                        or _as_str_list(secret.get("stages"))
                        or _as_str(secret.get("reveal_state")))
    if not has_material:
        return ""
    visibility = _as_str(secret.get("visibility")) or "never"
    flag = VISIBILITY_LINES.get(visibility, VISIBILITY_LINES["never"])
    if not hints:
        return flag
    return flag + "看得出：" + "；".join(
        item[:MAX_LINE_CHARS] for item in hints) + "。"


def render_play_brief(card: Any, name: Any) -> str:
    """一张内层池卡 + KP 给的名字 → 给 KP 的四行短笺（纯函数）。

    形如::

        【NPC】陈婶
        【底色】夜里数铜板；嘴上说不在乎，手指一直绞着衣角；最怕独处
        【台词】话少，尾音拖得长。问到钱就绕开。
        【边界】只有被人挑明，才可能松一点口。看得出：袖口有洗不掉的药味。

    · 只出四类内容：KP 给的名字 / 内层综合 / 台词 / 边界（不写键名、权重、
      池、卡、秘密）；
    · 名字为空 / 无卡 → ""（不渲染，不编名字）；
    · 段为空就整行省略（不编造、不补字）；**secret 为 null → 不写边界**；
    · 任何一段都不含 secret.content。
    """
    if not isinstance(card, dict) or not card:
        return ""
    nm = _one_line(name)
    if not nm:
        return ""
    lines = [f"【NPC】{nm}"]
    background = background_text(card.get("inner"))
    if background:
        lines.append(f"【底色】{background}")
    speech = speech_text((card.get("inner") or {}).get("voice")
                         if isinstance(card.get("inner"), dict) else "")
    if speech:
        lines.append(f"【台词】{speech}")
    boundary = boundary_text(card.get("secret"))
    if boundary:
        lines.append(f"【边界】{boundary}")
    return "\n".join(lines)


def play_brief(state, entity_id: str) -> str:
    """按实体渲染 play_brief（绑定的池卡 + 实体 KP 给的名字 → 四行短笺）。

    没绑卡 / 实体不存在 / 实体无名 / 坏档 → ""（**无 card 不渲染**）。
    只读：不写状态、不注入上下文、不发 trace（不接 KP 提示）。
    """
    eid = _as_str(entity_id)
    if not eid:
        return ""
    card = find_bound_card(state, eid)
    if not card:
        return ""
    return render_play_brief(card, _entity_name(state, eid))


def brief_has_banned(text: str) -> list[str]:
    """审计辅助：返回 text 里出现的机制词（BRIEF_BANNED 命中项）；空列表 = 干净。

    只做**字面包含**核对（大小写不敏感），不判语义——供测试/后台核对
    「play_brief 不出现键名/权重/池/卡/秘密字样」。
    """
    low = str(text or "").lower()
    return [tok for tok in BRIEF_BANNED if tok.lower() in low]
