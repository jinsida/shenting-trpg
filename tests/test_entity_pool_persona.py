# -*- coding: utf-8 -*-
"""路径1 池卡人设测试。


覆盖
----
1. 有卡：``npc_pool.play_brief`` 内核（NPC/底色/台词/边界）+ KP 外壳
   （实体 name/role/appearance）+ 当前 1 跳条目/位置；
2. 无卡：不生成人设、不注入（路径2无卡条目聚合已删除）；
3. secret.content 不进人设（hints/边界可入）；
4. 只目标实体：其他 NPC 的卡内核/外壳/条目/位置不混入；
5. 不写状态：装配与注入 helper 前后 state 快照、池卡内容一致。

运行：``python -X utf8 -B tests/test_entity_pool_persona.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只做「有卡取 play_brief + 已登记外壳/条目」的客观装配；
· AI 判断权保留：只摆出记录与短笺，不判断相关性、不写剧情；
· 盲 AI 原则：KP 只看到世界内描述；secret.content 不进人设；
· 有序度：无卡/坏档返回空；条目/内容/旧话上限保留；
· 完成 = 物理闭环：以注入层文本、state 快照与池卡快照证伪。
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
from coc import npc_pool  # noqa: E402
from engine.context_assembler import ContextAssembler  # noqa: E402
from engine.state_store import StateStore  # noqa: E402
import engine.game_loop as game_loop  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
ENV = game_loop.ENTITY_CONTEXT_ENV

SECRET_ZHOU = "保险柜密码是三七二十一（秘密正文，不得进人设）"
SECRET_CHEN = "陈氏旧账的钥匙藏在灶台底下（秘密正文，不得进人设）"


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
    "话少，尾音拖得长。问到钱就绕开。",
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
    """老周（有卡）/ 老陈（有卡）/ 钱五（无卡）；各带条目/位置/内容。"""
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
        "npc", {"core": {"name": "钱五", "role": "船工",
                         "appearance": "肩头搭着粗布巾"}}, source="test")

    state.set_data("entity_entry", zhou, {"entries": [
        _entry(zhou, 1, "identity", "老周在码头转悠", rnd=2),
        _entry(zhou, 2, "possession", "老周提着一盏马灯", rnd=3),
    ]}, source="test")
    state.set_data("entity_entry", chen, {"entries": [
        _entry(chen, 1, "identity", "老陈在账房管账", rnd=1),
    ]}, source="test")
    state.set_data("entity_entry", wu, {"entries": [
        _entry(wu, 1, "identity", "钱五在渡口撑船", rnd=1),
    ]}, source="test")

    state.set_data("npc_location", "locations", {
        zhou: {"npc_id": zhou, "status": "nearby",
               "last_known_place": "码头", "last_updated_round": 3},
        chen: {"npc_id": chen, "status": "unknown",
               "last_known_place": "后院", "last_updated_round": 2},
        wu: {"npc_id": wu, "status": "nearby",
             "last_known_place": "渡口", "last_updated_round": 1},
    }, source="test")

    state.set_data("extraction", "contents", {
        "c1": {"content_id": "c1", "entity_id": zhou, "entity_name": "老周",
               "content_type": "clue", "content_data": "密码是灯塔",
               "discovered_round": 2},
    }, source="test")

    npc_pool.save_card(state, CARD_ZHOU)
    npc_pool.save_card(state, CARD_CHEN)
    npc_pool.bind_pool_card(state, zhou, "inner_01")
    npc_pool.bind_pool_card(state, chen, "inner_02")
    return state, {"zhou": zhou, "chen": chen, "wu": wu}


def _layer_text(assembler, layer: str) -> str:
    return "\n".join(e.get("content", "") for e in assembler._layers[layer])


# ============================================================
# 1. 有卡：内核 + 外壳 + 条目/位置
# ============================================================
def test_card_kernel_and_shell() -> None:
    print("-- 有卡：内核 + 外壳 + 条目/位置 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    text = ec.assemble_entity_context(state, [zhou])
    pb = npc_pool.play_brief(state, zhou)

    check("有卡：人设非空且以 KP 外壳开头",
          text.startswith("老周，码头看守，穿着旧围裙，手里常提马灯，也叫周师傅。"),
          repr(text[:80]))
    check("外壳 name/role/appearance 均在",
          all(x in text for x in ("老周", "码头看守",
                                  "穿着旧围裙，手里常提马灯")), text[:160])
    check("内核 play_brief 原样进入人设",
          pb != "" and pb in text, pb)
    check("内核含四段（NPC/底色/台词/边界）",
          all(x in text for x in ("【NPC】老周", "【底色】", "【台词】",
                                  "【边界】")), text[:300])
    check("底色来自卡内层（history/fears/habits/contradiction）",
          all(x in text for x in ("年轻时在码头扛过包", "半夜的敲门声",
                                  "数铜板", "嘴上说不在乎")), text)
    check("台词来自卡内层 voice",
          "话少，尾音拖得长。问到钱就绕开。" in text, text)
    check("1 跳条目仍作为外壳事实",
          all(x in text for x in ("老周在码头转悠", "老周提着一盏马灯")),
          text)
    check("当前位置自然语言进入（nearby → 就在附近 + 码头）",
          "老周现在就在附近" in text and "码头" in text
          and "nearby" not in text, text)
    check("直接关联内容保留（密码是灯塔）", "密码是灯塔" in text, text)


# ============================================================
# 2. 无卡：不生成 / 不注入
# ============================================================
def test_no_card_not_generated_or_injected() -> None:
    print("-- 无卡：不生成 / 不注入 --")
    state, ids = _fixture()
    wu = ids["wu"]
    text = ec.assemble_entity_context(state, [wu])
    check("无卡目标（有钱五条目/位置）→ 空文本",
          text == "", repr(text))

    mixed = ec.assemble_entity_context(state, [ids["zhou"], wu])
    check("同批目标：无卡者被跳过，只含有卡目标",
          mixed != "" and "老周" in mixed
          and all(x not in mixed for x in ("钱五", "船工", "渡口",
                                           "钱五在渡口撑船")),
          mixed[:200])

    assembler = ContextAssembler()
    trace = Trace()
    with Switch(None):
        out = game_loop._maybe_inject_entity_context(
            state, "钱五在哪", 4, assembler=assembler, trace=trace)
    # 但状态块（位置账本）照常注入；旧断言「返回空、零 trace」已过时。
    layer = _layer_text(assembler, "state")
    check("无卡命中：不生成人设（persona 空），状态块照常注入",
          out != "" and "钱五现在就在附近" in out
          and "【NPC】" not in layer
          and any(c[1] == "entity_context" and "persona_chars=0" in c[2]
                  for c in trace.calls),
          f"out={out!r} trace={trace.calls}")


# ============================================================
# 3. secret.content 不泄漏
# ============================================================
def test_secret_content_not_leaked() -> None:
    print("-- secret.content 不泄漏 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    text = ec.assemble_entity_context(state, [zhou])
    check("目标卡 secret.content 不进人设",
          SECRET_ZHOU not in text, "")
    check("目标卡边界 flag + hints 仍可入",
          "只有被人挑明" in text and "袖口有洗不掉的药味" in text, text)
    check("他人卡 secret.content 也不进（未选中）",
          SECRET_CHEN not in text, "")
    check("play_brief 机制词核对口仍干净",
          npc_pool.brief_has_banned(npc_pool.play_brief(state, zhou)) == [],
          str(npc_pool.brief_has_banned(
              npc_pool.play_brief(state, zhou))))

    assembler = ContextAssembler()
    trace = Trace()
    with Switch(None):
        _ = game_loop._maybe_inject_entity_context(
            state, "老周在哪", 5, assembler=assembler, trace=trace)
    layer = _layer_text(assembler, "state")
    check("注入层也不含 secret.content",
          layer != "" and SECRET_ZHOU not in layer
          and SECRET_CHEN not in layer, layer[:200])


# ============================================================
# 4. 只目标实体
# ============================================================
def test_only_target() -> None:
    print("-- 只目标实体 --")
    state, ids = _fixture()
    text = ec.assemble_entity_context(state, [ids["zhou"]])
    check("只含老周：老陈的卡内核/外壳/条目/位置不混入",
          all(x not in text for x in (
              "老陈", "账房先生", "戴着圆眼镜",
              "陈氏账房的旧账本一直锁在柜里", "说话轻，爱先笑一声。",
              "老陈在账房管账", "后院", "指甲缝里有墨")),
          text)
    text_chen = ec.assemble_entity_context(state, [ids["chen"]])
    check("选老陈时只含老陈、不含老周",
          "老陈" in text_chen and "老周" not in text_chen
          and "老陈在账房管账" in text_chen
          and "老周提着一盏马灯" not in text_chen,
          text_chen[:200])


# ============================================================
# 5. 不写状态 / 不写池
# ============================================================
def test_no_write() -> None:
    print("-- 不写状态 / 不写池 --")
    state, ids = _fixture()
    zhou = ids["zhou"]
    before_state = _snapshot(state)
    before_cards = json.dumps(npc_pool.list_cards(state),
                              ensure_ascii=False, sort_keys=True, default=str)

    text = ec.assemble_entity_context(state, [zhou, ids["chen"]])
    check("装配返回非空", text != "", "")
    check("装配前后 state 快照一致", _snapshot(state) == before_state,
          "state mutated")

    assembler = ContextAssembler()
    trace = Trace()
    with Switch(None):
        out = game_loop._maybe_inject_entity_context(
            state, "老周在哪", 6, assembler=assembler, trace=trace)
    check("注入 helper 生效（state 层含池卡内核）",
          out != "" and "【NPC】老周" in _layer_text(assembler, "state"),
          _layer_text(assembler, "state")[:120])
    check("注入 helper 前后 state 快照一致",
          _snapshot(state) == before_state, "state mutated")
    after_cards = json.dumps(npc_pool.list_cards(state),
                             ensure_ascii=False, sort_keys=True, default=str)
    check("装配/注入前后池卡内容一致", after_cards == before_cards,
          "pool mutated")
    check("无目标 id → 空文本", ec.assemble_entity_context(state, []) == "")


def main() -> int:
    print("路径1 池卡人设：")
    test_card_kernel_and_shell()
    test_no_card_not_generated_or_injected()
    test_secret_content_not_leaked()
    test_only_target()
    test_no_write()

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
