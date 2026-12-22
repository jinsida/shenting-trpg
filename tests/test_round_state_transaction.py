# -*- coding: utf-8 -*-
"""轮级状态事务
================================


覆盖（单测 + 接线静态断言）
----------------------------
1. 生成期写入在同一 StateStore 上立即可见；提交（commit）保留全部写入；
2. 回滚（rollback）恢复进入前的实体 / typed_data / 地基 / 事件 / 标签 / 轮号 /
   审计，生成期写入全部撤销，进入事务前的非生成期写入保留；
3. 回滚保留 strict stash（draft）与骰子 pending（含同表 resolved/handoff）；
   strict 的 baseline 等非 draft 字段仍回到进入前快照；
4. commit/rollback 幂等；已提交后再 rollback 为空操作；
5. 接线：round_transaction 只复用既有 StateStore.snapshot()/restore()，不新增
   第二套 state 写口；game_loop 在生成期开始前建事务、冲突/失败/兜底回滚。

运行：``python -X utf8 -B tests/test_round_state_transaction.py``
（必须 ``-B``：目标树不允许生成 ``__pycache__``/``*.pyc``。）

宪法依据
--------
· 分工原则：程序只定义「这一轮生成期写入算不算数」的客观原子边界，
  不改工具语义、不判断叙事内容；
· 剃刀原理 / 唯一写口：不新增写口/开关/配置，只复用 snapshot/restore；
· 开关法：删除测试不改生产行为；无新开关；
· 可证伪优先：以快照/事件/审计读数为证伪面，不信任单端「调用了」。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.state_store import StateStore  # noqa: E402
from engine.round_transaction import RoundStateTransaction  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(ok), detail))
    print(("  [PASS] " if ok else "  [FAIL] ") + name
          + ("" if ok else f" | {detail}"))


def make_store() -> tuple[StateStore, str]:
    store = StateStore()
    store.register_type("round_txn_ext", 1, "round transaction test extension")
    store.register_type("dice_check", 1, "dice check test")
    store.register_type("strict_commit", 1, "strict commit test")
    pc = store.create_entity(
        "pc", {"core": {"name": "林远", "hp": 10, "san": 10}}, source="test")
    store.set_round(1)
    return store, pc


def ops(store: StateStore) -> list[str]:
    return [a["op"] for a in store.audit_tail(limit=10 ** 9)]


def hp_of(store: StateStore, pc: str) -> int:
    return int(store.get_entity(pc)["data"]["core"]["hp"])


# ============================================================
# 1. 事务内可见 + commit 保留
# ============================================================
def test_visible_and_commit() -> None:
    print("-- 事务内可见 / commit 保留 --")
    store, pc = make_store()
    txn = RoundStateTransaction(store)
    check("begin 后 active=True", txn.active is True)
    store.update_entity(pc, {"core": {"hp": 7}}, source="tool")
    store.set_data("round_txn_ext", "k", "v", source="tool")
    store.write_foundation("tx_marker", "kept", source="tool")
    check("生成期写入在事务内立即可见（同 StateStore，无隔离副本）",
          hp_of(store, pc) == 7
          and store.get_data("round_txn_ext", "k") == "v"
          and store.get_data("world_foundation", "tx_marker") == "kept",
          repr((hp_of(store, pc), store.get_data("round_txn_ext", "k"))))
    txn.commit()
    check("commit 后 active=False", txn.active is False)
    check("commit 保留生成期写入",
          hp_of(store, pc) == 7
          and store.get_data("round_txn_ext", "k") == "v"
          and store.get_data("world_foundation", "tx_marker") == "kept",
          repr(store.snapshot().get("typed_data")))
    check("commit 后再 rollback 为空操作（不撤销已提交写入）",
          txn.rollback() is False and hp_of(store, pc) == 7,
          repr(hp_of(store, pc)))


# ============================================================
# 2. rollback 撤销生成期写入、保留进入前写入
# ============================================================
def test_rollback_reverts_generation_writes() -> None:
    print("-- rollback 撤销生成期写入 --")
    store, pc = make_store()
    store.set_data("round_txn_ext", "pre", "keep", source="pre")
    store.add_tag(pc, "pre_tag")
    store.append_event("pc", "npc", "pre_action")
    store.write_foundation("pre_marker", "keep", source="pre")
    store.set_round(1)
    before_events = len(store.get_events(limit=10 ** 6))
    before_ops = ops(store)

    txn = RoundStateTransaction(store)
    store.update_entity(pc, {"core": {"hp": 5}}, source="tool")
    store.set_data("round_txn_ext", "gen", "gone", source="tool")
    store.write_foundation("gen_marker", "gone", source="tool")
    store.add_tag(pc, "gen_tag")
    store.append_event("pc", "npc", "gen_action")
    store.set_round(2)
    check("事务内生成期写入可见",
          hp_of(store, pc) == 5 and store.get_data("round_txn_ext", "gen") == "gone")
    rolled = txn.rollback()
    check("rollback 返回 True 且 active=False",
          rolled is True and txn.active is False, repr(rolled))
    check("实体生成期写入回滚（HP 5→10）", hp_of(store, pc) == 10,
          repr(hp_of(store, pc)))
    check("typed_data：生成期键撤销、进入前键保留",
          store.get_data("round_txn_ext", "gen") is None
          and store.get_data("round_txn_ext", "pre") == "keep",
          repr(store.snapshot().get("typed_data", {}).get("round_txn_ext")))
    check("地基：生成期键撤销、进入前键保留",
          store.get_data("world_foundation", "gen_marker") is None
          and store.get_data("world_foundation", "pre_marker") == "keep",
          repr(store.snapshot().get("typed_data", {}).get("world_foundation")))
    check("标签回滚到进入前",
          [t["tag"] for t in store.get_tags(pc)] == ["pre_tag"],
          repr(store.get_tags(pc)))
    check("事件/轮号回滚到进入前",
          len(store.get_events(limit=10 ** 6)) == before_events
          and store.get_round() == 1,
          repr((len(store.get_events(limit=10 ** 6)), store.get_round())))
    check("审计回滚到进入前（生成期 op 不留痕）",
          ops(store) == before_ops, repr(ops(store)))
    check("重复 rollback 幂等（返回 False）", txn.rollback() is False)


# ============================================================
# 3. rollback 保留 strict stash / 骰子 pending
# ============================================================
def test_rollback_preserves_stash_and_pending() -> None:
    print("-- rollback 保留 draft / pending --")
    store, pc = make_store()
    store.set_data("strict_commit", "baseline", {"round": 1, "hp": 10}, source="pre")
    store.set_data("strict_commit", "records", [{"event": "old_commit"}], source="pre")
    store.set_data("dice_check", "resolved", {"request_id": "old-rid"}, source="pre")

    txn = RoundStateTransaction(store)
    # 生成期：工具改 HP，同时交棒写 pending / strict 暂存写 draft
    store.update_entity(pc, {"core": {"hp": 4}}, source="tool")
    store.set_data("dice_check", "pending",
                   {"request_id": "tx-pending-1", "skill": "侦查",
                    "status": "awaiting_player_roll", "round": 1},
                   source="dice_offer")
    store.set_data("dice_check", "handoff_round", 1, source="dice_offer")
    store.set_data("strict_commit", "draft",
                   {"round": 1, "request_id": "tx-pending-1",
                    "text": "暂存草稿", "conflict_types": ["hp_state_no_check"]},
                   source="strict_commit")
    # 生成期误覆盖 baseline：回滚应回到进入前快照值，而不是保留生成期 baseline
    store.set_data("strict_commit", "baseline", {"round": 1, "hp": 4}, source="tool")
    txn.rollback()

    check("生成期 HP 写入回滚", hp_of(store, pc) == 10, repr(hp_of(store, pc)))
    check("strict draft 保留（stash 不丢）",
          (store.get_data("strict_commit", "draft", None) or {}).get("request_id")
          == "tx-pending-1",
          repr(store.get_data("strict_commit", "draft", None)))
    check("骰子 pending 保留（pending 不丢）",
          (store.get_data("dice_check", "pending", None) or {}).get("request_id")
          == "tx-pending-1",
          repr(store.get_data("dice_check", "pending", None)))
    check("dice_check 同表 handoff_round 也保留",
          store.get_data("dice_check", "handoff_round") == 1,
          repr(store.get_data("dice_check", "handoff_round")))
    check("dice_check 进入前 resolved 仍在（快照值）",
          (store.get_data("dice_check", "resolved", None) or {}).get("request_id")
          == "old-rid",
          repr(store.get_data("dice_check", "resolved", None)))
    check("strict baseline 回到进入前快照值（不保留生成期误写）",
          store.get_data("strict_commit", "baseline") == {"round": 1, "hp": 10},
          repr(store.get_data("strict_commit", "baseline")))
    check("strict records 回到进入前快照值",
          store.get_data("strict_commit", "records") == [{"event": "old_commit"}],
          repr(store.get_data("strict_commit", "records")))


def test_rollback_keeps_preexisting_draft() -> None:
    print("-- 进入前已有 draft：回滚不丢 --")
    store, pc = make_store()
    store.set_data("strict_commit", "draft",
                   {"round": 1, "request_id": "pre-draft", "text": "旧草稿"},
                   source="pre")
    txn = RoundStateTransaction(store)
    store.update_entity(pc, {"core": {"hp": 2}}, source="tool")
    txn.rollback()
    check("进入前 draft 保留（当前 draft 缺失时仍不丢）",
          (store.get_data("strict_commit", "draft", None) or {}).get("request_id")
          == "pre-draft",
          repr(store.get_data("strict_commit", "draft", None)))
    check("同时生成期 HP 写入已回滚", hp_of(store, pc) == 10,
          repr(hp_of(store, pc)))


# ============================================================
# 4. 接线 / 唯一写口静态断言
# ============================================================
def test_wiring() -> None:
    print("-- 接线 / 唯一写口静态断言 --")
    rt_src = (ROOT / "engine" / "round_transaction.py").read_text(encoding="utf-8")
    gl_src = (ROOT / "engine" / "game_loop.py").read_text(encoding="utf-8")
    check("round_transaction 复用 snapshot/restore",
          "state.snapshot()" in rt_src and "state.restore(snap)" in rt_src)
    check("round_transaction 不新增第二套 state 写口",
          all(tok not in rt_src for tok in
              (".set_data(", ".update_entity(", ".create_entity(",
               ".write_foundation(", ".append_event(")))
    check("game_loop 生成期前创建轮级事务",
          "RoundStateTransaction(self.state)" in gl_src)
    check("game_loop 冲突/失败/兜底均有 rollback 接线",
          gl_src.count("round_state_rollback") >= 3
          and "if _round_txn is not None and _round_txn.active:" in gl_src)
    check("game_loop 会话成功保存后才 commit 事务",
          gl_src.find("self._save_session(session_id, history=history, round_no=round_no, display=display_log)")
          < gl_src.find("_round_txn.commit()"))


def main() -> int:
    print("轮级状态事务（单测 + 接线）：")
    test_visible_and_commit()
    test_rollback_reverts_generation_writes()
    test_rollback_preserves_stash_and_pending()
    test_rollback_keeps_preexisting_draft()
    test_wiring()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    total = len(RESULTS)
    print(f"结果：{passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
