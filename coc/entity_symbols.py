# -*- coding: utf-8 -*-
"""实体符号表层。


职责（只读）
------------
把实体表里的**显示名**与内部占位符做双向映射：
  · 名字索引：``(kind, normalized name) -> [entity_id, ...]``；
  · 占位符：``NPC1 / ITEM2 / PLACE3``（全局序号，按 state.list_entities
    的登记序稳定分配；只覆盖 npc / item / place）；
  · ``translate_in``：文本里唯一命中的显示名 → 占位符；
  · ``resolve_ids``：文本里唯一命中的显示名 → 占位符 → 实体 ID（只读）；
  · ``translate_out``：占位符 → 显示名。

不猜
----
同名同类多实体只在索引里列候选，不选边；``translate_in`` 对任何不唯一
的显示名（同类重名或跨类重名）原样保留。程序只做「显示名 ↔ ID」的客观
字面映射，不判断语义、不调 LLM、不写 state。

单字名
------
单字显示名直接按字面命中（不依赖动作前缀/引号上下文）；按「长名优先」
做一次扫描，所以已登记的更长显示名不会被拆开——``林``(npc) 与
``树林``(place) 可共存。

宪法依据
--------
· 分工原则：程序把外部显示名与内部 ID 对齐，不承担「这句在说谁」的语义。
· AI 判断权保留：重名只给候选，不猜、不接管。
· 有序度：空输入/坏档/无实体 → 原样返回，不抛异常。
· 剃刀原理：只新增一个纯只读表层模块，不接调用方、不建缓存、不改提示词。
· 开关法：本模块不 import 任何调用方；不被调用即零影响。
"""
from __future__ import annotations

import re
import unicodedata

__all__ = [
    "KIND_PREFIX",
    "normalize_name",
    "build_table",
    "name_index",
    "translate_in",
    "resolve_ids",
    "translate_out",
]

# 可符号化的实体类别 → 占位符前缀（其他类型如 pc / unknown 不进表）。
KIND_PREFIX = {
    "npc": "NPC",
    "item": "ITEM",
    "place": "PLACE",
}

# 与 entity_context._normalize_mention 同口径的称呼两端修饰字符。
_TRIM_CHARS = ("「」『』“”\"'‘’《》〈〉()（）[]【】{}"
               ",，.。;；:：!！?？、…—-–")
_SPACE_RE = re.compile(r"\s+")

# 占位符 token：字母前缀 + 数字，带 ASCII 词边界，避免把 NPC1 吃进 NPC10。
_PLACEHOLDER_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]+\d+(?![A-Za-z0-9_])")

# resolve_ids 扫描用：已知符号前缀 + 任意数字（\d+ 贪婪取最长号），左侧不接
# ASCII 字母（避免 XNPC1 被误认）；不要求右侧非字母，因为连续实体名翻译后
# 会紧挨成 NPC1NPC2 这样的一串，必须能逐个切出。
_PLACEHOLDER_SCAN_RE = re.compile(
    r"(?<![A-Za-z])(?:"
    + "|".join(re.escape(p) for p in sorted(KIND_PREFIX.values(),
                                             key=len, reverse=True))
    + r")\d+")


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _core_of(ent) -> dict:
    data = ent.get("data") if isinstance(ent, dict) else None
    data = data if isinstance(data, dict) else {}
    core = data.get("core")
    return core if isinstance(core, dict) else {}


def normalize_name(value) -> str:
    """称呼归一：NFKC + 去全部空白 + 剥两端引号/括号/句读（不做近义归并）。"""
    raw = _text(value)
    if not raw:
        return ""
    s = unicodedata.normalize("NFKC", raw).strip()
    if not s:
        return ""
    s = _SPACE_RE.sub("", s)
    return s.strip(_TRIM_CHARS).strip()


def _iter_entities(state) -> list:
    """只读拉取实体列表；坏档/缺接口 → 空表（不写 state、不抛异常）。"""
    if state is None:
        return []
    lister = getattr(state, "list_entities", None)
    if not callable(lister):
        return []
    try:
        rows = lister(only_world=False)
    except TypeError:
        try:
            rows = lister()
        except Exception:      # noqa: BLE001 - 只读防呆
            return []
    except Exception:          # noqa: BLE001 - 只读防呆
        return []
    return rows if isinstance(rows, (list, tuple)) else []


