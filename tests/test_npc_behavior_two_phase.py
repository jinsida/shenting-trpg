# -*- coding: utf-8 -*-
"""第一面墙两阶段迁移：gen__update_npc_state（npc_behavior）验收
================================================================================

设计：``docs/TOOL-TWO-PHASE.md``（P1 / P1.5 / system_record / foundation 能力）

覆盖
----
N01 开关 0 / 无 builder：旧直接路径逐字兼容（直接落 npc_bg + foundation +
    event、未登记 NPC 拒绝原文不变、schema 不扩充）；开关 1 无作用域仍走旧路径；
N02 开关 1：提案期不落盘（StateStore 快照不变），ops 只进作用域账本；
N03 开关 1：S6 提交落 npc_bg store + world_foundation + event（公开写口、回执）；
N04 开关 1：回滚不落盘（生成期回滚 / 提交后 restore 回滚，foundation 同步回退）；
N05 开关 1：读己写（npc_bg store 读回前序提案；阈值 3 由读己写累加触发）
    + get_tags 关键人物/线索 → 高粒度；
N06 开关 1：system_record 证据（草稿为空仍可提交，不 evidence_missing）；
N07 开关 1：owner 审计（提交写入记在 npc_behavior 名下）；
N08 静态断言：只迁移该工具；on_player_input 不改；schema 不扩充；无私有写口。

运行：``python -X utf8 -B tests/test_npc_behavior_two_phase.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 开关法：TOOL_TWO_PHASE_ENABLED 缺省 0，关态逐字旧路径；
· 分工原则 / AI 判断权保留：程序只做客观读取与原子提交，不判叙事、不改正文；
· 剃刀 / 唯一写口：复用 StateStore 公开写口与 snapshot/restore，不新增写口/通用层；
· 盲 AI：工具名/参数 schema/结果形状不变，不引入提案/回执等内部词。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True
os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
config.TUNABLE.setdefault("observability", {})["enabled"] = False

from engine.state_store import StateStore  # noqa: E402
from engine.tool_gateway import ToolGateway  # noqa: E402
from engine import tool_proposal  # noqa: E402
from engine import round_scope  # noqa: E402
from engine import state_access  # noqa: E402
from modules.base_module import AIPrimitives, ModuleContext  # noqa: E402
from coc.npc_behavior import NpcBehavior  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []
TOOL_NAME = "gen__update_npc_state"
MODULE_NAME = "npc_behavior"
CFG = config.TUNABLE["npc_behavior"]
REJECT_TEXT = ("引用冲突：NPC 'npc_missing' 未注册，请先由 KP 叙事自然引入并由后台登记"
               "（用实体白名单中的 ID）。")


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def brief(value, limit: int = 320) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


@contextmanager
def env_switch(value: str | None):
    old = os.environ.get("TOOL_TWO_PHASE_ENABLED")
    if value is None:
        os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
    else:
        os.environ["TOOL_TWO_PHASE_ENABLED"] = str(value)
    try:
        yield
    finally:
        if old is None:
            os.environ.pop("TOOL_TWO_PHASE_ENABLED", None)
        else:
            os.environ["TOOL_TWO_PHASE_ENABLED"] = old


class FakeBus:
    """最小总线：只提供 handler 用到的门禁与 trace（不装配完整模块系统）。"""

    round_no = 1
    current_module = None

    def __init__(self) -> None:
        self.records: list[dict] = []

    def is_enabled(self, module_name: str) -> bool:
        return True

    def trace(self, module: str, event: str, detail: str = "") -> None:
        self.records.append({"module": module, "event": event, "detail": detail})

    def add_constraint(self, **_kwargs) -> None:
        return None


class FakeAssembler:
    def inject(self, *_args, **_kwargs) -> None:
        return None


def snap(store: StateStore) -> str:
    return json.dumps(store.snapshot(), ensure_ascii=False, sort_keys=True,
                      default=str)


def make_store() -> tuple[StateStore, str]:
    store = StateStore()
    store.set_round(1)
    npc_id = store.create_entity("npc", {"core": {"name": "阿青"}}, source="test")
    return store, npc_id


def build_gateway(store: StateStore):
    gateway = ToolGateway()
    module = NpcBehavior()
    # 与真实 ModuleBus.register 同口径：模块 writes 声明进 owner 注册表
    # （STATE_OWNER_ENFORCE 缺省开；否则提交时 npc_behavior 会被判越权）。
    state_access.register_module_writes(module.name, module.writes)
    bus = FakeBus()
    ai = AIPrimitives(bus, gateway, FakeAssembler(), module.name)
    ctx = ModuleContext(store, ai, bus, "npc-test", 0)
    module.on_register(ctx)
    return gateway, module, bus, ctx


def execute(gateway: ToolGateway, args: dict, text: str | None = None) -> dict:
    async def _go():
        if text is not None:
            round_scope.set_text(text)
        try:
            # 与 game_loop 工具循环同口径：handler 内写入归工具 owner。
            with state_access.writer_scope(gateway.writer_of(TOOL_NAME)):
                return await gateway.execute(TOOL_NAME, args)
        finally:
            if text is not None:
                round_scope.clear()
    return asyncio.run(_go())


def open_scope(gateway: ToolGateway, store: StateStore, *,
               sid: str = "s-npc", round_no: int = 1):
    gateway.begin_round(session_id=sid, round_no=round_no)
    gateway.begin_proposal_scope(session_id=sid, round_no=round_no, state=store)
    return gateway.current_proposal_scope()


def event_of(store: StateStore) -> dict:
    events = store.get_events()
    return events[0] if events else {}


# ============================================================
# N01 开关 0 旧路径 + 无 builder 旧路径 + 拒绝语义
# ============================================================
def test_n01_switch_zero_old_path() -> None:
    print("-- N01 开关 0 / 无 builder：旧直接路径与拒绝语义 --")
    with env_switch("0"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        before = snap(store)
        res = execute(gateway, {"npc_id": npc_id, "relation_note": "保持提防",
                                "history_note": "夜里去过码头", "rumor": "码头有异动"},
                      text="你在酒馆里听见有人提起他。")
        after = snap(store)
        rec = (store.get_data("npc_bg", "store") or {}).get(npc_id) or {}
        found = store.get_data("world_foundation", f"npc_bg:{npc_id}") or {}
        check("N01 开关 0：旧路径直接落 npc_bg store（计数/轮次/粒度）",
              before != after and res.get("updated") is True
              and res.get("npc") == "阿青"
              and res.get("granularity") == "低"
              and rec.get("interaction_count") == 1
              and rec.get("last_seen_round") == 1
              and rec.get("relation") == "保持提防"
              and rec.get("granularity") == "低"
              and rec.get("history") == [] and rec.get("rumors") == [],
              brief({"res": res, "rec": rec}))
        check("N01 开关 0：旧路径直接写 world_foundation（压缩态）",
              found == {"name": "阿青", "relation": "保持提防",
                        "rumors": [], "granularity": "低"},
              brief(found))
        ev = event_of(store)
        check("N01 开关 0：event 字段不变（actor/target/action/detail/round）",
              ev.get("actor") == "NPC后台"
              and ev.get("target") == "阿青"
              and ev.get("action") == "状态申报"
              and ev.get("detail") == "保持提防"
              and ev.get("round") == 1,
              brief(ev))
        check("N01 开关 0：无提案作用域、无提交报告",
              gateway.current_proposal_scope() is None
              and gateway.last_commit_report is None)
        check("N01 开关 0：write_mode 声明仍为 proposal（开关关不生效）",
              gateway.write_mode_of(TOOL_NAME) == "proposal")

        # 未登记 NPC：拒绝原文不变、不写
        before_rej = snap(store)
        rej = execute(gateway, {"npc_id": "npc_missing", "relation_note": "x"},
                      text="酒馆里没人听说过这个名字。")
        check("N01 旧路径：未登记 NPC 拒绝原文不变且不写",
              rej == {"updated": False, "error": REJECT_TEXT}
              and snap(store) == before_rej,
              brief(rej))

    # 开关 1 但无作用域 → 无 builder，仍走旧直接路径
    with env_switch("1"):
        store5, npc5 = make_store()
        gateway5, _m5, _b5, _c5 = build_gateway(store5)
        before5 = snap(store5)
        res5 = execute(gateway5, {"npc_id": npc5, "relation_note": "无域写入"},
                       text="潮水拍打礁石。")
        rec5 = (store5.get_data("npc_bg", "store") or {}).get(npc5) or {}
        check("N01 开关 1 无作用域（无 builder）：旧路径直接写 npc_bg/foundation/event",
              before5 != snap(store5)
              and res5.get("updated") is True
              and rec5.get("interaction_count") == 1
              and (store5.get_data("world_foundation", f"npc_bg:{npc5}") or {})
              .get("relation") == "无域写入"
              and event_of(store5).get("detail") == "无域写入"
              and gateway5.current_proposal_scope() is None
              and gateway5.last_commit_report is None,
              brief({"res": res5, "rec": rec5}))


# ============================================================
# N02/N03 开关 1 提案不落盘 + 提交 store+foundation+event
# ============================================================
def test_n02_n03_proposal_and_commit() -> None:
    print("-- N02/N03 开关 1：提案不落盘 / 提交 store + foundation + event --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "你听见酒馆老板低声说，他这些天总往码头跑。"
        before = snap(store)
        res = execute(gateway, {"npc_id": npc_id, "relation_note": "关系微妙"},
                      text=draft)
        after = snap(store)
        check("N02 提案期不落盘（StateStore 快照不变）",
              before == after and res.get("updated") is True
              and res.get("granularity") == "低"
              and res.get("npc") == "阿青",
              brief({"res": res,
                     "proposal": scope.proposals[0].public()
                     if scope.proposals else None}))
        check("N02 npc_bg / world_foundation / event_log 均未落已提交状态",
              store.get_data("npc_bg", "store") is None
              and store.get_data("world_foundation", f"npc_bg:{npc_id}") is None
              and store.get_events() == [],
              brief({"npc_bg": store.get_data("npc_bg", "store"),
                     "events": store.get_events()}))
        prop = scope.proposals[0] if scope.proposals else None
        check("N02 提案进入作用域，ops=set_data → write_foundation → append_event",
              len(scope.proposals) == 1 and prop is not None
              and [op.get("op") for op in prop.ops]
              == ["set_data", "write_foundation", "append_event"]
              and prop.ops[0].get("type") == "npc_bg"
              and prop.ops[0].get("key") == "store"
              and prop.ops[0].get("value", {}).get(npc_id, {})
              .get("interaction_count") == 1
              and prop.ops[1].get("key") == f"npc_bg:{npc_id}"
              and prop.ops[1].get("layer") == "global"
              and prop.ops[1].get("value", {}).get("relation") == "关系微妙"
              and prop.ops[2].get("actor") == "NPC后台"
              and prop.ops[2].get("target") == "阿青"
              and prop.ops[2].get("action") == "状态申报"
              and prop.ops[2].get("detail") == "关系微妙"
              and prop.status == "proposed"
              and prop.tool == TOOL_NAME and prop.writer == MODULE_NAME,
              brief(prop.public() if prop else None))
        evid = prop.evidence if prop is not None else []
        check("N02 提案证据绑定当前草稿 + system_record",
              prop is not None
              and sorted(a.kind for a in evid) == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft
                      and a.status == "active" for a in evid)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop.intent_id
                      and a.status == "active" for a in evid),
              brief([a.public() for a in evid]))

        report = gateway.commit_proposals(state=store, final_text=draft)
        receipt = report.committed[0] if report and report.committed else None
        check("N03 提交成功并生成回执（未回滚）",
              report is not None and report.rolled_back is False
              and report.error == "" and len(report.committed) == 1
              and prop is not None and prop.status == "committed"
              and prop.receipt is not None,
              brief(report.public() if report else None))
        rec = (store.get_data("npc_bg", "store") or {}).get(npc_id) or {}
        check("N03 提交落 npc_bg store（计数/轮次/关系/粒度）",
              rec.get("interaction_count") == 1
              and rec.get("last_seen_round") == 1
              and rec.get("relation") == "关系微妙"
              and rec.get("granularity") == "低",
              brief(rec))
        found = store.get_data("world_foundation", f"npc_bg:{npc_id}") or {}
        check("N03 提交落 world_foundation（压缩态 + global layer）",
              found == {"name": "阿青", "relation": "关系微妙",
                        "rumors": [], "granularity": "低"}
              and store.get_foundation_layer(f"npc_bg:{npc_id}") == "global",
              brief({"found": found,
                     "layer": store.get_foundation_layer(f"npc_bg:{npc_id}")}))
        check("N03 提交落 event（动作/目标/细节/round 正确）",
              len(store.get_events()) == 1
              and event_of(store).get("actor") == "NPC后台"
              and event_of(store).get("target") == "阿青"
              and event_of(store).get("action") == "状态申报"
              and event_of(store).get("detail") == "关系微妙"
              and event_of(store).get("round") == 1,
              brief(store.get_events()))
        check("N03 回执记录工具/writer/writes/证据",
              receipt is not None and receipt.tool == TOOL_NAME
              and receipt.writer == MODULE_NAME
              and receipt.actor == MODULE_NAME
              and [w.get("op") for w in receipt.writes]
              == ["set_data", "write_foundation", "append_event"]
              and receipt.writes[1].get("type") == "world_foundation"
              and receipt.writes[1].get("layer") == "global"
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active"
                      and e.get("record_tool") == TOOL_NAME
                      for e in receipt.evidence),
              brief(receipt.public() if receipt else None))
        check("N03 无 evidence_missing / evidence_stale 拒绝",
              all(r.get("reason") not in ("evidence_missing", "evidence_stale")
                  for r in report.rejected),
              brief(report.rejected if report else None))

        # 工具 schema 不改（盲 AI）：仍只有 npc_id/relation_note/history_note/rumor
        params = next((t["function"]["parameters"]
                       for t in gateway.openai_tools()
                       if t["function"]["name"] == TOOL_NAME), {})
        names = sorted((params or {}).get("properties", {}).keys())
        schema_text = json.dumps(params, ensure_ascii=False)
        check("N03 工具 schema 不扩充（无 evidence/system_record）",
              names == ["history_note", "npc_id", "relation_note", "rumor"]
              and (params or {}).get("required") == ["npc_id"]
              and "system_record" not in schema_text
              and "evidence" not in schema_text,
              brief({"names": names}))


# ============================================================
# N04 回滚不落盘
# ============================================================
def test_n04_rollback() -> None:
    print("-- N04 开关 1：回滚不落盘 --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "酒馆里有人提到他最近的行踪。"
        before = snap(store)
        execute(gateway, {"npc_id": npc_id, "relation_note": "回滚测试"}, text=draft)
        rep = gateway.rollback_proposals(restore=True)
        check("N04 生成期回滚：提案 expired、已提交状态不变",
              rep is not None and rep.rolled_back is True
              and scope.status == "rolled_back"
              and all(p.status == "expired" for p in scope.proposals)
              and before == snap(store)
              and store.get_data("npc_bg", "store") is None
              and store.get_events() == []
              and store.list_foundation() == {},
              brief({"report": rep.public() if rep else None,
                     "status": scope.status}))
        check("N04 回滚后作用域退场，重复回滚无操作",
              gateway.current_proposal_scope() is None
              and gateway.rollback_proposals(restore=True) is None
              and tool_proposal.rollback_scope(scope, restore=True) is rep)

        # 提交后 restore 回滚（模拟存档失败）：应回到提交前、不留 npc_bg/foundation/event
        store2, npc2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        before2 = snap(store2)
        draft2 = "码头上的雾比往常更浓。"
        execute(gateway2, {"npc_id": npc2, "relation_note": "提交后回滚"}, text=draft2)
        rep_commit = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("N04 前置：提交后 npc_bg/foundation/event 已落地",
              rep_commit is not None and rep_commit.rolled_back is False
              and (store2.get_data("npc_bg", "store") or {}).get(npc2, {})
              .get("interaction_count") == 1
              and store2.get_data("world_foundation", f"npc_bg:{npc2}") is not None
              and len(store2.get_events()) == 1,
              brief(rep_commit.public() if rep_commit else None))
        rep_rb = gateway2.rollback_proposals(restore=True)
        check("N04 提交后 restore 回滚：npc_bg/foundation/events 回到提交前、回执清空",
              rep_rb is not None and rep_rb.rolled_back is True
              and rep_rb.error == "rolled_back_after_commit"
              and before2 == snap(store2)
              and store2.get_data("npc_bg", "store") is None
              and store2.list_foundation() == {}
              and scope2.receipts == {}
              and scope2.status == "rolled_back",
              brief(rep_rb.public() if rep_rb else None))


# ============================================================
# N05 读己写（npc_bg store）+ get_tags 高粒度
# ============================================================
def test_n05_read_own_write_and_tags() -> None:
    print("-- N05 开关 1：同轮 handler 读己写 + get_tags 高粒度 --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        draft = "酒馆的灯影里，他的影子显得格外沉默。"
        before = snap(store)
        r1 = execute(gateway, {"npc_id": npc_id, "relation_note": "一"}, text=draft)
        r2 = execute(gateway, {"npc_id": npc_id, "relation_note": "二"}, text=draft)
        r3 = execute(gateway, {"npc_id": npc_id, "relation_note": "三",
                               "history_note": "夜里独自去了码头",
                               "rumor": "码头有人看见他"},
                     text=draft)
        recs = [(store_op.get("value") or {}).get(npc_id, {})
                for p in scope.proposals
                for store_op in p.ops if store_op.get("op") == "set_data"]
        check("N05 三次调用读己写累加（1→2→3；前两次低粒度、第三次达阈值高粒度）",
              r1.get("granularity") == "低"
              and r2.get("granularity") == "低"
              and r3.get("granularity") == "高"
              and [r.get("interaction_count") for r in recs] == [1, 2, 3]
              and recs[0].get("last_seen_round") == 1
              and recs[1].get("last_seen_round") == 1
              and recs[2].get("last_seen_round") == 1,
              brief({"r1": r1, "r2": r2, "r3": r3,
                     "counts": [r.get("interaction_count") for r in recs]}))
        check("N05 高粒度才追加历史与传闻（第三次）",
              recs[2].get("history")
              == [{"round": 1, "note": "夜里独自去了码头"}]
              and recs[2].get("rumors") == ["码头有人看见他"]
              and recs[0].get("history") == [] and recs[0].get("rumors") == [],
              brief(recs[2]))
        check("N05 读己写仅作用域可见（已提交 StateStore 不变）",
              before == snap(store)
              and store.get_data("npc_bg", "store") is None
              and store.get_events() == []
              and store.list_foundation() == {})
        rep = gateway.commit_proposals(state=store, final_text=draft)
        final = (store.get_data("npc_bg", "store") or {}).get(npc_id) or {}
        check("N05 提交后三条提案按序落盘（最终计数 3、高粒度、历史/传闻）",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 3
              and final.get("interaction_count") == 3
              and final.get("granularity") == "高"
              and final.get("history")
              == [{"round": 1, "note": "夜里独自去了码头"}]
              and final.get("rumors") == ["码头有人看见他"]
              and store.get_data("world_foundation", f"npc_bg:{npc_id}", {})
              .get("granularity") == "高",
              brief({"final": final,
                     "foundation": store.get_data("world_foundation", f"npc_bg:{npc_id}"),
                     "report": rep.public() if rep else None}))

        # get_tags：标签「关键人物」/「线索」→ 首轮即高粒度（不依赖计数阈值）
        store2, npc2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        store2.add_tag(npc2, "线索", source="test")
        scope2 = open_scope(gateway2, store2)
        draft2 = "他袖口沾着码头特有的盐渍。"
        r4 = execute(gateway2, {"npc_id": npc2, "history_note": "曾在码头出现过",
                                "rumor": "他熟悉潮汐"}, text=draft2)
        check("N05 get_tags 命中「线索」→ 首轮高粒度并记录历史/传闻",
              r4.get("granularity") == "高"
              and r4.get("updated") is True
              and scope2.proposals
              and (scope2.proposals[0].ops[0].get("value") or {})
              .get(npc2, {}).get("history")
              == [{"round": 1, "note": "曾在码头出现过"}],
              brief({"res": r4,
                     "proposal": scope2.proposals[0].public()
                     if scope2.proposals else None}))
        check("N05 get_tags 读取只读（未落已提交状态、无 tag 写提案）",
              store2.get_data("npc_bg", "store") is None
              and [op.get("op") for op in scope2.proposals[0].ops]
              == ["set_data", "write_foundation", "append_event"]
              and store2.get_tags(npc2)
              == [{"tag": "线索", "source": "test", "weight": 1.0}],
              brief(scope2.proposals[0].public() if scope2.proposals else None))

        # 标签「关键人物」同样走 get_tags
        store3, npc3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        store3.add_tag(npc3, "关键人物", source="test")
        open_scope(gateway3, store3)
        r5 = execute(gateway3, {"npc_id": npc3, "relation_note": "关键"}, text=draft2)
        check("N05 get_tags 命中「关键人物」→ 高粒度",
              r5.get("granularity") == "高",
              brief(r5))


# ============================================================
# N06 system_record 证据（真实时序：草稿为空）
# ============================================================
def test_n06_system_record_evidence() -> None:
    print("-- N06 开关 1：system_record 证据（真实时序/草稿为空） --")
    with env_switch("1"):
        store, npc_id = make_store()
        gateway, _module, _bus, _ctx = build_gateway(store)
        scope = open_scope(gateway, store)
        round_scope.clear()      # 工具早于正文定稿 → builder.draft_text == ""
        res = execute(gateway, {"npc_id": npc_id, "relation_note": "暗中观察"})
        prop = scope.proposals[0] if scope.proposals else None
        evid = prop.evidence if prop is not None else []
        intent_row = (gateway.intent_snapshot() or [{}])[-1]
        check("N06 草稿为空时提案证据仅有 system_record",
              res.get("updated") is True
              and prop is not None and len(evid) == 1
              and evid[0].kind == "system_record"
              and evid[0].record_tool == TOOL_NAME
              and evid[0].record_id == prop.intent_id
              and bool(prop.intent_id)
              and evid[0].record_id == intent_row.get("intent_id")
              and evid[0].quote == "" and evid[0].status == "active",
              brief({"res": res,
                     "evidence": [a.public() for a in evid],
                     "intent": intent_row}))
        rep = gateway.commit_proposals(
            state=store, final_text="酒馆里的人说，他这些天总在黄昏出门。")
        reasons = [r.get("reason") for r in rep.rejected] if rep else []
        receipt = rep.committed[0] if rep and rep.committed else None
        ev = receipt.evidence[0] if receipt and receipt.evidence else {}
        check("N06 真实时序提交成功、不再 evidence_missing",
              rep is not None and rep.rolled_back is False
              and len(rep.committed) == 1
              and "evidence_missing" not in reasons
              and "evidence_stale" not in reasons
              and (store.get_data("npc_bg", "store") or {}).get(npc_id, {})
              .get("relation") == "暗中观察"
              and store.get_data("world_foundation", f"npc_bg:{npc_id}") is not None,
              brief({"report": rep.public() if rep else None,
                     "store": store.get_data("npc_bg", "store")}))
        check("N06 回执记录 system_record（kind/record_id/record_tool/active）",
              receipt is not None and len(receipt.evidence) == 1
              and ev.get("kind") == "system_record"
              and ev.get("record_id") == (prop.intent_id if prop else "")
              and ev.get("record_tool") == TOOL_NAME
              and ev.get("status") == "active",
              brief(ev))

        # 正文已存在时：叙事引文 + system_record 同时保留
        store2, npc2 = make_store()
        gateway2, _m2, _b2, _c2 = build_gateway(store2)
        scope2 = open_scope(gateway2, store2)
        draft2 = "海雾漫上石阶，有人在雾里低声交谈。"
        execute(gateway2, {"npc_id": npc2, "relation_note": "雾中交谈"}, text=draft2)
        prop2 = scope2.proposals[0] if scope2.proposals else None
        evid2 = prop2.evidence if prop2 else []
        check("N06 草稿非空：叙事引文 + system_record 混合证据",
              prop2 is not None
              and sorted(a.kind for a in evid2)
              == ["narrative_quote", "system_record"]
              and any(a.kind == "narrative_quote" and a.quote == draft2
                      and a.status == "active" for a in evid2)
              and any(a.kind == "system_record"
                      and a.record_tool == TOOL_NAME
                      and a.record_id == prop2.intent_id
                      and a.status == "active" for a in evid2),
              brief([a.public() for a in evid2]))
        rep2 = gateway2.commit_proposals(state=store2, final_text=draft2)
        check("N06 混合证据提交成功（无 evidence_* 拒绝）",
              rep2 is not None and rep2.rolled_back is False
              and len(rep2.committed) == 1
              and all(r.get("reason") not in ("evidence_missing",
                                              "evidence_stale")
                      for r in rep2.rejected),
              brief(rep2.public() if rep2 else None))

        # 终稿改写使叙事引文失效：system_record 仍在 → 提案仍可提交
        store3, npc3 = make_store()
        gateway3, _m3, _b3, _c3 = build_gateway(store3)
        scope3 = open_scope(gateway3, store3)
        draft3 = "你在酒馆里听见有人提起他最近的行踪。"
        execute(gateway3, {"npc_id": npc3, "relation_note": "改写仍提交"},
               text=draft3)
        rep3 = gateway3.commit_proposals(
            state=store3, final_text="窗外的雨一直下。")
        receipt3 = rep3.committed[0] if rep3 and rep3.committed else None
        ev3 = receipt3.evidence if receipt3 else []
        prop3 = scope3.proposals[0] if scope3.proposals else None
        anchors3 = prop3.evidence if prop3 else []
        check("N06 终稿改写：system_record 仍有效、叙事锚点标 stale",
              rep3 is not None and rep3.rolled_back is False
              and len(rep3.committed) == 1
              and any(e.get("kind") == "system_record"
                      and e.get("status") == "active" for e in ev3)
              and not any(e.get("kind") == "narrative_quote"
                          and e.get("status") == "active" for e in ev3)
              and any(a.kind == "narrative_quote" and a.status == "stale"
                      for a in anchors3),
              brief({"receipt_ev": ev3,
                     "anchors": [a.public() for a in anchors3]}))


# ============================================================
# N07 owner 审计
# ============================================================
def test_n07_owner_audit() -> None:
    print("-- N07 开关 1：owner 审计记在 npc_behavior 名下 --")
    with env_switch("1"):
        old_audit = bool(getattr(config, "STATE_OWNER_AUDIT", False))
        old_enforce = bool(getattr(config, "STATE_OWNER_ENFORCE", False))
        state_access.reset_owner_registry()
        try:
            config.STATE_OWNER_AUDIT = True
            config.STATE_OWNER_ENFORCE = False
            store, npc_id = make_store()
            gateway, module, _bus, _ctx = build_gateway(store)
            state_access.register_module_writes(module.name, module.writes)
            scope = open_scope(gateway, store)
            draft = "酒馆的烛火晃了一下，有人推门出去了。"
            execute(gateway, {"npc_id": npc_id, "relation_note": "owner 审计"},
                    text=draft)
            state_access.take_owner_audit()   # 丢弃提案期外的旧审计
            rep = gateway.commit_proposals(state=store, final_text=draft)
            recs = state_access.take_owner_audit()
            npc_recs = [r for r in recs if r.get("state_type") == "npc_bg"]
            found_recs = [r for r in recs
                          if r.get("state_type") == "world_foundation"]
            evt_recs = [r for r in recs if r.get("op") == "append_event"]
            check("N07 工具归属仍是 npc_behavior（注册/owner 未改）",
                  gateway.writer_of(TOOL_NAME) == MODULE_NAME
                  and gateway.has_tool(TOOL_NAME)
                  and gateway.write_mode_of(TOOL_NAME) == "proposal",
                  brief({"writer": gateway.writer_of(TOOL_NAME)}))
            check("N07 回执 writer/actor/tool 正确",
                  rep is not None and rep.rolled_back is False
                  and len(rep.committed) == 1
                  and rep.committed[0].writer == MODULE_NAME
                  and rep.committed[0].actor == MODULE_NAME
                  and rep.committed[0].tool == TOOL_NAME,
                  brief(rep.committed[0].public() if rep and rep.committed
                        else (rep.public() if rep else None)))
            check("N07 npc_bg set_data 审计记在 npc_behavior 名下（非 engine）",
                  len(npc_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in npc_recs),
                  brief(npc_recs))
            check("N07 world_foundation 审计记在 npc_behavior 名下",
                  len(found_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          for r in found_recs),
                  brief(found_recs))
            check("N07 append_event 审计记在 npc_behavior 名下（event_log）",
                  len(evt_recs) >= 1
                  and all(r.get("writer") == MODULE_NAME
                          and r.get("violation") is False
                          and r.get("state_type") == "event_log"
                          for r in evt_recs),
                  brief(evt_recs))
            check("N07 提交后 npc_bg store 落盘（owner 校验未拦）",
                  scope.status == "committed"
                  and (store.get_data("npc_bg", "store") or {})
                  .get(npc_id, {}).get("relation") == "owner 审计",
                  brief(store.get_data("npc_bg", "store")))
        finally:
            config.STATE_OWNER_AUDIT = old_audit
            config.STATE_OWNER_ENFORCE = old_enforce
            state_access.reset_owner_registry()


# ============================================================
# N08 静态断言
# ============================================================
def test_n08_static_assertions() -> None:
    print("-- N08 静态断言：只迁移这一支 / on_player_input 不改 / schema 不改 / 无私有写口 --")
    source = (ROOT / "coc" / "npc_behavior.py").read_text(encoding="utf-8")
    handler = source.split("def update_npc(args: dict) -> dict:", 1)[1].split(
        "ctx.ai.register_tool(", 1)[0]
    on_player_input = source.split("def on_player_input", 1)[1]
    builder_branch = handler.split("npc = ctx.state.get_entity", 1)[0]
    old_branch = "npc = ctx.state.get_entity" + handler.split(
        "npc = ctx.state.get_entity", 1)[1]
    schema_block = source.split('name="gen__update_npc_state",', 1)[1].split(
        "handler=update_npc,", 1)[0]

    check("N08 gen__update_npc_state 以 write_mode=\"proposal\" 注册",
          'write_mode="proposal"' in source
          and "handler=update_npc," in source)
    check("N08 handler 有 builder 分支（实体/tags/store 只经 builder）",
          "builder = ctx.ai.current_proposal_builder()" in handler
          and "builder.get_entity(" in handler
          and 'builder.get_data("npc_bg", "store", {})' in builder_branch
          and 'builder.get_tags(npc["id"])' in builder_branch
          and 'builder.set_data("npc_bg", "store", store)' in builder_branch
          and "builder.write_foundation(" in builder_branch
          and 'builder.append_event("NPC后台"' in builder_branch)
    check("N08 builder 分支不碰 ctx.state",
          "ctx.state." not in builder_branch)
    check("N08 handler 加 system_record 证据（草稿非空时保留叙事引文）",
          "builder.add_system_record()" in handler
          and "if builder.draft_text:" in handler
          and "builder.add_evidence(builder.draft_text)" in handler)
    check("N08 无 builder 旧路径逐字保留",
          'npc = ctx.state.get_entity(args.get("npc_id", ""))' in old_branch
          and 'store = ctx.state.get_data("npc_bg", "store", {}) or {}' in old_branch
          and 'any(t["tag"] in ("关键人物", "线索") for t in ctx.state.get_tags(npc["id"]))'
              in old_branch
          and 'ctx.state.set_data("npc_bg", "store", store, source=self.name)'
              in old_branch
          and 'ctx.state.write_foundation(' in old_branch
          and 'ctx.state.append_event("NPC后台"' in old_branch)
    check("N08 未登记 NPC 拒绝语义两路一致（后台登记指引出现两次）",
          handler.count("引用冲突：NPC") == 2
          and handler.count("请先由 KP 叙事自然引入并由后台登记（用实体白名单中的 ID）。") == 2)
    check("N08 低粒度提示语两路一致（返回语义保留）",
          handler.count("已入后台档案。") == 2
          and handler.count("（低粒度：仅保留基础状态，无历史轨迹）") == 2
          and handler.count("已入后台档案。") == 2)
    check("N08 on_player_input 未被本支改动（无 builder、无提案概念）",
          "current_proposal_builder" not in on_player_input
          and "builder." not in on_player_input
          and "write_foundation" not in on_player_input
          and "ctx.state.get_data" in on_player_input)
    check("N08 工具 schema 未扩充（无 evidence/system_record）",
          '"npc_id"' in schema_block
          and '"required": ["npc_id"]' in schema_block
          and '"relation_note"' in schema_block
          and '"history_note"' in schema_block
          and '"rumor"' in schema_block
          and "evidence" not in schema_block
          and "system_record" not in schema_block)
    check("N08 新 handler 不碰 StateStore 私有成员",
          "_typed_data" not in source and "_events" not in source)
    check("N08 测试不改开关默认值（环境未残留）",
          os.environ.get("TOOL_TWO_PHASE_ENABLED") is None)
    check("N08 开关缺省 0",
          tool_proposal.two_phase_enabled() is False
          and bool(getattr(config, "TOOL_TWO_PHASE_ENABLED", False)) is False)


def main() -> int:
    print("第一面墙两阶段迁移 gen__update_npc_state（npc_behavior）：")
    test_n01_switch_zero_old_path()
    test_n02_n03_proposal_and_commit()
    test_n04_rollback()
    test_n05_read_own_write_and_tags()
    test_n06_system_record_evidence()
    test_n07_owner_audit()
    test_n08_static_assertions()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
