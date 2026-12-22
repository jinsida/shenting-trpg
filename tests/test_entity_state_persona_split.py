# -*- coding: utf-8 -*-
"""状态/人设分层测试。


覆盖
----
1. 状态块：``assemble_entity_state`` 只输出当前硬状态（name/位置/status/
   最后已知），含老周 unknown/去向不明（自然语言，不含 unknown）；
2. 人设块：``assemble_entity_persona`` 含池卡内核（play_brief）+ KP 外壳 +
   1 跳旧事/旧话；不含位置句；不含数据标签；
3. 无卡：人设不生成；状态仍输出（硬事实保留）；
4. 优先级：game_loop 注入 state 层状态块 priority=1、人设块 priority=6；
   trace 留痕；开关 0 零注入/零 trace；
5. secret.content 不进状态/人设/注入层；
6. 只目标实体：其他 NPC 的核心/条目/位置/内容/旧话/卡内核不混入；
7. 兼容：``assemble_entity_context`` 旧调用仍返回组合文本（仅绑定池卡目标；
   无卡 → ""）；
8. 不写状态：装配与注入 helper 前后 state 快照一致。

运行：``python -X utf8 -B tests/test_entity_state_persona_split.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做「硬状态字段 / 有卡取 play_brief + 已登记外壳」的客观装配；
· AI 判断权保留：只摆出已登记记录与短笺，不判断相关性、不写剧情；
· 盲 AI 原则：KP 只看到世界内描述；secret.content 不进任一块；
· 有序度：无卡/坏档返回空；优先级让硬状态在预算裁剪下保留；
· 开关法：ENTITY_CONTEXT 缺省 1，显式 0 关态零 import/零注入/零 trace；
· 完成 = 物理闭环：以注入层 priority 元数据、文本与 state 快照证伪。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from coc import entity_context as ec  # noqa: E402
from coc import narrative_log  # noqa: E402
from coc import npc_pool  # noqa: E402
from engine.context_assembler import ContextAssembler  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
import engine.game_loop as game_loop  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.ENTITY_CONTEXT_ENV
SECRET_ZHOU = "保险柜密码是三七二十一（秘密正文，不得进状态或人设）"
SECRET_CHEN = "陈氏旧账的钥匙藏在灶台底下（秘密正文，不得进状态或人设）"
OLD_QUOTE = "老周说：谁家的屋子，进出都是债。"
DATA_TAGS = (
    "[event]", "[identity]", "[location]", "[possession]", "[relation]",
    "[alias]", "■", "条目：", "位置：", "内容：", "概要：", "【实体上下文】",
    "【直接提及的旧话】", "（第", "unknown", "nearby", "npc",
)


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}"
          + (f" | {detail}" if detail else ""))


class Switch:
    def __init__(self, value: str | None, env: str = ENV) -> None:
        self.value = value
        self.env = env

    def __enter__(self):
        self.old = os.environ.get(self.env)
        if self.value is None:
            os.environ.pop(self.env, None)
        else:
            os.environ[self.env] = self.value
        return self

    def __exit__(self, *_exc):
        if self.old is None:
            os.environ.pop(self.env, None)
        else:
            os.environ[self.env] = self.old
        return False


class Trace:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, source: str, kind: str, content: str) -> None:
        self.calls.append((str(source), str(kind), str(content)))


def _snapshot(state) -> str:
    return json.dumps(state.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def _register_types(state) -> None:
    for name in ("entity_entry", "npc_location", "extraction", "narrative_log"):
        state.register_type(name, version=1, description=name)


def _entry(eid: str, n: int, kind: str, content: str, rnd: int = 1) -> dict:
    return {"entry_id": f"{eid}_e{n}", "kind": kind, "content": content,
            "quote": "", "source": "test", "round": rnd,
            "valid_from": rnd, "valid_to": 0, "superseded_by": "",
            "story_time": {}, "source_type": ""}


def _card(card_id: str, history: str, voice: str, secret: dict | None) -> dict:
    return {
        "card_id": card_id,
        "depth": "ordinary",
        "inner": {
            "history": history,
            "fears": ["半夜的敲门声"],
            "habits": ["数铜板"],
            "voice": voice,
            "contradiction": "嘴上说不在乎，手指一直绞着衣角",
        },
        "secret": secret,
    }


CARD_ZHOU = _card(
    "inner_01",
    "年轻时在码头扛过包",
    "话少，尾音拖得长。",
    {"content": SECRET_ZHOU, "visibility": "hook",
     "hints": ["袖口有洗不掉的药味"], "stages": [], "reveal_state": ""},
)
CARD_CHEN = _card(
    "inner_02",
    "陈氏账房的旧账本一直锁在柜里",
    "说话轻，爱先笑一声。",
    {"content": SECRET_CHEN, "visibility": "never",
     "hints": ["指甲缝里有墨"], "stages": [], "reveal_state": ""},
)


def _fixture():
    """老周（有卡/unknown/去向不明） + 老陈（有卡） + 钱五（无卡）。"""
    state = StateStore()
    _register_types(state)
    zhou = state.create_entity(
        "npc", {"core": {"name": "老周", "role": "码头看守",
                         "appearance": "穿着旧围裙，手里常提马灯",
                         "aliases": ["周师傅"]}}, source="test")
    chen = state.create_entity(
        "npc", {"core": {"name": "老陈", "role": "账房先生",
                         "appearance": "戴着圆眼镜"}}, source="test")
    wu = state.create_entity(
        "npc", {"core": {"name": "钱五", "role": "船工"}}, source="test")

    state.set_data("entity_entry", zhou, {"entries": [
        _entry(zhou, 1, "possession", "老周提着一盏马灯", rnd=2),
        _entry(zhou, 2, "event", "老周走出院门", rnd=3),
    ]}, source="test")
    state.set_data("entity_entry", chen, {"entries": [
        _entry(chen, 1, "identity", "老陈在账房管账", rnd=1),
    ]}, source="test")
    state.set_data("entity_entry", wu, {"entries": [
        _entry(wu, 1, "identity", "钱五在渡口撑船", rnd=1),
    ]}, source="test")

    state.set_data("npc_location", "locations", {
        zhou: {"npc_id": zhou, "status": "unknown",
               "last_known_place": "去向不明", "last_updated_round": 2},
        chen: {"npc_id": chen, "status": "nearby",
               "last_known_place": "后院", "last_updated_round": 2},
        wu: {"npc_id": wu, "status": "nearby",
             "last_known_place": "渡口", "last_updated_round": 1},
    }, source="test")

    state.set_data("extraction", "contents", {
        "c1": {"content_id": "c1", "entity_id": zhou, "entity_name": "老周",
               "content_type": "clue", "content_data": "密码是灯塔",
               "discovered_round": 2},
        "c2": {"content_id": "c2", "entity_id": chen, "entity_name": "老陈",
               "content_type": "clue", "content_data": "账本藏在阁楼",
               "discovered_round": 3},
    }, source="test")

    narrative_log.append_round(state, 1, OLD_QUOTE, entity_names=["老周"])
    narrative_log.append_round(state, 2, "老陈独自离开", entity_names=["老陈"])

    npc_pool.save_card(state, CARD_ZHOU)
    npc_pool.save_card(state, CARD_CHEN)
    npc_pool.bind_pool_card(state, zhou, "inner_01")
    npc_pool.bind_pool_card(state, chen, "inner_02")
    return state, {"zhou": zhou, "chen": chen, "wu": wu}


def _layer_entries(assembler, layer: str) -> list[dict]:
    return list(assembler._layers[layer])


# ============================================================
# 1. 状态块
# ============================================================
def test_state_block() -> None:
    print("-- 状态块 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    state_text = ec.assemble_entity_state(state, [zhou])
    check("状态块含 name + unknown → 下落不明 + 最后已知去向不明",
          "老周" in state_text and "下落不明" in state_text
          and "去向不明" in state_text and "unknown" not in state_text,
          state_text)
    check("状态块不含人设/池卡内核/条目/内容/旧话",
          all(x not in state_text for x in (
              "码头看守", "【NPC】", "【底色】", "【台词】",
              "老周提着一盏马灯", "老周走出院门", "密码是灯塔",
              OLD_QUOTE, "年轻时在码头扛过包")),
          state_text)
    check("状态块无数据标签/字段名",
          [t for t in DATA_TAGS if t in state_text] == [], state_text)
    check("状态块 secret.content 不泄漏",
          SECRET_ZHOU not in state_text and SECRET_CHEN not in state_text,
          "")
    check("状态块只目标：老陈/钱五状态不混入",
          "老陈" not in state_text and "钱五" not in state_text
          and "后院" not in state_text, state_text)

    state_text_chen = ec.assemble_entity_state(state, [ids["chen"]])
    check("选老陈时只含老陈状态（就在附近 + 后院）",
          "老陈" in state_text_chen and "就在附近" in state_text_chen
          and "后院" in state_text_chen and "老周" not in state_text_chen,
          state_text_chen)

    # 无卡：状态仍输出
    wu_state = ec.assemble_entity_state(state, [ids["wu"]])
    check("无卡目标：状态仍输出（钱五/就在附近/渡口）",
          "钱五" in wu_state and "就在附近" in wu_state
          and "渡口" in wu_state, wu_state)

    # 无目标 / 坏 id
    check("无目标/坏 id → 空状态",
          ec.assemble_entity_state(state, []) == ""
          and ec.assemble_entity_state(state, ["npc_999"]) == "", "")


# ============================================================
# 2. 人设块
# ============================================================
def test_persona_block() -> None:
    print("-- 人设块 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    persona = ec.assemble_entity_persona(state, [zhou])
    pb = npc_pool.play_brief(state, zhou)
    check("人设以 KP 外壳开头（name/role/appearance/alias）",
          persona.startswith("老周，码头看守，穿着旧围裙，手里常提马灯，也叫周师傅。"),
          persona[:80])
    check("人设含池卡内核 play_brief 原样",
          pb != "" and pb in persona, pb[:80])
    check("内核四段（NPC/底色/台词/边界）",
          all(x in persona for x in ("【NPC】老周", "【底色】", "【台词】",
                                     "【边界】")), persona[:200])
    check("人设含 1 跳旧事/旧话（条目/内容/旧话）",
          all(x in persona for x in ("老周提着一盏马灯", "老周走出院门",
                                     "密码是灯塔", OLD_QUOTE)), persona)
    check("人设不含当前位置句（位置归状态块）",
          "下落不明" not in persona and "去向不明" not in persona
          and "最后已知地点" not in persona, persona)
    check("人设无数据标签/字段名",
          [t for t in DATA_TAGS if t in persona] == [], persona[:120])
    check("人设 secret.content 不泄漏（目标卡 + 他人卡）",
          SECRET_ZHOU not in persona and SECRET_CHEN not in persona, "")
    check("人设只目标：老陈卡内核/外壳/条目/位置/内容/旧话不混入",
          all(x not in persona for x in (
              "老陈", "账房先生", "戴着圆眼镜",
              "陈氏账房的旧账本一直锁在柜里", "说话轻，爱先笑一声。",
              "老陈在账房管账", "后院", "账本藏在阁楼",
              "老陈独自离开", "指甲缝里有墨")), persona)

    # 无卡：人设不生成
    check("无卡目标：assemble_entity_persona 返回空",
          ec.assemble_entity_persona(state, [ids["wu"]]) == "", "")
    mixed = ec.assemble_entity_persona(state, [zhou, ids["wu"]])
    check("同批目标：无卡者不生成人设，只含有卡目标",
          mixed != "" and "老周" in mixed and "钱五" not in mixed, mixed[:120])

    check("无目标/坏 id → 空人设",
          ec.assemble_entity_persona(state, []) == ""
          and ec.assemble_entity_persona(state, ["npc_999"]) == "", "")

    # 兼容函数
    compat = ec.assemble_entity_context(state, [zhou])
    check("兼容 assemble_entity_context：含人设 + 状态",
          "【NPC】老周" in compat and "下落不明" in compat
          and "去向不明" in compat, compat[:100])
    check("兼容 assemble_entity_context：无卡 → 空（旧语义）",
          ec.assemble_entity_context(state, [ids["wu"]]) == "", "")


# ============================================================
# 3. 注入优先级 / trace / 开关 / 无卡状态仍注
# ============================================================
def test_priority_and_injection() -> None:
    print("-- 优先级 / trace / 开关 / 无卡 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    before = _snapshot(state)
    state_text = ec.assemble_entity_state(state, [zhou])
    persona = ec.assemble_entity_persona(state, [zhou])

    assembler = ContextAssembler()
    trace = Trace()
    with Switch(None):
        out = game_loop._maybe_inject_entity_context(
            state, "老周现在在哪？", 3, assembler=assembler, trace=trace)
    entries = _layer_entries(assembler, "state")
    state_entries = [e for e in entries if e.get("content") == state_text.strip()]
    persona_entries = [e for e in entries if e.get("content") == persona.strip()]
    check("状态块注入 state 层 priority=1, source=trunk",
          len(state_entries) == 1
          and state_entries[0].get("priority") == 1
          and state_entries[0].get("source") == "trunk",
          str([e for e in entries if e.get("content") in
               (state_text.strip(), persona.strip())]))
    check("人设块注入 state 层 priority=6, source=trunk",
          len(persona_entries) == 1
          and persona_entries[0].get("priority") == 6
          and persona_entries[0].get("source") == "trunk",
          str([e for e in entries if e.get("content") == persona.strip()]))
    check("helper 返回文本 = 状态块 + 人设块",
          state_text.strip() in out and persona.strip() in out,
          out[:120])
    check("trace 一行 entity_context（含轮次/实体/块字数）",
          len(trace.calls) == 1 and trace.calls[0][0] == "engine"
          and trace.calls[0][1] == "entity_context"
          and "round=3" in trace.calls[0][2] and zhou in trace.calls[0][2]
          and "state_chars=" in trace.calls[0][2]
          and "persona_chars=" in trace.calls[0][2], str(trace.calls))
    check("注入层不含 secret.content",
          all(SECRET_ZHOU not in (e.get("content") or "")
              and SECRET_CHEN not in (e.get("content") or "")
              for e in entries), "")
    check("不写状态：装配+注入前后 state 快照一致",
          _snapshot(state) == before, "state mutated")

    # 无卡：人设不注；状态仍注（priority=1）
    assembler2 = ContextAssembler()
    trace2 = Trace()
    wu_state = ec.assemble_entity_state(state, [ids["wu"]])
    with Switch(None):
        out2 = game_loop._maybe_inject_entity_context(
            state, "钱五在哪？", 4, assembler=assembler2, trace=trace2)
    entries2 = _layer_entries(assembler2, "state")
    check("无卡命中：人设不注入（无人设/无卡内核）",
          all("【NPC】" not in (e.get("content") or "")
              and "钱五，船工" not in (e.get("content") or "")
              for e in entries2), str(entries2))
    check("无卡命中：状态仍注入 priority=1（钱五/就在附近/渡口）",
          wu_state.strip() in out2
          and len(entries2) == 1
          and entries2[0].get("content") == wu_state.strip()
          and entries2[0].get("priority") == 1,
          str([(e.get("content"), e.get("priority")) for e in entries2]))
    check("无卡命中：trace 记录 state_chars/persona_chars=0",
          len(trace2.calls) == 1 and trace2.calls[0][1] == "entity_context"
          and "persona_chars=0" in trace2.calls[0][2], str(trace2.calls))

    # 开关 0：零注入、零 trace
    assembler3 = ContextAssembler()
    trace3 = Trace()
    with Switch("0"):
        out3 = game_loop._maybe_inject_entity_context(
            state, "老周在哪？", 5, assembler=assembler3, trace=trace3)
    check("开关 0：返回空、不注入、零 trace",
          out3 == "" and _layer_entries(assembler3, "state") == []
          and trace3.calls == [], f"out={out3!r} trace={trace3.calls}")

    # 无实体：零注入、零 trace
    assembler4 = ContextAssembler()
    trace4 = Trace()
    with Switch(None):
        out4 = game_loop._maybe_inject_entity_context(
            state, "四处看看", 6, assembler=assembler4, trace=trace4)
    check("无实体命中：返回空、不注入、零 trace",
          out4 == "" and _layer_entries(assembler4, "state") == []
          and trace4.calls == [], f"out={out4!r} trace={trace4.calls}")


# ============================================================
# 4. 源码接线检查（不改提示词 / 开关不变）
# ============================================================
def test_wiring_source() -> None:
    print("-- 源码接线 --")
    src = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    ec_src = (ROOT / "coc" / "entity_context.py").read_text(encoding="utf-8")
    check("game_loop 注入状态块 priority=1",
          'assembler.inject("state", state_text, priority=1' in src, "")
    check("game_loop 注入人设块 priority=6（保留旧断言字面）",
          'assembler.inject("state", text, priority=6, source="trunk")' in src,
          "")
    check("game_loop helper 调用新分块函数（state/persona）",
          "assemble_entity_state(state, ids)" in src
          and "assemble_entity_persona(state, ids)" in src, "")
    check("开关不变：ENTITY_CONTEXT 缺省 1 / 只认 1",
          'os.environ.get(ENTITY_CONTEXT_ENV, "1")' in src
          and "def entity_context_enabled()" in src, "")
    check("entity_context 定义状态/人设/兼容三函数",
          all(f"def {name}(" in ec_src for name in (
              "assemble_entity_state", "assemble_entity_persona",
              "assemble_entity_context")), "")


def main() -> int:
    print("状态/人设分层：")
    test_state_block()
    test_persona_block()
    test_priority_and_injection()
    test_wiring_source()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