def build_table(state) -> dict:
    """构建符号表（只读）。

    返回 dict：
      · entries：``{entity_id: {id, kind, name, normalized, placeholder}}``
      · name_index：``{(kind, normalized name): [entity_id, ...]}``
      · id_to_placeholder：``{entity_id: "NPC1"}``
      · placeholder_to_id：``{"NPC1": entity_id}``
      · candidates / ambiguous：同名同类候选（仅 len(ids) > 1 的键）
    """
    entries: dict = {}
    index: dict = {}
    id_to_placeholder: dict = {}
    placeholder_to_id: dict = {}
    seen_ids: set = set()
    ordinal = 0

    for ent in _iter_entities(state):
        if not isinstance(ent, dict):
            continue
        eid = _text(ent.get("id"))
        if not eid or eid in seen_ids:
            continue
        kind = _text(ent.get("type")).lower()
        prefix = KIND_PREFIX.get(kind)
        if prefix is None:
            continue
        name = _text(_core_of(ent).get("name"))
        normalized = normalize_name(name)
        if not name or not normalized:
            continue
        seen_ids.add(eid)
        ordinal += 1
        placeholder = f"{prefix}{ordinal}"
        entries[eid] = {
            "id": eid,
            "kind": kind,
            "name": name,
            "normalized": normalized,
            "placeholder": placeholder,
        }
        index.setdefault((kind, normalized), []).append(eid)
        id_to_placeholder[eid] = placeholder
        placeholder_to_id[placeholder] = eid

    candidates = {key: list(ids) for key, ids in index.items() if len(ids) > 1}
    return {
        "entries": entries,
        "name_index": index,
        "id_to_placeholder": id_to_placeholder,
        "placeholder_to_id": placeholder_to_id,
        "candidates": candidates,
        "ambiguous": candidates,
    }


def name_index(state) -> dict:
    """``(kind, normalized name) -> [ids]``（只读；同名同类多实体列全部候选）。"""
    return build_table(state)["name_index"]


def _display_forms(table: dict) -> dict:
    """可供 translate_in 匹配的文本 → 占位符（不唯一/重名的值为 None=保留原文）。"""
    entries = table.get("entries") if isinstance(table, dict) else None
    entries = entries if isinstance(entries, dict) else {}

    # 规范化名全局计数：跨类同名同样视为不唯一，不猜。
    norm_counts: dict = {}
    for row in entries.values():
        if isinstance(row, dict) and row.get("normalized"):
            norm = row["normalized"]
            norm_counts[norm] = norm_counts.get(norm, 0) + 1

    owners: dict = {}
    for eid, row in entries.items():
        if not isinstance(row, dict):
            continue
        for key in (row.get("name"), row.get("normalized")):
            if key:
                owners.setdefault(key, set()).add(eid)

    forms: dict = {}
    for key, ids in owners.items():
        target = None
        if len(ids) == 1:
            eid = next(iter(ids))
            row = entries.get(eid)
            if (isinstance(row, dict)
                    and norm_counts.get(row.get("normalized"), 0) == 1):
                target = row.get("placeholder")
        forms[key] = target
    return forms


def translate_in(text, state, table=None):
    """文本里的唯一命中显示名 → 占位符（只读）。

    · 只翻译唯一命中（同类/跨类重名都保留原文）；
    · 长名优先：已登记的更长显示名不会被单字名拆开；
    · 空/坏输入原样返回，不抛异常。
    """
    if not isinstance(text, str) or not text:
        return text
    if not isinstance(table, dict):
        table = build_table(state)
    forms = _display_forms(table)
    if not forms:
        return text
    names = sorted(forms, key=lambda s: (-len(s), s))
    pattern = re.compile("|".join(re.escape(n) for n in names))

    def _repl(match):
        placeholder = forms.get(match.group(0))
        return placeholder if placeholder is not None else match.group(0)

    return pattern.sub(_repl, text)


def resolve_ids(text, state, table=None) -> list:
    """文本里的唯一命中显示名 → 实体 ID 列表（只读；按出现位置、去重）。

    ``translate_in`` → 占位符 → ``placeholder_to_id``；只有被唯一翻译出来的
    占位符才换成 ID。同名（同类/跨类）、未知、坏档一律返回 []，不猜、不写
    state、不抛异常。
    """
    if not isinstance(text, str) or not text:
        return []
    try:
        if not isinstance(table, dict):
            table = build_table(state)
        placeholder_to_id = table.get("placeholder_to_id")
        if not isinstance(placeholder_to_id, dict) or not placeholder_to_id:
            return []
        translated = translate_in(text, state, table=table)
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    if not isinstance(translated, str) or not translated:
        return []
    out: list = []
    for match in _PLACEHOLDER_SCAN_RE.finditer(translated):
        eid = placeholder_to_id.get(match.group(0))
        eid = _text(eid)
        if eid and eid not in out:
            out.append(eid)
    return out


def translate_out(text, state, table=None):
    """占位符 → 显示名（只读；未知占位符/子串保护原样保留）。"""
    if not isinstance(text, str) or not text:
        return text
    if not isinstance(table, dict):
        table = build_table(state)
    entries = table.get("entries") if isinstance(table, dict) else None
    entries = entries if isinstance(entries, dict) else {}
    placeholder_to_name: dict = {}
    for row in entries.values():
        if not isinstance(row, dict):
            continue
        placeholder = row.get("placeholder")
        name = row.get("name")
        if placeholder and name:
            placeholder_to_name[placeholder] = name
    if not placeholder_to_name:
        return text

    def _repl(match):
        token = match.group(0)
        return placeholder_to_name.get(token, token)

    return _PLACEHOLDER_TOKEN_RE.sub(_repl, text)
