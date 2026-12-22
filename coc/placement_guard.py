# -*- coding: utf-8 -*-
"""位移守卫 v1：看守「未解释位移」——玩家坐标被程序侧悄悄搬走时记账。
   主判点前移到 pre_persist 写回同段，轮末 on_round_end 兜底。
====================================================================

定位
----
补「玩家坐标被程序侧悄悄搬走」的漏报/误报：轮初记下玩家实体的
``scene_id / parent_id / coord``，之后两处比对：

· ``pre_persist`` 阶段钩子（order 2.1，实体扫描 2.0 之后）——**主判点**：
  生产里唯一会改玩家坐标的路径是 ``entity_scan``（pre_persist 2.0），它在
  ``on_round_end`` 之后跑；判定不前移就永远看不到自然轮的位移
  （窗口错位）。
· ``on_round_end``（轮末）——**兜底**：判「轮初 → 轮末」这段（直调/老引擎/
  钩子未注册的用法仍自足）；本轮已在 pre_persist 判过同一段就按已判快照跳过，
  不双报。

**本轮有该玩家的非 echo move_event → 放行**（事件是「这次移动是我记的账」的
凭据；echo 事件是程序侧 scene.active 重落位，不算凭据）；
没有真事件却变了 → 记一条 ``未解释位移`` finding。

处置口径：
· 默认 finding-only；
· 开 ``PLACEMENT_REPAIR_ENABLED=1`` 时，**只有「无事件」的未解释位移**才把
  ``scene_id / parent_id / coord`` 恢复成上一判定点（轮初 / 上一段末）的值；
· 被动 / 强制 / 超自然 / 场景 / 主动位移都已有 move_event → 一律放行、不修
  （不再按位移类型区分处置，也没有「被动位移被回滚」这条路）。

只做五件事：

1. `on_player_input`：记玩家（首个 ``type=pc`` 实体）的坐标快照；
2. `pre_persist` 钩子（order 2.1）：重读坐标；变了且本轮无该玩家 move_event →
   ``未解释位移`` finding（主判点；修复开关开才修复）；
3. `on_round_end`：兜底判轮初 → 轮末这段；同一段已判过 → 跳过（防双报）；
4. finding 落本模块只读报告（``state.typed_data.placement_guard``）+ trace；
5. （可选，默认关）``PLACEMENT_REPAIR_ENABLED=1`` 时恢复上一判定点
   ``scene_id / parent_id / coord``，report 记 ``repaired/restored`` +
   trace ``unexplained_move_repair``。

宪法依据
--------------------------------------------------
· 分工原则：程序只判客观是否——「坐标有没有变」「本轮有没有移动事件」都是
  可判事实；「这次移动该不该发生 / 叙事合不合理」由 AI 在叙事侧负责，本模块
  不判。用**事件凭据**而非**输入词表**：谁移动谁记账（见 coc/movement），
  守卫只查账，不再猜玩家输入里有没有移动词。
· AI 判断权保留 / 默认 finding-only：缺省只报不改——不回滚坐标、不改
  scene.active、不删实体、不改写任何数据；finding 只落只读报告 + trace，
  **不注入 KP 提示**（不动生成提示词、不新增隐藏指令、不碰事件链）。
  修复必须显式开 ``PLACEMENT_REPAIR_ENABLED=1``（缺省 0），属产品取舍。
· 有序度：读不到 PC / 没有本轮基线 / 坏档坐标 / 报告写失败 / 修复失败 → 静默
  放过（不抛、不制造新故障；修复失败只留 trace，finding 照报）；有事件一律放行
  （宁可漏报，不误报）。
· 剃刀原理：不新增坐标模型、不新增工具面、不新增状态类型；事件读写单源在
  ``coc.movement``（record_move/list_moves），坐标读取复用
  ``entity_model.get_placement``、修复复用 ``entity_model.restore_placement``
  （坐标写入唯一面）；「已判快照」只存模块实例内存（零状态写入）。
· 开关法：``config.PLACEMENT_GUARD_ENABLED`` 缺省 0；关态 = 三个入口一次判断
  直接返回：零读取、零写入、零 trace，且 `coc.assembly.build_coc_engine` 不注册
  本模块（模块数不变）+ pre_persist 钩子取不到实例即零动作。
  ``PLACEMENT_REPAIR_ENABLED`` 缺省 0：检测开、修复关 = 坐标不回滚。

接缝（engine/ 零 coc import）
---------------------------------
本模块是 COC 侧实现，只在开关打开时由 `coc.assembly.build_coc_engine` 注册进
模块总线（`_ds.build_placement_guard()`）；另经 `coc.default_services.
build_stage_hooks()` 注册 pre_persist 阶段钩子（`placement_guard_hook`，
order 2.1）。钩子按名从 ``ctx.bus`` 取**已注册的同一模块实例**（轮初基线 /
已判快照都挂在该实例上）；模块未注册（开关关）或模块被禁用 → 钩子零动作。

    on_player_input（轮初记基线）→ …生成/工具… → on_round_end（兜底判）
    → pre_persist：entity_scan 2.0（落坐标 + 记 move_event）→ 本守卫 2.1（主判）

检测窗口 = 轮初 → pre_persist 2.1（含自然轮 entity_scan 的位移）。两处判定
共用 ``_judged`` 快照（{round, after}）：同一段坐标只判一次、只报一次；
pre_persist 只判「on_round_end 之后的新变化」。窗口外的移动（本轮 pre_persist
之后 / 下一轮轮初之前）由下一轮轮初基线自然吸收。

数据落点
--------
``state.typed_data.placement_guard``（扩展类型，首次写入时 register_type）::

    {"last":  {round, entity_id, name, before, after, move, findings,
               repaired?, restored?, repair_error?},
     "rounds": [近 KEEP_ROUNDS 轮同形报告，追加序]}

    before/after = {scene_id, parent_id, coord}；findings = [finding 文本]；
    move = 解释该轮位移的 move_event 副本（本模块只读，不写 movement）。
    修复（默认关）打开且成功时补 ``repaired=True, restored={...}``；失败补
    ``repaired=False, repair_error="..."``（finding 照报）。
    只在**有 finding 的轮**写报告（无 finding 的轮零写入，保持「无冲突不打扰」）。
    finding 行可经 `list_findings(state)` / `last_report(state)` 只读。

实例观测面（只在内存，不进状态库）：``judge_count`` = 实际判到「坐标变化」的
次数（含被事件放行的轮）——供观测「未解释位移机会」，零状态写入。

已知边界
--------
· 只判 scene/parent/coord 任一变化；两侧 scene 都非空才判（开场未落位/清空
  坐标不判）；同值的幂等写入不判。
· 事件判定口径（本轮有 move_event → 放行）：**该玩家本轮存在
  非 echo 的 move_event** 即放行，不看事件 cause、不做 from/to 精确匹配
  （精确匹配留 v1）。echo 事件（程序侧按 scene.active 重落位，cause=
  scene_resync）**不算凭据**——只有 echo 时
  照报未解释位移。代价：同轮多段位移只要有一段真事件记账，其余段也被放行
  （宁可漏报，不误报）。
· 基线必须属于本轮：OOC 轮 ``on_player_input`` 不跑，钩子不会拿上一轮基线判
  本轮（``_baseline["round"] != ctx.round_no`` → 直接返回）。
· 修复（``PLACEMENT_REPAIR_ENABLED=1``）只恢复 scene/parent/coord 三字段，
  不改 importance / scene.active / 实体其它 data / 叙事文本。
"""
from __future__ import annotations

import config  # noqa: E402  （开关 PLACEMENT_GUARD_ENABLED / PLACEMENT_REPAIR_ENABLED 运行时读——测试可 patch）
from engine import tool_proposal  # noqa: E402  （pre_persist 钩子提案 builder 绑定）
from coc import entity_model  # noqa: E402  （坐标读：get_placement；修复写：restore_placement）
from coc import movement  # noqa: E402  （移动事件单源：守卫只查事件，不看词表）
from modules.base_module import BaseModule, ModuleContext  # noqa: E402

MODULE_NAME = "placement_guard"
STATE_TYPE = "placement_guard"        # finding 报告落点（扩展类型，register_type 幂等）
REPORT_LAST_KEY = "last"
REPORT_ROUNDS_KEY = "rounds"
KEEP_ROUNDS = 20                      # 报告保留轮数（够回看 + 防无限膨胀）
FINDING_KIND = "unexplained_move"     # finding / trace 事件名
FINDING_PREFIX = "未解释位移"
MAX_TRACE_CHARS = 120


# ============================================================
# 开关 / 小工具
# ============================================================
def enabled() -> bool:
    """开关：PLACEMENT_GUARD_ENABLED 缺省 0（运行时读，测试可 patch）。"""
    return bool(getattr(config, "PLACEMENT_GUARD_ENABLED", False))


def repair_enabled() -> bool:
    """修复开关：PLACEMENT_REPAIR_ENABLED 缺省 0（运行时读，测试可 patch）。

    独立于检测开关：检测开、修复关（缺省组合）= 坐标不回滚。
    """
    return bool(getattr(config, "PLACEMENT_REPAIR_ENABLED", False))


def _text(value) -> str:
    return str(value if value is not None else "").strip()


def _round_of(value) -> int:
    """坏档降级：非整数轮号一律当 0（不抛）。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def placement_snapshot(state, entity_id: str) -> dict:
    """读实体坐标快照 ``{scene_id, parent_id, coord}``（缺省空串，不抛）。"""
    try:
        p = entity_model.get_placement(state, entity_id)
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无坐标
        p = {}
    return {"scene_id": _text((p or {}).get("scene_id")),
            "parent_id": _text((p or {}).get("parent_id")),
            "coord": _text((p or {}).get("coord"))}


def judge_unexplained(before, after) -> bool:
    """本轮坐标是否变化到需要「未解释位移」判定（纯函数，不读写 state）。

    放行条件（任一）：
      · before/after 不是 dict；
      · 任一侧 scene 为空（开场未落位 / 坐标被清空——不是「从一个场景到另一个」）；
      · scene / parent / coord 三个坐标字段全同（幂等写入 / 同位置刷新）。
    其余 → True（调用方再查本轮有没有 move_event）。
    """
    b = before if isinstance(before, dict) else {}
    a = after if isinstance(after, dict) else {}
    b_scene, a_scene = _text(b.get("scene_id")), _text(a.get("scene_id"))
    if not b_scene or not a_scene:
        return False
    return not (b_scene == a_scene
                and _text(b.get("parent_id")) == _text(a.get("parent_id"))
                and _text(b.get("coord")) == _text(a.get("coord")))


def _entity_label(state, entity_id: str) -> str:
    """实体显示名（core.name）；读不到 → id 本身（不抛）。"""
    eid = _text(entity_id)
    if not eid:
        return ""
    try:
        ent = state.get_entity(eid)
    except Exception:      # noqa: BLE001 - 只读防呆
        ent = None
    core = ((ent or {}).get("data") or {}).get("core") or {}
    return _text(core.get("name")) or eid


def _location_label(state, placement: dict) -> str:
    """坐标显示：``场景名/父名``（缺项省略）；都空 → 「（无坐标）」。"""
    p = placement if isinstance(placement, dict) else {}
    parts = [x for x in (_entity_label(state, p.get("scene_id")),
                         _entity_label(state, p.get("parent_id"))) if x]
    return "/".join(parts) if parts else "（无坐标）"


def describe_finding(state, *, entity_id: str, name: str, round_no: int,
                     before: dict, after: dict) -> str:
    """拼一条「未解释位移」finding 文本（只描述客观前后，不判叙事）。"""
    b_coord = _text((before or {}).get("coord")) or "无"
    a_coord = _text((after or {}).get("coord")) or "无"
    return (f"{FINDING_PREFIX}：玩家「{name or entity_id}」从"
            f"「{_location_label(state, before)}」到"
            f"「{_location_label(state, after)}」"
            f"（第 {round_no} 轮无移动事件；coord {b_coord}→{a_coord}）")


# ============================================================
# 报告（只读面：list_findings / last_report）
# ============================================================
def _ensure_type(state) -> None:
    """注册 finding 报告类型（幂等；扩展类型，不进 CORE_STATE_TYPES 冻结表）。"""
    state.register_type(
        STATE_TYPE, version=1,
        description="未解释位移 finding 报告（last/rounds；只读报告，不回写坐标）")


def _save_report(state, report: dict, builder=None) -> None:
    """落报告：rounds 追加（保留最近 KEEP_ROUNDS 轮）+ last 覆盖。

    有 builder（on_round_end / pre_persist 钩子提案）时 rounds/last 的读写只经
    builder（读己写看到同作用域前序报告提案；不碰已提交 StateStore）；无 builder
    （开关 0 / 无作用域 / 直接调用）走原直接路径。
    ``_ensure_type`` 是幂等 schema 注册（非 rounds/last 报告数据；已注册时
    直接返回），提交口 ``set_data`` 需要类型先注册。
    """
    _ensure_type(state)
    if builder is not None:
        rounds = builder.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
        rounds = [r for r in rounds if isinstance(r, dict)]
        rounds.append(report)
        builder.set_data(STATE_TYPE, REPORT_ROUNDS_KEY, rounds[-KEEP_ROUNDS:])
        builder.set_data(STATE_TYPE, REPORT_LAST_KEY, report)
        return
    rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    rounds = [r for r in rounds if isinstance(r, dict)]
    rounds.append(report)
    state.set_data(STATE_TYPE, REPORT_ROUNDS_KEY,
                   rounds[-KEEP_ROUNDS:], source=MODULE_NAME)
    state.set_data(STATE_TYPE, REPORT_LAST_KEY, report, source=MODULE_NAME)


def last_report(state) -> dict:
    """读最近一轮未解释位移报告；无/坏档 → {}（不抛，只读防呆）。"""
    try:
        rep = state.get_data(STATE_TYPE, REPORT_LAST_KEY, None)
    except Exception:      # noqa: BLE001 - 只读防呆
        return {}
    return dict(rep) if isinstance(rep, dict) else {}


def list_findings(state) -> list[dict]:
    """列出已落库的**全部**未解释位移 finding（追加序）。

    只读本模块报告（``rounds`` 里超过 KEEP_ROUNDS 的更早轮自然滚出）；空/坏档 → []。
    行：``{kind, round, entity_id, name, text, before, after, repaired, restored}``。
    这是「finding 可见」的公开读面，供回检/审计取用；本模块不据此改任何坐标
    （修复只发生在判定点，默认关）。
    """
    try:
        rounds = state.get_data(STATE_TYPE, REPORT_ROUNDS_KEY, []) or []
    except Exception:      # noqa: BLE001 - 只读防呆
        return []
    out: list[dict] = []
    for rep in rounds if isinstance(rounds, (list, tuple)) else []:
        if not isinstance(rep, dict):
            continue
        for text in rep.get("findings") or []:
            out.append({"kind": FINDING_KIND,
                        "round": rep.get("round"),
                        "entity_id": rep.get("entity_id", ""),
                        "name": rep.get("name", ""),
                        "text": _text(text),
                        "before": dict(rep.get("before") or {}),
                        "after": dict(rep.get("after") or {}),
                        "repaired": bool(rep.get("repaired")),
                        "restored": dict(rep.get("restored") or {})})
    return out


# ============================================================
# 模块（默认 finding-only；修复开关开可恢复上一判定点坐标）
# ============================================================
class PlacementGuard(BaseModule):
    name = MODULE_NAME
    description = "位移守卫：轮初记玩家坐标，pre_persist 主判 / 轮末兜底（默认只报不改）"
    # 坐标挂在实体 data.placement 上（entity_model 读面）；本轮移动事件在
    # movement 扩展类型（coc.movement 写面，本模块只读）。
    reads = {"entity", movement.STATE_TYPE}
    # finding 只写自己的只读报告类型；修复开关开才写 entity 坐标（缺省 0 = 零写入）。
    writes = {STATE_TYPE, "entity"}
    execution_order = 75          # 轮末检测：与 consistency_check(76) 相邻、先于它
    priority = 2
    default_enabled = True

    def __init__(self) -> None:
        super().__init__()
        self._baseline: dict | None = None
        # 上一判定点的坐标快照 {"round": r, "after": {...}}——同一段坐标只判/只报
        # 一次（pre_persist 主判与 on_round_end 兜底共用；只在内存，零状态写入）。
        self._judged: dict | None = None
        # 观测计数（内存）：实际判到「坐标变化」的次数（含被事件放行的轮）。
        self.judge_count = 0

    # ---- 轮初：记玩家坐标快照（开关关 → 一次判断直接返回）----
    def on_player_input(self, ctx: ModuleContext, text: str) -> None:
        self._baseline = None
        self._judged = None
        if not enabled():
            return
        ent = movement.player_entity(ctx.state)
        eid = _text((ent or {}).get("id"))
        if not eid:
            return
        core = ((ent.get("data") or {}).get("core") or {})
        try:
            round_no = _round_of(ctx.round_no)
        except (TypeError, ValueError):
            round_no = 0
        self._baseline = {"round": round_no, "entity_id": eid,
                          "name": _text(core.get("name")) or eid,
                          "placement": placement_snapshot(ctx.state, eid)}

    @staticmethod
    def _hook_proposal(ctx: ModuleContext):
        """取当前 on_round_end 钩子绑定的 ProposalBuilder；取不到 → None。

        开关 0 / 无提案作用域时 game_loop 不绑定（返回 None）；旧假 AI 无
        ``current_proposal_builder`` 访问口也返回 None → 旧直接路径。
        """
        accessor = getattr(ctx.ai, "current_proposal_builder", None)
        if accessor is None:
            return None
        return accessor()

    # ---- 轮末兜底：判轮初 → 轮末这段（pre_persist 已判过同一段 → 跳过）----
    def on_round_end(self, ctx: ModuleContext, ai_text: str,
                     tool_calls: list[dict]) -> None:
        """轮末兜底判定（主判点在 pre_persist 钩子，见 `check_pre_persist`）。

        与 pre_persist 共用 `_judge`：若本轮上一判定点之后坐标没再变 → 直接
        跳过（同轮重入/兜底重跑不双报）；有新变化 → 只判「上一判定点 → 现在」
        这段。有钩子提案 builder 时报告 rounds/last 与（修复开关开时的）
        坐标恢复只经 builder；无 builder 走旧直接路径。
        """
        builder = self._hook_proposal(ctx)
        if builder is not None:
            self._judge(ctx, builder)
            return
        self._judge(ctx)

    def check_pre_persist(self, ctx: ModuleContext, builder=None) -> bool:
        """pre_persist 主判点（order 2.1，entity_scan 2.0 之后）：判本轮新位移。

        触发门：开关开 ∧ 轮初基线属于本轮（OOC 轮没有基线 → 跳过）。
        ``builder``：钩子在提案作用域内绑定后传入（报告/修复只经 builder）；
        缺省 None = 无作用域/开关 0/直接调用，走旧直接路径。
        返回 True = 本次执行了判定（含「有事件放行」与「坐标没变」）；False =
        关态 / 无基线 / 基线不属于本轮。
        """
        return self._judge(ctx, builder)

    def _judge(self, ctx: ModuleContext, builder=None) -> bool:
        """共享判定：读当前坐标 → 排除已判段 → 查本轮事件 → finding/修复。

        ``builder`` 由 on_round_end / pre_persist 钩子提案通道传入（报告
        rounds/last 与修复 restore_placement 只经 builder）；None 走旧直接路径。
        """
        baseline = self._baseline
        if not enabled() or not isinstance(baseline, dict):
            return False
        eid = _text(baseline.get("entity_id"))
        if not eid:
            return False
        name = _text(baseline.get("name")) or eid
        round_no = _round_of(ctx.round_no) or _round_of(baseline.get("round"))
        # 基线必须属于本轮：OOC 轮 on_player_input 不跑，别拿上一轮基线判本轮。
        if round_no <= 0 or _round_of(baseline.get("round")) != round_no:
            return False
        after = placement_snapshot(ctx.state, eid)
        before = dict(baseline.get("placement") or {})
        judged = self._judged
        if isinstance(judged, dict) and _round_of(judged.get("round")) == round_no:
            prev_after = dict(judged.get("after") or {})
            if prev_after == after:
                return True          # 本段已判、坐标没再变 → 跳过（防双报）
            before = prev_after      # 只判「上一判定点之后」的新段
        if not judge_unexplained(before, after):
            self._mark(round_no, after)
            return True
        self.judge_count += 1
        # 有 move_event → 放行（零写入：不写报告、不写坐标、不 trace；事件本身即凭据）。
        try:
            explained = movement.explains_transition(ctx.state, eid, before, after,
                                                     round_no)
        except Exception:      # noqa: BLE001 - 只读防呆：读不到事件按无事件
            explained = {}
        if explained:
            self._mark(round_no, after)
            return True
        finding = describe_finding(ctx.state, entity_id=eid, name=name,
                                   round_no=round_no, before=before, after=after)
        report = {"round": round_no, "entity_id": eid, "name": name,
                  "before": before, "after": after,
                  "move": {}, "findings": [finding]}
        # 修复（开关缺省 0）：只对「无事件」的
        # 未解释位移恢复上一判定点的 scene_id/parent_id/coord。被动/强制/超自然/
        # 场景/主动位移都有事件，走上面的放行分支，这里修不到。失败只留 trace，
        # finding 照报。
        if repair_enabled():
            try:
                if builder is not None:
                    restored = builder.restore_placement(eid, before)
                else:
                    restored = entity_model.restore_placement(
                        ctx.state, eid, before, source=self.name)
            except Exception as e:      # noqa: BLE001 - 修复失败不阻断 finding
                report["repaired"] = False
                report["repair_error"] = f"{type(e).__name__}: {e}"[:MAX_TRACE_CHARS]
                ctx.bus.trace(self.name, "repair_error",
                              f"{eid}: {report['repair_error']}"[:MAX_TRACE_CHARS])
            else:
                report["repaired"] = True
                report["restored"] = dict(restored)
                ctx.bus.trace(self.name, "unexplained_move_repair",
                              "已恢复上一判定点坐标："
                              f"{restored.get('coord') or '（无）'}"[:MAX_TRACE_CHARS])
        try:
            _save_report(ctx.state, report, builder=builder)
        except Exception as e:      # noqa: BLE001 - 报告失败不阻断本轮
            ctx.bus.trace(self.name, "report_error",
                          f"{type(e).__name__}: {e}"[:MAX_TRACE_CHARS])
        ctx.bus.trace(self.name, FINDING_KIND, finding[:MAX_TRACE_CHARS])
        # 修复后以当前实际坐标为准记账；未修复 = after。
        self._mark(round_no, placement_snapshot(ctx.state, eid))
        return True

    def _mark(self, round_no: int, placement: dict) -> None:
        """记「本段已判」快照（只存实例内存；同轮同坐标的重入据此跳过）。"""
        self._judged = {"round": int(round_no or 0),
                        "after": dict(placement or {})}


# ============================================================
# 接线：pre_persist 阶段钩子（entity_scan 2.0 之后、写回/一致性之前）
# ============================================================
def guard_for(ctx):
    """取 ctx 总线里**已注册且启用**的 PlacementGuard 实例；取不到 → None。

    钩子与模块共用同一实例（轮初基线 / 已判快照都挂在实例上）：开关关时
    `coc.assembly.build_coc_engine` 不注册模块 → 这里返回 None → 钩子零动作
    （开关法：关掉即钩子零动作）。
    """
    bus = getattr(ctx, "bus", None)
    if bus is None:
        return None
    getter = getattr(bus, "get_module", None)
    if not callable(getter):
        return None
    try:
        mod = getter(MODULE_NAME)
    except Exception:      # noqa: BLE001 - 取不到按未注册
        return None
    if not isinstance(mod, PlacementGuard):
        return None
    checker = getattr(bus, "is_enabled", None)
    if callable(checker):
        try:
            if not checker(MODULE_NAME):
                return None
        except Exception:      # noqa: BLE001 - 开关读失败按未启用
            return None
    return mod


def _begin_pre_persist_builder(ctx):
    """pre_persist 钩子在提案作用域内按需创建 hook builder；否则 None。

    开关 0 / 无提案作用域 / ctx 无 gateway 访问口 / 创建失败 → None（钩子走
    旧直接路径，开关法）。builder 的 tool/intent/writer 由 gateway 按钩子口径
    生成（``hook__placement_guard__pre_persist``），与同轮工具提案共用同一作用域。
    """
    gateway = getattr(ctx, "gateway", None)
    begin = getattr(gateway, "begin_hook_proposal", None)
    if not callable(begin):
        return None
    try:
        return begin(module=MODULE_NAME, hook="pre_persist")
    except Exception:      # noqa: BLE001 - 建不了 → 旧路径
        return None


async def placement_guard_hook(ctx):
    """阶段钩子（pre_persist, order 2.1）：每轮叙事定稿后判本轮玩家位移。

    触发门：开关开 ∧ 总线里已注册本模块 ∧ 轮初基线属于本轮。主判点在此处
    （entity_scan 2.0 已落坐标 + 记 move_event，本钩子 2.1 紧随其后判账）；
    on_round_end 只兜底。提案作用域内按需创建 hook builder 并绑定执行：报告
    rounds/last 与修复开启时的 restore_placement 只经 builder；有 ops 才追加
    system_record 并收口登记。开关 0 / 无作用域 / 无 gateway 访问口走旧直接
    路径。任何异常只 trace 一条 warn，不向上抛（不阻断本轮）。
    """
    if not enabled():
        return
    mod = guard_for(ctx)
    if mod is None:
        return
    builder = _begin_pre_persist_builder(ctx)
    try:
        if builder is None:
            mod.check_pre_persist(ctx)
        else:
            with tool_proposal.bind_builder(builder):
                mod.check_pre_persist(ctx, builder=builder)
            if builder.ops:
                # 有 ops：程序侧 system_record 证据 + 登记进同一作用域
                builder.add_system_record()
                ctx.gateway.finish_hook_proposal(builder)
    except Exception as e:      # noqa: BLE001 - 前移判定旁路绝不阻断本轮
        try:
            ctx.bus.trace(MODULE_NAME, "warn",
                          f"前移判定异常（{type(e).__name__}: {e}），本轮跳过"
                          [:MAX_TRACE_CHARS])
        except Exception:       # noqa: BLE001 - trace 不可用也不抛
            pass
