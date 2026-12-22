# -*- coding: utf-8 -*-
"""COC 侧 trunk 工具注册（三 COC 专属工具自核心下放）。

工具集（闭包形参化，由 Engine 注入的 state/rules 驱动）：
  · trunk__change_hp   —— HP 变动（COC 规则专属）
  · trunk__add_possession —— 物品栏（COC 规则专属）
  · gen__query_pc_profile —— PC 背景查询（COC 角色卡结构依赖）
gen__note_time_context / gen__note_location 属核心侧通用需求
（见 game_loop._setup_core_tools）。

注册 callable 经 Engine 构造参数 trunk_tools 注入，缺省由
coc/default_services.build_trunk_tools() 提供（COC 缺省装配）。
签名 (gateway, state, rules)：三工具闭包依赖 state/rules（ToolGateway
不持有二者），注册时由 Engine 按本实例的注入值传入——rules 走注入值而非
缺省类。

add_possession 的存在前提（2026-12-13 用户裁定）：
物品必须先在世界上登记（item 实体）才允许获得；写入前解析已存在 item
（item_identity 称呼归一 + item_entities 同名实体查找），未命中 →
status=rejected / reason=item_not_registered、不建实体、不入栏；命中 →
ensure_owned 只加归属（同名实体复用，created 恒 False）。依据：世界中先有
物品，玩家才能获得；不存在「直接被获取」的路径（与 apply acquire_item 同语义）。
该门槛不随 ITEM_IDENTITY_ENABLED 关：开关管「不同称呼归一到同一物品」，
不管「物品在不在世界上」——后者是客观世界法则，开关法不退化客观存在。

已登记物品必须在当前场景或玩家可及来源（玩家 / 在场 NPC 持有、可及容器 /
父实体，复用 placement 与场景指针）；不在 → status=rejected /
reason=item_not_in_scene、零写入；口径与 gen__acquire_item 一致。未登记仍走
item_not_registered 原逻辑。

获得即转随身 · item 唯一所属（2026-12-13 清坐标 / 唯一所属，
`trunk__add_possession` 入栏成功后对同一 item 实体转 holder 归属
（`entity_model.set_placement(owner_kind="holder", owner_id=pc 实体 id)`，持有是
「随身」不是「在场」，scene_id 不作归属 → 场景坐标按唯一所属清空）。
入栏与转归属在**同一事务**：失败整笔回滚（物品栏不落半写）、工具返回 error。
与 `coc.event_apply._acquire_item` 同一语义；归属/坐标写点仍只有
`entity_model.set_placement`（不新增 owner 表/开关）。依据：分工原则（程序维护
归属/坐标一致，不替 AI 叙事）、有序度（不保留自相矛盾状态）、剃刀（owner 落在
既有 placement 上）。

add_possession 双帽（限制物品栏膨胀）：
name 单次长度帽 TUNABLE["trunk"]["possession_name_max_chars"]=40（超帽拒，
与同族 acquire_item [:20] 截断不同姿势，判据取「拒」）+ 物品栏总量帽
TUNABLE["trunk"]["possessions_max_items"]=30（栏满新增拒；幂等分支在帽前，
已拥有不新增故不受帽）。理由：超长物品名直入 state + 事件流 +
query_pc_profile('all') 全量回传面，物品栏无总量帽则 fact_sheet 物品行
（全量拼接注入）随膨胀。

HP 写路径（2026-12-13 迁移 → 删旧直写；
`change_hp` **始终**构造 `change_hp` 事件交统一入口
`coc.hp_change.resource_change(state, "hp", delta, source="trunk", ...)`
`coc.event_apply.apply_event`，HP 唯一写者仍是 `rules.set_hp`）。apply 失败 →
返回 error、**不回退**（旧直写已删除，fail-closed）。 前存在
`TRUNK_HP_VIA_APPLY` 开关与本工具直写分支；按《开关退场条款》删除后 HP 只剩
resource_change 一条路径。
每次工具调用生成**唯一** `event_id`（`trunk-hp:{round}:{uuid4}`）：同一轮两次
-3 是两件事，各自应用（幂等键修正，2026-12-13）。事件字段（event_id /
injury_key / evidence / cause / severity）经 resource_change 原样保留。
有 builder 时 PC/HP 读取走 builder 读己写、`change_hp` 事件（`enqueue=True`）与
`HP变动` 世界事件只经 builder，提交时 `event_apply` 经 `rules.set_hp` 落 HP 并在
同事务落 `injury_claims` / outbox；无 builder 旧直接路径逐字保留；默认开关仍 0。

调 apply 时传 `enqueue=True`——状态、幂等标记与 outbox 记录在**同一事务**
内同成同回滚（`kind="event_applied"`，payload 即 change_hp 事件）；工具**不投递**，
由调用方（测试里的 `event_outbox_worker.drain_once`）claim/ack。

AI 只报受伤严重度 `severity`（none/minor/moderate/severe/critical），程序按
`HP_SEVERITY_DELTA` 映射成 delta（0/-1/-2/-3/-4）——AI 不再碰数值。`delta`
改为可选：显式 delta 优先（治疗/恢复仍用正数 delta，逐字不变；负 delta 需按
下节举证）；两者都无 → 拒绝。
依据：宪法「分工原则 · 程序不碰剧情，AI 不碰数值」；映射是程序侧固定表，
不是提示词推导，也不是 damage_verifier。

severity 路径必须带 `evidence`（本轮草稿里的证据原句）；`injury_key` 缺省由
`derive_injury_key(evidence, cause)`（sha256(evidence + cause)）计算。首次受伤在
写 HP 的**同一事务**里把 `injury_key → {round, evidence, cause, severity}` 记进
`state.typed_data.injury_claims`；同 key 或同 evidence 再次调用 →
`status=rejected / reason=duplicate_injury`，**零写入**（不扣血、不写事件、不记 claim）。
`severity=none` 不是新伤：不记 claim。依据：默认无伤；AI 举证本轮新伤，程序只验证据/重复。

**负 delta 路径也要求 `evidence` + claim**（显式 `delta<0` 与 severity 映射同一口径，
缺证据 → `rejected / missing_evidence`，零写入）；**正 delta（治疗/恢复）不要求**
evidence/claim。`injury_key` 缺省仍按 `derive_injury_key(evidence, cause)`。
把 `injury_key`/`evidence`（及 cause/severity）放进 `change_hp` 事件，交给
`coc.event_apply` 在**同一事务**写 claim（不再提交后另开事务）。主轮显式负数与
对账轮 severity 共用 `injury_claims`，同 evidence 的第二次调用一律
`duplicate_injury`（跨形态双扣收口）。

add_possession 失败语义：
`add_possession` 保持正常拒绝语义（`item_not_registered` / `item_not_in_scene`
仍返回 rejected、零写入）；**不再**维护 add_possession 专用重试队列/入队分支——
可延迟失败由 `ToolGateway` 统一记录（工具名 + 参数），轮末 `entity_scan`
对账后调用 `gateway.replay_deferred()` 重放一次。重放失败不再入队、不循环。
宪法依据：分工原则（物品是否已登记/是否在当前场景是客观是否，程序只判不造物、
不改坐标顺序）/ AI 判断权保留（失败时仍拒、由 AI/后续扫描纠正，程序不替它抢跑）/
开关法（只在 ENTITY_SCAN 开态排队与重放；关态不改任何既有返回语义）/
有序度（重放失败只记结果，不循环、不阻断本轮）/ 剃刀（删除专用队列，
统一到 ToolGateway 一个延迟效果队列，不新增状态类型、不改提示词）。
"""

import hashlib
import uuid

from config import TUNABLE  # noqa: E402  （双帽值单源：TUNABLE["trunk"]·entity_whitelist 同款配置化模式）
from engine import round_blueprint as _round_blueprint  # noqa: E402  （蓝图/只读查询同源投影；engine 只读，零 coc import）
from engine import tool_proposal  # noqa: E402  （物品切片两阶段提案访问口）
from coc import entity_model  # noqa: E402  坐标唯一写者（获得后清场景坐标）
from coc import entity_scan  # noqa: E402  当前场景指针（场景权威只读来源）
from coc import item_entities  # noqa: E402  物品实体只读查找（登记门槛：同名 item 实体）
from coc import item_identity  # noqa: E402  物品身份：写前解析同一物品的不同称呼
from engine import extract_route as _er  # noqa: E402  （Phase6 world.hp schema/路由）
from coc import inventory  # noqa: E402  物品栏唯一读写面（只存 entity_id）


def _round_of(state) -> int | None:
    """只读取当前轮次；测试替代 state / 旧档没有 get_round 时返回 None（不炸）。"""
    try:
        return int(state.get_round())
    except (AttributeError, TypeError, ValueError):
        return None


def _registered_item(state, name: str, identity: dict | None) -> tuple[str, str]:
    """解析「世界里已存在的这件物品」→ `(entity_id, canonical_name)`；未登记 → `("", "")`。

    先取 item_identity 的解析结果（同名/别名/显著中心词 → 既有 item 实体；
    `card:` / `npc:` / `virtual:` 虚拟候选不算物品实体）；解析不中（或开关关闭）
    再按 `core.name` 精确查 `coc.item_entities.find_item_entity`——与 apply
    ``acquire_item`` 的登记门槛同源（同一物理事实，两种入口同口径）。
    只读：不建实体、不写物品栏、不改 state。
    """
    eid = str((identity or {}).get("entity_id") or "").strip()
    canonical = str((identity or {}).get("canonical_name") or "").strip()
    if eid and not eid.startswith(("card:", "npc:", "virtual:")):
        try:
            ent = state.get_entity(eid)
        except Exception:      # noqa: BLE001 - 只读防呆：读不到按未登记
            ent = None
        if isinstance(ent, dict) and ent.get("type") == "item":
            core = ((ent.get("data") or {}).get("core") or {})
            return eid, str(core.get("name") or "").strip() or canonical
    found = item_entities.find_item_entity(state, canonical or name)
    if found is not None:
        core = ((found.get("data") or {}).get("core") or {})
        return str(found.get("id") or "").strip(), str(core.get("name") or "").strip()
    return "", ""


def _claim_item_owner(state, pc_id: str, entity_id: str, *, builder=None) -> bool:
    """把已获得 item 的归属转成 ``holder``（PC 随身）；返回是否真变。

    · 只经 ``entity_model.set_placement(owner_kind="holder", owner_id=pc_id)``
      （placement 唯一写者；scene_id 不作归属 → 场景坐标按唯一所属清空）；
    · 有提案 builder 时（两阶段）：坐标读经 builder、写只经
      ``builder.set_placement``（不碰已提交 StateStore）；无 builder 旧直写逐字保留；
    · 已是「本 PC 持有 + 坐标空」→ 不写、返回 ``False``（重复获得幂等）；
    · 读不到坐标/归属按「无」处理（``False``，不抛）；写失败不吞，抛给调用方
      （add_possession 的外层事务整笔回滚）。
    """
    reader = builder if builder is not None else state
    try:
        current = entity_model.get_placement(reader, entity_id) or {}
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无归属
        current = {}
    if builder is not None:
        builder.set_placement(entity_id, owner_kind="holder", owner_id=pc_id)
    else:
        entity_model.set_placement(state, entity_id,
                                   owner_kind="holder", owner_id=pc_id)
    return (str(current.get("owner_kind") or "") != "holder"
            or str(current.get("owner_id") or "") != str(pc_id or "")
            or bool(str(current.get("scene_id") or "").strip()))


def _active_scene_pair(state) -> tuple[str, str]:
    """当前场景 ``(place id, 场景名)``：场景指针优先，无指针退回 clock.now.place。

    口径与 ``coc.structured_extraction.acquire_item`` 的 ``_active_scene_pair`` /
    ``coc.event_apply._current_scene_id`` / ``coc.take_intent._current_scene``
    同源（同一物理事实、只读取消费）；解析不到 → ``("", "")``，不猜别处。
    """
    try:
        pointer = entity_scan.get_active_scene(state) or {}
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无场景
        pointer = {}
    if isinstance(pointer, dict):
        scene_id = str(pointer.get("entity_id") or "").strip()
        if scene_id:
            return scene_id, str(pointer.get("name") or "").strip()
    try:
        now = state.get_data("clock", "now", {}) or {}
        place = (str(now.get("place") or "").strip()
                 if isinstance(now, dict) else "")
        if not place:
            return "", ""
        ent = state.get_entity(place) or state.find_entity_by_name(place)
        if isinstance(ent, dict) and str(ent.get("type") or "") == "place":
            core = ((ent.get("data") or {}).get("core") or {})
            return (str(ent.get("id") or "").strip(),
                    str(core.get("name") or "").strip() or place)
        return place, place
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无场景
        return "", ""


def _present_npc_ids(state, scene: tuple[str, str]) -> set:
    """在场 NPC 的实体 id 集合（只读；与 acquire_item 同口径）。

    ``npc_location`` 缺省 present + 坐标命中当前场景的 NPC；只读，不写状态。
    """
    scene_id, scene_name = scene
    try:
        locs = state.get_data("npc_location", "locations", {}) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        locs = {}
    out: set = set()
    try:
        entities = state.list_entities(only_world=False) or []
    except Exception:      # noqa: BLE001 - 只读防呆：读不到按无在场 NPC
        return out
    for ent in entities:
        if (not isinstance(ent, dict) or ent.get("type") != "npc"
                or ent.get("scene_only")):
            continue
        eid = str(ent.get("id") or "").strip()
        if not eid:
            continue
        rec = locs.get(eid) or {}
        status = (rec.get("status")
                  if rec.get("status") in ("present", "nearby", "unknown")
                  else "present")
        placed = ""
        try:
            placed = str((entity_model.get_placement(state, eid) or {})
                         .get("scene_id") or "").strip()
        except Exception:      # noqa: BLE001 - 只读防呆
            placed = ""
        if status == "present" or (placed and placed in (scene_id, scene_name)):
            out.add(eid)
    return out


def _item_reachable(state, item_id: str, pc_id: str, scene: tuple,
                    seen=None, depth: int = 0) -> bool:
    """物品是否位于当前场景或玩家可及来源（只读，不写 state）。

    可及来源 = 坐标 ``placement.scene_id`` 命中当前场景 id/精确名；
    或归属为玩家 / 在场 NPC（holder）；或 scene 归属就是当前场景；
    或容器 / 父实体可及（沿 owner/parent 递归，深度上限 4）。
    无场景 / 无坐标 / 读失败 → False（有序度：按不在场景拒绝，不抛给调用方）。
    口径与 ``coc.structured_extraction.acquire_item`` 的 ``_item_reachable`` 一致。
    """
    scene_id, scene_name = scene
    if not scene_id and not scene_name:
        return False
    if not item_id or depth > 4:
        return False
    seen = set() if seen is None else seen
    if item_id in seen:
        return False
    seen.add(item_id)
    try:
        p = entity_model.get_placement(state, item_id) or {}
    except Exception:      # noqa: BLE001 - 只读防呆
        return False
    placed = str(p.get("scene_id") or "").strip()
    if placed and (placed == scene_id or placed == scene_name):
        return True
    kind = str(p.get("owner_kind") or "").strip()
    owner = str(p.get("owner_id") or "").strip()
    if kind == "holder":
        return bool(owner and (owner == pc_id
                               or owner in _present_npc_ids(state, scene)))
    if kind == "container":
        return bool(owner and _item_reachable(state, owner, pc_id, scene,
                                              seen, depth + 1))
    if kind == "scene":
        return bool(owner and (owner == scene_id or owner == scene_name))
    if kind == "void":
        return False
    parent = str(p.get("parent_id") or "").strip()
    if parent:
        if parent == scene_id or parent == scene_name:
            return True
        return _item_reachable(state, parent, pc_id, scene, seen, depth + 1)
    return False


# severity → delta 固定映射（程序侧唯一表；AI 只报档位，不报数值）。
# 档位顺序即受伤程度：none=无伤（0）、minor=轻伤（-1）、moderate=中度（-2）、
# severe=重伤（-3）、critical=濒危重创（-4）。治疗/恢复不走此表，仍用正数 delta。
HP_SEVERITY_DELTA = {
    "none": 0,
    "minor": -1,
    "moderate": -2,
    "severe": -3,
    "critical": -4,
}
HP_SEVERITIES = tuple(HP_SEVERITY_DELTA)

# 受伤举证表（扩展类型；首次写入时 register_type）。
# key = injury_key → {round, evidence, cause, severity}；同 key / 同 evidence 判重。
INJURY_CLAIMS_TYPE = "injury_claims"
INJURY_CLAIMS_VERSION = 1


def derive_injury_key(evidence, cause) -> str:
    """缺省 injury_key：sha256(evidence + cause)（确定性；同证据同来源 → 同键）。"""
    payload = (str(evidence or "").strip() + "\x1f" + str(cause or "").strip())
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _evidence_norm(evidence) -> str:
    """证据判重的字符级归一口径：折叠空白 + casefold（不做语义判断）。"""
    return " ".join(str(evidence or "").split()).casefold()


def _injury_claims(state, builder=None) -> dict[str, dict]:
    """只读快照里的 `injury_claims` 表（未注册/坏档 → 空表，不炸）。

    有提案 builder 时叠加本作用域未拒绝提案里 `apply_event(change_hp)`
    负 delta 事件的 pending claim（读己写；与提交时 ``event_apply`` 落账
    同口径），供同轮判重；不改已提交 StateStore。
    """
    try:
        table = (state.snapshot().get("typed_data") or {}).get(INJURY_CLAIMS_TYPE) or {}
    except Exception:          # noqa: BLE001 - 只读防呆：读不到按无 claim
        table = {}
    claims = ({str(k): v for k, v in table.items()}
              if isinstance(table, dict) else {})
    if builder is None:
        return claims
    scope = getattr(builder, "scope", None)
    for proposal in getattr(scope, "proposals", []) or []:
        if getattr(proposal, "status", "") in ("rejected", "expired"):
            continue
        for op in getattr(proposal, "ops", []) or []:
            if (not isinstance(op, dict)
                    or str(op.get("op") or "") != "apply_event"):
                continue
            event = op.get("event") or {}
            if (not isinstance(event, dict)
                    or str(event.get("type") or "") != "change_hp"):
                continue
            delta = event.get("delta")
            if (isinstance(delta, bool) or not isinstance(delta, int)
                    or delta >= 0):
                continue
            key = str(event.get("injury_key") or "").strip()
            evidence = str(event.get("evidence") or "").strip()
            if not key and not evidence:
                continue
            if not key:
                key = derive_injury_key(evidence, event.get("cause") or "")
            claims[key] = {
                "round": int(getattr(scope, "round_no", 0) or 0),
                "evidence": evidence,
                "cause": str(event.get("cause") or ""),
                "severity": str(event.get("severity") or ""),
            }
    return claims


def _find_prior_claim(claims: dict[str, dict], key: str,
                      evidence: str) -> tuple[str, dict]:
    """已入账的同一处伤：同 key 优先，其次同 evidence（不同 key 也算重复）。

    返回 `(matched_key, claim)`；无 → `("", {})`。只读。
    """
    rec = claims.get(key)
    if isinstance(rec, dict):
        return key, rec
    target = _evidence_norm(evidence)
    if target:
        for other_key, other in claims.items():
            if (isinstance(other, dict)
                    and _evidence_norm(other.get("evidence")) == target):
                return str(other_key), other
    return "", {}


def _record_injury_claim(state, key: str, claim: dict,
                         source: str = "trunk") -> None:
    """在调用方事务内记录 `injury_key → {round, evidence, cause, severity}`。"""
    state.register_type(INJURY_CLAIMS_TYPE, INJURY_CLAIMS_VERSION,
                        "受伤举证：injury_key → round/evidence")
    state.set_data(INJURY_CLAIMS_TYPE, str(key), dict(claim), source=source)


def _resolve_hp_delta(args: dict) -> tuple[int, str]:
    """从工具参数解析 delta：显式 delta 优先；否则按 severity 映射。

    返回 `(delta, error)`；error 非空表示拒绝（两者都无 / severity 非法）。
    旧调用（只有 delta）逐字不变；severity 只在没有 delta 时生效。
    """
    raw = args.get("delta")
    if raw is not None:
        try:
            return int(raw), ""
        except (TypeError, ValueError):
            return 0, "delta 必须是整数。"
    severity = str(args.get("severity") or "").strip().lower()
    if not severity:
        return 0, ("需要 delta 或 severity（none/minor/moderate/severe/critical）："
                   "受伤请报 severity，治疗/恢复用正数 delta。")
    if severity not in HP_SEVERITY_DELTA:
        return 0, (f"未知 severity：{severity}（可用："
                   "none/minor/moderate/severe/critical）。")
    return HP_SEVERITY_DELTA[severity], ""


# ============================================================
# add_possession 模块级实现（工具入口委托共用同一语义）
# ============================================================
def _first_pc(state):
    """取第一个 PC 实体（读不到/无 PC → None）。"""
    try:
        pcs = [e for e in state.list_entities() if e.get("type") == "pc"]
    except Exception:      # noqa: BLE001 - 只读防呆
        return None
    return pcs[0] if pcs else None


def add_possession(state, args: dict) -> dict:
    """把已登记物品加入玩家物品栏（正常拒绝语义；不在此入专用队列）。

    有 builder 时 PC 物品栏更新只经 ``builder.update_entity``、item 归属只经
    ``builder.set_placement``、证据经 builder（草稿非空时叙事引文 + 程序侧
    system_record）；无 builder（开关 0 / 无作用域）旧直接路径逐字保留。
    可延迟失败（``item_not_registered`` / ``item_not_in_scene``）由
    ``ToolGateway.execute`` 统一记录，轮末由 ``replay_deferred`` 重放一次；
    本函数只返回拒绝结果、零写入。
    """
    builder = tool_proposal.current_builder()
    viewer = builder if builder is not None else state
    pc = _first_pc(viewer)
    if pc is None:
        return {"error": "无玩家角色"}
    # name 单次长度帽——空名/超帽拒（acquire_item 空名拒同款；
    # 超帽取「拒」不截断，拒因带帽值供 AI 自行改正后重试）。
    name = str(args.get("name") or "").strip()
    cap_name = int(TUNABLE.get("trunk", {}).get("possession_name_max_chars", 40))
    if not name or len(name) > cap_name:
        return {"error": f"物品名不合规（需 1-{cap_name} 字）："
                        f"{name[:20]}{'…' if len(name) > 20 else ''}"}
    # 物品栏只存 ID，工具结果给 AI 看的是名字
    # （`inventory.names` 投影）。所有写入只经 `inventory.ensure_owned`（旧路径）
    # 或 builder（提案路径）。
    cap_items = int(TUNABLE.get("trunk", {}).get("possessions_max_items", 30))
    # 物品身份：写前先解析——
    # 同一物品的全名/短名/通名先归一到既有实体/卡面物品；命中即幂等，
    # 歧义即拒（不猜、不合并）。name 帽在解析前保持原样。
    # 解析用已提交 state（只读，不写）；持有/场景读取随 viewer 走读己写视图。
    identity = (item_identity.resolve_item_mention(
                    state, name, round_no=_round_of(state))
                if item_identity.enabled() else None)
    if identity and identity.get("ambiguous"):
        return {"error": "当前有多件相似物品，请说明是哪一件。",
                "status": "rejected", "ambiguous": True,
                "candidates": identity.get("candidates", []),
                "item_identity": identity}
    # 存在前提（2026-12-13）：世界里先有物品，玩家才能获得。
    # 解析已登记 item（称呼归一 + 同名实体查找）；未命中 → 拒、零写入（不建实体）。
    # 本门槛不随 ITEM_IDENTITY_ENABLED 关：开关管「不同称呼归一」，
    # 不管「物品是否有实体」（实体是客观世界法则，开关法不退化客观存在）。
    eid, canonical = _registered_item(viewer, name, identity)
    display = canonical or name
    # 幂等：已持有 → 原样返回，不新增故不受总量帽（栏满时重复添加仍幂等成功）。
    # 语义同前：**已拥有**是事实（含旧档字符串/卡面名字），不因「无实体」改判拒绝。
    owned = bool(eid) and inventory.owns(pc, eid)
    if not owned and identity is not None:
        owned = item_identity.pc_owns(viewer, identity)
    if not owned and not eid and name in inventory.names(viewer, pc):
        owned = True
    if owned:
        return {"possessions": inventory.names(viewer, pc),
                "canonical_name": display,
                "existing": True,
                "note": f"物品栏已有「{display}」（幂等，未新增）。"}
    if not eid:
        # 拒绝指引只指真实存在路径：登记唯一归属后台 entity_scan（从 KP 输出），
        # KP 菜单无登记工具（register 类工具已退役）。依据：分工原则
        # （登记是后台事实，不由玩家输入或隐藏工具凭空建）；AI 判断权保留
        # （拒绝后由 KP 叙事自然出现、后台登记，程序不替它造物）；剃刀（只改
        # 文案，不新增工具、不改校验/写面）。
        return {"error": f"「{name}」尚未在世界中登记，不能直接获得。"
                         f"物品需先由 KP 叙事自然出现（后台会自动登记），"
                         f"再获取。",
                "status": "rejected", "reason": "item_not_registered"}
    # 已登记物品还必须在当前场景或玩家可及来源（玩家/在场 NPC 持有、当前场景
    # 容器/父实体）。依据分工原则（程序只判客观是否：物品在不在当前场景/可及
    # 来源，「怎么拿/拿到后怎么叙事」归 AI）；AI 判断权保留（写入前校验，不预判、
    # 不接管叙事）；有序度（无场景/读失败按不在场景拒绝，不抛给调用方）；
    # 剃刀（复用 placement 与场景指针，不新增表/开关）。口径与 acquire_item 一致。
    scene = _active_scene_pair(viewer)
    if not _item_reachable(viewer, eid, str(pc.get("id") or "").strip(),
                           scene):
        return {"error": f"「{display}」不在当前场景，也不在玩家可及来源，"
                         f"不能获得。请先让这件物品出现在当前场景"
                         f"（或由在场者持有），再调用本工具。",
                "status": "rejected", "reason": "item_not_in_scene"}
    # 物品栏总量帽——栏满后新增拒（fact_sheet 物品行全量注入面
    # + query_pc_profile('all') 全量回传面的膨胀口就此收口）。
    if len(inventory.ids(pc)) >= cap_items:
        return {"error": f"物品栏已满（{cap_items} 件）：「{display}」未加入。"
                         f"请先在叙事中移除不再持有的物品。"}
    pc_id = str(pc.get("id") or "")
    if builder is not None:
        # 提案态：入栏 + 转 holder 归属只进 builder ops（不碰已提交 StateStore）；
        # 同轮后续调用经 builder 读己写看到前序 possessions / placement 提案。
        try:
            found = item_entities.find_item_entity(viewer, display)
            eid = str((found or {}).get("id") or eid)
            fresh_pc = builder.get_entity(pc_id) or pc
            cur_ids = inventory.ids(fresh_pc)
            added = eid not in cur_ids
            if added:
                cur_ids.append(eid)
                builder.update_entity(pc_id,
                                      {"core": {"possessions": cur_ids}})
            _claim_item_owner(state, pc_id, eid, builder=builder)
            # 工具 schema 不改（盲 AI）：真实时序草稿为空时仅程序侧
            # system_record；草稿非空时保留叙事引文作补充证据。
            if builder.draft_text:
                builder.add_evidence(builder.draft_text)
            builder.add_system_record()
        except Exception as exc:      # noqa: BLE001 - 入栏/写归属失败 = 拒绝（不产提案）
            return {"error": f"物品未加入物品栏：「{display}」。",
                    "status": "rejected",
                    "detail": f"{type(exc).__name__}: {str(exc)[:80]}"}
    else:
        # 已登记 → 只加归属：ensure_owned 复用同名实体（created 恒为 False），不造物。
        # 入栏 + 转 holder 归属同一事务：写归属失败 → 整笔回滚（不落半写）。
        try:
            with state.transaction():
                eid, _created, added = inventory.ensure_owned(
                    state, pc, display, brief="玩家获得", source="trunk")
                # 获得即转随身：item 唯一所属=holder，场景坐标按唯一所属清空
                # （与 apply acquire_item 同一语义；归属/坐标只经 placement 唯一写者）。
                _claim_item_owner(state, pc_id, eid)
        except Exception as exc:      # noqa: BLE001 - 入栏/写归属失败 = 拒绝（已回滚）
            return {"error": f"物品未加入物品栏：「{display}」。",
                    "status": "rejected",
                    "detail": f"{type(exc).__name__}: {str(exc)[:80]}"}
    if not added:
        return {"possessions": inventory.names(viewer, pc),
                "canonical_name": display, "existing": True,
                "note": f"物品栏已有「{display}」（幂等，未新增）。"}
    return {"possessions": inventory.names(viewer, pc),
            "canonical_name": display, "entity_id": eid,
            "existing": True,
            "note": f"已加入物品栏（「{display}」已登记）。"}


_DEFAULT_BUILDER = object()


def apply_change_hp(state, args: dict, rules=None, *,
                    builder=_DEFAULT_BUILDER) -> dict:
    """HP 变更共享实现（工具 handler / Phase6 提交 writer 共用同一语义）。

    ``builder`` 缺省取当前提案捕捉器；显式传 None 表示提交阶段直写路径。
    保留：delta/severity 解析、受伤逐字证据、injury_claims 判重、rules.set_hp
    唯一 HP 写者、同事务 outbox、HP变动事件。
    """
    if builder is _DEFAULT_BUILDER:
        builder = getattr(tool_proposal, "current" + chr(95) + "builder")()
    if builder is not None:
        pc = _first_pc(builder)
    else:
        pcs = [e for e in state.list_entities() if e["type"] == "pc"]
        pc = pcs[0] if pcs else None
    if pc is None:
        return {"error": "无玩家角色"}
    cur = int(pc["data"]["core"].get("hp", 0))
    hp_max = int(pc["data"]["core"].get("hp_max", cur))
    delta, _err = _resolve_hp_delta(args)
    if _err:
        return {"error": _err, "status": "rejected",
                "reason": ("missing_delta_or_severity"
                           if args.get("delta") is None
                           and not str(args.get("severity") or "").strip()
                           else "invalid_args")}
    claim = None
    claim_key = ""
    severity_path = args.get("delta") is None
    severity = str(args.get("severity") or "").strip().lower()
    evidence = str(args.get("evidence") or "").strip()
    cause = str(args.get("cause") or "").strip()
    if severity_path or delta < 0:
        if not evidence:
            return {"error": "受伤必须带 evidence：本轮草稿里含"
                             "「新伤害动作 + 可见后果」的完整原句。",
                    "status": "rejected", "reason": "missing_evidence"}
        try:
            from coc.fact_change import current_round_text
            from coc.fact_writeback import quote_is_grounded
            round_text = str(current_round_text() or "")
            if round_text and not quote_is_grounded(evidence, round_text):
                return {"error": "evidence 必须是本轮原文中的原句（逐字引用）。",
                        "status": "rejected",
                        "reason": "evidence_not_in_text"}
        except Exception:      # noqa: BLE001 - 取不到原文按旧行为，不炸工具
            pass
        key = (str(args.get("injury_key") or "").strip()
               or derive_injury_key(evidence, cause))
        prior_key, prior = _find_prior_claim(
            _injury_claims(state, builder), key, evidence)
        if prior_key:
            return {"error": "这处伤已经入账，本轮不重复扣血。",
                    "status": "rejected", "reason": "duplicate_injury",
                    "injury_key": key, "matched_key": prior_key,
                    "matched_round": prior.get("round")}
        if delta < 0:
            round_no = _round_of(state)
            claim = {"round": round_no if round_no is not None else 0,
                     "evidence": evidence, "cause": cause,
                     "severity": severity}
            claim_key = key
    round_no = (builder.scope.round_no if builder is not None
                else _round_of(state))
    event_id = (f"trunk-hp:"
                f"{round_no if round_no is not None else 0}:"
                f"{uuid.uuid4().hex}")
    claim_fields = {}
    if claim is not None:
        claim_fields = {"injury_key": claim_key,
                        "evidence": claim["evidence"]}
        if claim.get("cause"):
            claim_fields["cause"] = claim["cause"]
        if claim.get("severity"):
            claim_fields["severity"] = claim["severity"]
    if builder is not None:
        event = {"type": "change_hp", "delta": delta, "source": "trunk",
                 "event_id": event_id}
        if claim_fields:
            if claim_fields.get("cause"):
                event["cause"] = claim_fields["cause"]
            event["evidence"] = claim_fields["evidence"]
            event["injury_key"] = claim_fields["injury_key"]
            if claim_fields.get("severity"):
                event["severity"] = claim_fields["severity"]
        try:
            builder.apply_event(event, enqueue=True)
            new = max(0, min(hp_max, cur + int(delta)))
            core = ((pc.get("data") or {}).get("core") or {})
            builder.append_event(str(core.get("name") or ""), "自身",
                                 "HP变动",
                                 f"{cur}→{new}（{args.get('reason','')}）")
            if builder.draft_text:
                builder.add_evidence(builder.draft_text)
            builder.add_system_record()
        except Exception as exc:  # noqa: BLE001 - 提案期异常 → error
            return {"error": f"HP 事件应用失败：{type(exc).__name__}: {exc}"}
        return {"hp_before": cur, "hp_after": new, "hp_max": hp_max,
                "hint": "HP归0即昏迷濒死，请据此叙事。"}
    try:
        from coc import hp_change
        applied = hp_change.resource_change(
            state, "hp", delta, source="trunk", event_id=event_id,
            round_no=round_no, rules=rules, enqueue=True,
            **claim_fields)
    except Exception as exc:  # noqa: BLE001 - 写面异常 → error，零回退
        return {"error": f"HP 事件应用失败：{type(exc).__name__}: {exc}"}
    if not applied.get("ok"):
        return {"error": f"HP 事件未应用：{applied.get('reason', '')}",
                "reason": str(applied.get("reason") or ""),
                "event_id": str(applied.get("event_id") or "")}
    entity = state.get_entity(pc["id"]) or pc
    core = ((entity.get("data") or {}).get("core") or {})
    new = int(core.get("hp", cur))
    hp_max = int(core.get("hp_max", hp_max))
    state.append_event(str(core.get("name") or ""), "自身", "HP变动",
                       f"{cur}→{new}（{args.get('reason','')}）")
    return {"hp_before": cur, "hp_after": new, "hp_max": hp_max,
            "hint": "HP归0即昏迷濒死，请据此叙事。"}


def commit_world_hp(state, round_no: int, payload: dict, *, rules=None) -> dict:
    """提交阶段 world.hp writer：只由 commit_round 调一次。

    保留 rules 边界（生产不得走 test-only 直写）；复用 apply_change_hp 的
    证据/判重/事件提交。
    """
    if rules is None:
        return {"applied": False, "ok": False, "reason": "no_rules"}
    p = payload if isinstance(payload, dict) else {}
    args = {k: p.get(k) for k in (
        "delta", "severity", "evidence", "injury_key", "cause", "reason")
        if p.get(k) is not None}
    res = apply_change_hp(state, args, rules=rules, builder=None)
    out = dict(res)
    out["applied"] = bool(out.get("hp_after") is not None
                          and not out.get("error"))
    return out


def _route_world_hp(proposal, *, state=None, round_no: int = 0,
                    scope=None, kp_text: str = "", bus=None, **_kwargs) -> dict:
    """Router world.hp handler：只登记提案（零状态写入）。"""
    if not isinstance(proposal, _er.EventProposal):
        return {"proposed": False, "reason": "not_proposal"}
    source = getattr(proposal, "source", None)
    if (str(getattr(source, "source_kind", "") or "") != "kp_output"
            or str(getattr(source, "authority", "") or "") != "fact_proposal"):
        return {"proposed": False, "reason": "authority_denied"}
    if scope is None:
        return {"proposed": False, "reason": "no_scope"}
    r = int(round_no or getattr(scope, "round_no", 0) or 0)
    payload = dict(proposal.payload) if isinstance(proposal.payload, dict) else {}
    # 同轮已有 world.hp 提案/事实 → 幂等，不再产第二条（HP 单轮一条）。
    try:
        for p in (getattr(scope, "proposals", ()) or ()):
            if (str(getattr(p, "event_type", "") or "")
                    == _er.WORLD_HP_EVENT_TYPE
                    and int(getattr(p, "round_no", 0) or 0) == r
                    and str(getattr(p, "status", "") or "")
                    in tool_proposal.OPEN_PROPOSAL_STATUSES):
                return {"proposed": False, "reason": "already_proposed",
                        "idempotent": True}
    except Exception:      # noqa: BLE001
        pass
    args = {"round": r, "payload": payload, "quote": proposal.quote}
    key = tool_proposal.idempotency_key(
        session_id=str(getattr(scope, "session_id", "") or ""),
        round_no=r, call_seq=0, tool=_er.WORLD_HP_EVENT_TYPE, args=args)
    builder = tool_proposal.ProposalBuilder(
        scope, tool=_er.WORLD_HP_EVENT_TYPE, intent_id=f"hp:{r}",
        args=args, writer="engine", call_seq=0,
        draft_text=str(kp_text or ""), idempotency_key_value=key,
        source_kind="kp_output", authority="fact_proposal",
        merge_key=(r, "hp", "pc"), event_type=_er.WORLD_HP_EVENT_TYPE)
    builder.add_evidence(proposal.quote)
    builder.apply_world_hp(payload)
    prop = builder.build()
    scope.add_proposal(prop)
    return {"proposed": True, "proposal_id": prop.proposal_id,
            "reason": "proposed", "event_type": _er.WORLD_HP_EVENT_TYPE,
            "payload": payload}


def _ensure_world_hp_registered() -> None:
    _er.register_handler(
        _er.WORLD_HP_EVENT_TYPE, _route_world_hp,
        requires_fact_authority=True)


_ensure_world_hp_registered()


async def extract_hp_event(state, round_no: int, *, kp_text: str = "",
                           llm=None, bus=None, scope=None,
                           session_id: str = "") -> dict:
    """KP 输出后抽取 world.hp（只登记提案，提交前零写）。"""
    r = int(round_no or 0)
    kp = str(kp_text or "").strip()
    report = {
        "round": r, "event_type": _er.WORLD_HP_EVENT_TYPE, "triggered": False,
        "source": {}, "extraction": {}, "json_ok": False, "schema_ok": False,
        "quote_ok": False, "parse_error": "", "error": "",
        "proposal": None, "route": {}, "write": {}, "llm_calls": 0,
        "skipped": "",
    }
    if state is None or r <= 0 or not kp:
        report["skipped"] = "no_state_or_round" if not kp else "empty_kp"
        return report
    if llm is None:
        report["skipped"] = "no_llm"
        report["error"] = "no_llm"
        return report
    source = _er.Source.kp_output(
        position="kp_narrative", round=r,
        session=str(session_id or getattr(state, "session_id", "") or ""),
        quote=kp,
        provenance={"module": "trunk", "schema": _er.WORLD_HP_EVENT_TYPE,
                    "pipeline": "extract_route", "round": r})
    report["source"] = source.to_dict()
    try:
        result = await _er.extract_events(
            llm, source, _er.WORLD_HP_EVENT_TYPE,
            context={"narrative": kp, "kp_text": kp}, timeout=30.0,
            temperature=0.0, max_tokens=256)
    except Exception as e:      # noqa: BLE001
        report["error"] = f"extract_exception:{type(e).__name__}: {e}"
        return report
    report.update({
        "json_ok": bool(result.json_ok), "schema_ok": bool(result.ok),
        "quote_ok": bool(result.quote_ok),
        "parse_error": str(result.parse_error or ""),
        "llm_calls": int(result.llm_calls or 0),
    })
    if result.error:
        report["error"] = str(result.error)
    report["extraction"] = {
        "kernel": "engine.extract_route",
        "event_type": _er.WORLD_HP_EVENT_TYPE,
        "source_kind": source.source_kind, "authority": source.authority,
        "proposals": len(result.proposals),
        "llm_calls": int(result.llm_calls or 0),
    }
    proposal = next((p for p in (result.proposals or [])
                     if isinstance(p, _er.EventProposal)), None)
    if proposal is None:
        report["write"] = {"proposed": False,
                           "reason": str(result.parse_error or result.error
                                         or "no_proposal")}
        return report
    report["triggered"] = True
    report["proposal"] = proposal.to_dict()
    try:
        routed = _er.dispatch(
            proposal, state=state, round_no=r, scope=scope, kp_text=kp,
            bus=bus, report=report)
    except Exception as e:      # noqa: BLE001
        report["error"] = f"route_exception:{type(e).__name__}: {e}"
        return report
    report["route"] = {"ok": bool(routed.ok),
                       "event_type": str(routed.event_type or ""),
                       "reason": str(routed.reason or "")}
    report["write"] = (routed.result if isinstance(routed.result, dict)
                       else {"proposed": False, "reason": "handler_no_result"})
    return report


def register_trunk_tools(gateway, state, rules) -> None:
    """向 gateway 注册 COC 三 trunk 工具（调用一次，幂等由 gateway 重名拒注册保证）。"""

    def _pc():
        pcs = [e for e in state.list_entities() if e["type"] == "pc"]
        return pcs[0] if pcs else None

    def change_hp(args: dict) -> dict:
        builder = tool_proposal.current_builder()
        if builder is not None:
            pc = _first_pc(builder)
        else:
            pcs = [e for e in state.list_entities() if e["type"] == "pc"]
            pc = pcs[0] if pcs else None
        if pc is None:
            return {"error": "无玩家角色"}
        cur = int(pc["data"]["core"].get("hp", 0))
        hp_max = int(pc["data"]["core"].get("hp_max", cur))
        delta, _err = _resolve_hp_delta(args)
        if _err:
            # 两者都无 / severity 非法：拒绝且零写入（不猜默认伤害）。
            return {"error": _err, "status": "rejected",
                    "reason": ("missing_delta_or_severity"
                               if args.get("delta") is None
                               and not str(args.get("severity") or "").strip()
                               else "invalid_args")}
        # ---- 受伤举证：负 delta（severity 映射或显式负数）必须举证 + 验重 ----
        # 正 delta（治疗/恢复）不要求 evidence/claim；delta=0（severity=none）不是
        # 新伤、不落 claim，但 severity 路径仍按旧口径要求 evidence。
        claim = None
        claim_key = ""
        severity_path = args.get("delta") is None
        severity = str(args.get("severity") or "").strip().lower()
        evidence = str(args.get("evidence") or "").strip()
        cause = str(args.get("cause") or "").strip()
        if severity_path or delta < 0:
            if not evidence:
                # 缺证据 → 拒绝且零写入（不扣血、不写事件、不落 claim）。
                return {"error": "受伤必须带 evidence：本轮草稿里含"
                                 "「新伤害动作 + 可见后果」的完整原句。",
                        "status": "rejected", "reason": "missing_evidence"}
            # 本轮原文可读时，evidence 必须是原文子串（与事实写回同口径：空白归一后
            # 逐字比对）；不在原文 → 拒绝、零写入。取不到原文（空/读失败）→ 旧行为。
            # 依据：分工原则（程序只判「证据在不在原文」，不判伤情合理性）；AI 判断权
            # 保留（拒后由 AI 改写引文，不替它编证据）；剃刀（复用 current_round_text
            # 与 quote_is_grounded，不新增表/开关/模块）。
            try:
                from coc.fact_change import current_round_text
                from coc.fact_writeback import quote_is_grounded
                round_text = str(current_round_text() or "")
                if round_text and not quote_is_grounded(evidence, round_text):
                    return {"error": "evidence 必须是本轮原文中的原句（逐字引用）。",
                            "status": "rejected", "reason": "evidence_not_in_text"}
            except Exception:      # noqa: BLE001 - 取不到原文按旧行为，不炸工具
                pass
            key = (str(args.get("injury_key") or "").strip()
                   or derive_injury_key(evidence, cause))
            prior_key, prior = _find_prior_claim(
                _injury_claims(state, builder), key, evidence)
            if prior_key:
                # 同一处伤只扣一次：同 key 或同 evidence（换 key 也不放过）。
                # 零写入：不扣血、不写事件、不落 claim（判重只读快照）。
                return {"error": "这处伤已经入账，本轮不重复扣血。",
                        "status": "rejected", "reason": "duplicate_injury",
                        "injury_key": key, "matched_key": prior_key,
                        "matched_round": prior.get("round")}
            if delta < 0:
                # 只有真正扣血才记 claim；severity=none 不是新伤（无 claim）。
                round_no = _round_of(state)
                claim = {"round": round_no if round_no is not None else 0,
                         "evidence": evidence, "cause": cause,
                         "severity": severity}
                claim_key = key
        # 每次调用生成唯一 event_id：同轮两次 -3 是两件事，不得按事件内容去重。
        round_no = (builder.scope.round_no if builder is not None
                    else _round_of(state))
        event_id = (f"trunk-hp:"
                    f"{round_no if round_no is not None else 0}:"
                    f"{uuid.uuid4().hex}")
        # 事件字段：只有 claim 才带 injury_key/evidence/cause/severity；
        # 正 delta/治疗不带举证字段。
        claim_fields = {}
        if claim is not None:
            claim_fields = {"injury_key": claim_key,
                            "evidence": claim["evidence"]}
            if claim.get("cause"):
                claim_fields["cause"] = claim["cause"]
            if claim.get("severity"):
                claim_fields["severity"] = claim["severity"]
        if builder is not None:
            # 提案态（两阶段）：PC/HP 读取经 builder 读己写；change_hp 事件、
            # HP变动事件只进 builder ops（不碰已提交 StateStore）；提交时
            # event_apply 经 rules.set_hp 落 HP、同事务落 claim/outbox；
            # 证据：草稿非空追加叙事引文 + 始终追加 system_record。
            event = {"type": "change_hp", "delta": delta, "source": "trunk",
                     "event_id": event_id}
            if claim_fields:
                if claim_fields.get("cause"):
                    event["cause"] = claim_fields["cause"]
                event["evidence"] = claim_fields["evidence"]
                event["injury_key"] = claim_fields["injury_key"]
                if claim_fields.get("severity"):
                    event["severity"] = claim_fields["severity"]
            try:
                builder.apply_event(event, enqueue=True)
                new = max(0, min(hp_max, cur + int(delta)))
                core = ((pc.get("data") or {}).get("core") or {})
                builder.append_event(str(core.get("name") or ""), "自身",
                                     "HP变动",
                                     f"{cur}→{new}（{args.get('reason','')}）")
                if builder.draft_text:
                    builder.add_evidence(builder.draft_text)
                builder.add_system_record()
            except Exception as exc:  # noqa: BLE001 - 提案期异常 → error
                return {"error": f"HP 事件应用失败：{type(exc).__name__}: {exc}"}
            return {"hp_before": cur, "hp_after": new, "hp_max": hp_max,
                    "hint": "HP归0即昏迷濒死，请据此叙事。"}
        # 唯一写路径（无 builder 旧路径）：只组装 change_hp 事件并交统一入口
        # resource_change(resource="hp")（内部再调 event_apply.apply_event）；
        # HP 唯一写者仍是 rules.set_hp；apply 失败 → error，**无旧直写可回退**
        # （fail-closed，不开旁路）。
        try:
            from coc import hp_change
            # enqueue=True：同一 apply 事务内写 outbox（状态/标记/入队同成同回滚）；
            # 工具只入队不投递，worker 由调用方按需 drain（不接 game_loop）。
            applied = hp_change.resource_change(
                state, "hp", delta, source="trunk", event_id=event_id,
                round_no=round_no, rules=rules, enqueue=True,
                **claim_fields)
        except Exception as exc:      # noqa: BLE001 - 写面异常 → error，零回退
            return {"error": f"HP 事件应用失败：{type(exc).__name__}: {exc}"}
        if not applied.get("ok"):
            return {"error": f"HP 事件未应用：{applied.get('reason', '')}",
                    "reason": str(applied.get("reason") or ""),
                    "event_id": str(applied.get("event_id") or "")}
        # 成功：回读 apply 后的 HP；世界事件按旧口径补记（叙事流不变）。
        entity = state.get_entity(pc["id"]) or pc
        core = ((entity.get("data") or {}).get("core") or {})
        new = int(core.get("hp", cur))
        hp_max = int(core.get("hp_max", hp_max))
        state.append_event(str(core.get("name") or ""), "自身", "HP变动",
                           f"{cur}→{new}（{args.get('reason','')}）")
        # 负 delta 的 claim 已由 apply 在同一事务里写（不在提交后另开事务补记）。
        return {"hp_before": cur, "hp_after": new, "hp_max": hp_max,
                "hint": "HP归0即昏迷濒死，请据此叙事。"}

    def add_possession_tool(args: dict) -> dict:
        """工具入口：委托模块级 add_possession（同一实现/同一拒绝语义）。"""
        return add_possession(state, args)

    gateway.register_tool(
        "trunk__change_hp",
        "增减玩家角色 HP。受伤只报 severity（none/minor/moderate/severe/critical）+ "
        "evidence（本轮证据原句），由程序映射；负 delta 也必须带 evidence，"
        "治疗/恢复用正数 delta（不要求 evidence）。",
        {"type": "object",
         "properties": {
             "delta": {"type": "integer",
                       "description": "仅治疗/恢复用的正数；受伤请用 severity。"},
             "severity": {"type": "string",
                          "enum": ["none", "minor", "moderate", "severe", "critical"],
                          "description": "受伤严重度：none=无伤 / minor=轻伤 / "
                                         "moderate=中度 / severe=重伤 / critical=濒危重创；"
                                         "程序映射 0/-1/-2/-3/-4。"},
             "evidence": {"type": "string",
                          "description": "本轮草稿里逐字引用的证据原句（须同时含"
                                         "「新伤害动作 + 可见后果」）；severity 与"
                                         "负 delta 路径必填，正 delta（治疗）不需要。"
                                         "同一处伤跨轮请引用同一句。"},
             "injury_key": {"type": "string",
                            "description": "这次受伤的稳定短键（同一处伤跨轮复用同键）；"
                                           "缺省由 evidence+cause 计算。"},
             "cause": {"type": "string",
                       "enum": ["attack", "environment", "self", "heal", "other"],
                       "description": "变更来源：负向只用 attack=被攻击／"
                                      "environment=坠落爆炸撞击等环境／self=自伤；"
                                      "正向用 heal=治疗/恢复；其它用 other。"},
             "reason": {"type": "string"},
         }},
        change_hp, source="trunk")
    gateway.register_tool(
        "trunk__add_possession", "把物品加入玩家角色物品栏。",
        {"type": "object", "required": ["name"],
         "properties": {
             "name": {"type": "string"},
             # 叙事依据：对账轮要求每个写调用带 reason，且 reason 必须是
             # 本轮草稿里的原句/短语（程序做规范化子串校验，匹配不上丢弃该调用）。
             # 只补**可选**属性，必填仍只有 name——主轮工具调用/旧调用不受影响。
             "reason": {"type": "string",
                        "description": "为什么加入：必须逐字引用草稿中说明这件物品已到手的"
                                       "原句/短语（如「我把钥匙揣进兜里」）。"},
         }},
        add_possession_tool, source="trunk")
    # AIPrimitives 的 write_mode 形参，声明 write_mode="proposal" 走
    # set_tool_write_mode；开关 0 时声明不生效，旧直接路径逐字保留。
    # query_pc_profile / read_context 只读，不改。
    # 旧测试的极简假网关可能没有该声明口：无访问口时不声明（走旧直接路径）。
    if hasattr(gateway, "set_tool_write_mode"):
        gateway.set_tool_write_mode("trunk__add_possession", "proposal")
        gateway.set_tool_write_mode("trunk__change_hp", "proposal")

    def query_pc_profile(args: dict) -> dict:
        """按需查玩家背景（bg 移出 static 层后 AI 的唯一背景来源）。"""
        pc = _pc()
        if pc is None:
            return {"error": "无玩家角色"}
        c = pc["data"]["core"]
        field = str(args.get("field", "bg"))
        if field == "bg":
            bg = str(c.get("bg", "") or "")
            return {"bg": bg} if bg else {"bg": "", "note": "玩家未填写背景。"}
        if field == "all":
            return {"name": c.get("name"), "age": c.get("age"), "gender": c.get("gender"),
                    "hp": c.get("hp"), "hp_max": c.get("hp_max"), "san": c.get("san"),
                    "san_max": c.get("san_max"), "status": c.get("status"),
                    "traits": list(c.get("traits", [])),
                    # 物品栏 ID：AI 面只给名字（ID 是内部引用，不进提示词）
                    "possessions": inventory.names(state, pc),
                    "bg": str(c.get("bg", "") or "")}
        return {"error": f"未知 field：{field}（可用：bg / all）"}

    gateway.register_tool(
        "gen__query_pc_profile",
        "查询玩家角色卡的背景全文（性格/身份背景/过往经历三段合成）或完整档案。"
        "静态上下文只带角色数值，需要引用玩家背景细节时调用。",
        {"type": "object",
         "properties": {"field": {"type": "string", "enum": ["bg", "all"],
                                  "description": "bg=背景全文（默认）；all=完整角色卡"}},
         "required": []},
        query_pc_profile, source="trunk")

    # 依据宪法「分工原则 / AI 判断权保留」：只把已登记状态原样交还，不产叙事、不写状态；
    # 「剃刀原理」：不新建档案库，只把既有 query 处理器按 channel 聚成一个只读入口；
    # 「开关法」：模块工具各自的开关门禁经 gateway.execute 原样生效（禁用即回工具失效）。
    # gen__query_state（四状态模式 + 五通道同源入口），旧 gen__read_context 退出菜单。
    _READ_CONTEXT_CHANNELS = _round_blueprint.READ_CONTEXT_CHANNELS
    # 册子索引的短描述（10-20 字）；把既有 query 取数面按 channel 摆成菜单。
    _READ_CONTEXT_DESCRIPTIONS = {
        "pc_profile": "玩家角色卡背景与完整档案",
        "foundation": "模组册与世界底座设定",
        "content": "已登记内容档案与线索",
        "npc_location": "NPC 位置与人物册记录",
        "history": "历史旧事与既有记录原文",
    }
    # 状态四模式短描述（10-20 字）——与蓝图同源，只读投影。
    _QUERY_STATE_DESCRIPTIONS = {
        **_READ_CONTEXT_DESCRIPTIONS,
        "holding": "玩家当前随身持有物品",
        "placement": "实体所在位置与归属坐标",
        "entity": "已登记实体身份与摘要",
        "condition": "玩家当前状态条件标记",
    }
    # query_state 允许的只读参数（白名单）；写型/未知参数一律拒绝，不写状态。
    _QUERY_STATE_ALLOWED_KEYS = frozenset({
        "mode", "channel", "ref", "kind", "key", "field", "keyword",
        "entity_id", "npc_id", "name", "question", "entity", "id",
    })
    _QUERY_STATE_UNKNOWN = "query_state 只读：写型/未知参数或模式一律拒绝。"

    def _history_read_context(question: str, entity: str = "") -> dict:
        """history 通道：复用 recall_contract 只读取数面（与旧 query_his 同口径）。

        gen__query_his 只在 KP_READONLY=1 时注册；缺省参数下旧工具未注册，
        故此处直接调 coc.recall_contract 的既有只读函数——不改其他文件、
        不恢复旧 query、不写任何状态。
        """
        q = str(question or "").strip()
        if not q:
            return {"error": "question 不能为空。"}
        ent = str(entity or "").strip()
        eid = ""
        if ent:
            hit = state.get_entity(ent)
            if hit is None:
                hit = state.find_entity_by_name(ent)
            if hit is None:
                return {"records": [], "history": [], "count": 0,
                        "note": f"没有找到「{ent}」的对象；可按问题关键词直接问。"}
            eid = hit["id"]
        from coc import recall_contract as _rc  # 惰性：只读取数面
        round_now = state.get_round()
        records: list[str] = []
        try:
            ids = [eid] if eid else _rc.collect_entities(state, q)
            if ids:
                records = _rc.collect_record_lines(
                    state, ids, limit=_rc.MAX_LINES, question=q)
            elif _rc.mentions_past(q):
                records = _rc.keyword_fallback_lines(
                    state, q, _rc.FALLBACK_LINES)
        except Exception as e:  # noqa: BLE001 - 只读防呆：取不到就是没有，不炸工具
            return {"records": [], "history": [], "count": 0,
                    "note": f"这次没能取到记录（{type(e).__name__}）；照常叙事即可。"}
        try:
            history = _rc.history_fragment_lines(
                state, q, round_now, _rc.HISTORY_MAX_FRAGS)
        except Exception:  # noqa: BLE001 - 只读防呆
            history = []
        total = len(records) + len(history)
        return {"records": records, "history": history, "count": total,
                "note": ("以上是已有的记录与旧事原文；按它叙事，不要补写新的设定。"
                         if total else "没有找到相关记录；可以用角色口吻带过，不要编。")}

    async def read_context(args: dict) -> dict:
        """只读上下文通道：无 channel → 册子索引，有 channel → 既有 query 处理器；不写状态。

        缺目标/查询词时返回 needs_target / needs_query，不调 handler、不返回数据。
        依据宪法「分工原则 / AI 判断权保留」：缺参数由 AI 自己补，程序不替它猜
        要查谁/查什么，也不把全量档案倒进上下文；「有序度」：没有就明说，
        不抛异常、不静默给全量。
        """
        channel = str(args.get("channel") or "").strip()
        if not channel:
            return {"index": [{"channel": c,
                               "description": _READ_CONTEXT_DESCRIPTIONS[c]}
                              for c in _READ_CONTEXT_CHANNELS]}
        if channel not in _READ_CONTEXT_CHANNELS:
            return {"error": f"未知 channel：{channel}（可用："
                             f"{' / '.join(_READ_CONTEXT_CHANNELS)}）"}
        key = str(args.get("key") or "").strip()
        field = str(args.get("field") or "").strip()

        if channel == "pc_profile":
            qfield = field or (key if key in ("bg", "all") else "") or "bg"
            return query_pc_profile({"field": qfield})

        if channel == "foundation":
            kw = str(args.get("keyword") or "").strip() or key or field
            if not kw:
                return {"needs_query": True,
                        "note": "请提供 keyword 再查模组册/世界底座。"}
            if not gateway.has_tool("gen__query_foundation"):
                return {"error": "foundation 查询处理器未注册。"}
            return await gateway.execute("gen__query_foundation",
                                         {"keyword": kw})

        if channel == "content":
            kw = str(args.get("keyword") or "").strip()
            eid = str(args.get("entity_id") or "").strip()
            if not kw:
                kw = key or (field if field not in ("", "all") else "")
            if not kw and not eid:
                return {"needs_query": True,
                        "note": "请提供 keyword 或 entity_id 再查内容档案。"}
            if not gateway.has_tool("gen__query_content"):
                return {"error": "content 查询处理器未注册。"}
            params: dict = {}
            if kw:
                params["keyword"] = kw
            if eid:
                params["entity_id"] = eid
            return await gateway.execute("gen__query_content", params)

        if channel == "npc_location":
            nid = str(args.get("npc_id") or "").strip()
            name = str(args.get("name") or "").strip()
            target = key or field
            if not nid and not name and target:
                if field == "npc_id":
                    nid = target
                else:
                    name = target
            if not nid and not name:
                return {"needs_target": True,
                        "note": "请提供 npc_id 或 name 再查 NPC 位置。"}
            if not gateway.has_tool("gen__query_npc_location"):
                return {"error": "npc_location 查询处理器未注册。"}
            params = {}
            if nid:
                params["npc_id"] = nid
            if name:
                params["name"] = name
            return await gateway.execute("gen__query_npc_location", params)

        # history：gen__query_his 存在时直调旧处理器；缺省未注册时走上面的
        # recall_contract 同口径只读取数面。无 question → needs_query。
        q = str(args.get("question") or "").strip() or key or field
        ent = str(args.get("entity") or "").strip()
        if not ent and key and field and field not in ("all",):
            ent = field
        if not q:
            return {"needs_query": True,
                    "note": "请提供 question 再查历史旧事。"}
        if gateway.has_tool("gen__query_his"):
            his_args = {"question": q}
            if ent:
                his_args["entity"] = ent
            return await gateway.execute("gen__query_his", his_args)
        return _history_read_context(q, ent)

    gateway.register_tool(
        "gen__read_context",
        "按需只读查询上下文（六册不是六个工具，改由一个读通道按 channel 取）："
        "不传 channel 先返回册子索引+短描述，再按 channel 查具体册："
        "pc_profile=角色卡背景/完整档案；foundation=模组册/世界底座；"
        "content=内容档案；npc_location=NPC位置/人物册；history=历史旧事。"
        "key/field 可选（按 channel 解释）。只读，不写状态。",
        {"type": "object", "required": [],
         "properties": {
             "channel": {"type": "string",
                         "enum": list(_READ_CONTEXT_CHANNELS),
                         "description": "读哪个通道；不传则返回册子索引"},
             "key": {"type": "string",
                     "description": "可选：关键词/实体名/问题（按 channel 解释）"},
             "field": {"type": "string",
                       "description": "可选：字段/过滤（pc_profile: bg/all；"
                                      "history: 实体名；npc_location: npc_id 时按 ID 查）"},
         }},
        read_context, source="trunk")

    # 依据：M2 第七节（唯一只读 callback：holding/placement/entity/condition；
    # 参数模式 resolve_reference 不另起工具；返回必须是蓝图字段子集；写型 ops
    # 必须拒绝）。实现策略 A：保留 read_context 五通道实现，收成同一入口，
    # 再补四状态模式（直接读 engine.round_blueprint 同源投影，只读、不写 state）。
    async def query_state(args: dict) -> dict:
        """统一只读查询：四状态模式 + 五册子通道；不写 state、不调 LLM。"""
        raw = args if isinstance(args, dict) else {}
        extra = sorted(k for k in raw if k not in _QUERY_STATE_ALLOWED_KEYS)
        if extra:
            return {"error": f"query_state 只读，拒绝写型/未知参数："
                             f"{'、'.join(extra)}",
                    "status": "rejected", "reason": "read_only",
                    "params": extra, "note": _QUERY_STATE_UNKNOWN}
        mode = str(raw.get("mode") or raw.get("channel") or "").strip()
        if not mode:
            return {
                "index": [
                    {"mode": m,
                     "description": _QUERY_STATE_DESCRIPTIONS.get(m, "")}
                    for m in _round_blueprint.QUERY_STATE_MODES
                ],
                "note": "按 mode 查询；只读，不写状态。",
            }
        if mode == "holding":
            return _round_blueprint.project_holding(state)
        if mode == "condition":
            return _round_blueprint.project_condition(state)
        if mode in ("placement", "entity"):
            ref = str(raw.get("ref") or raw.get("name")
                      or raw.get("entity_id") or raw.get("key")
                      or raw.get("id") or "").strip()
            kind = str(raw.get("kind") or "").strip()
            if mode == "placement":
                return _round_blueprint.project_placement(state, ref, kind)
            return _round_blueprint.project_entity(state, ref, kind)
        if mode in _READ_CONTEXT_CHANNELS:
            chan_args = {k: v for k, v in raw.items() if k != "mode"}
            chan_args["channel"] = mode
            return await read_context(chan_args)
        return {"error": f"未知 mode：{mode}（可用："
                         f"{' / '.join(_round_blueprint.QUERY_STATE_MODES)}）",
                "status": "rejected", "reason": "unknown_mode",
                "read_only": True, "note": _QUERY_STATE_UNKNOWN}

    gateway.register_tool(
        "gen__query_state",
        "唯一只读查询入口（不写状态）：mode=holding 查玩家随身持有；"
        "placement 查实体位置与归属（传 ref/kind）；entity 查实体摘要"
        "（传 ref/kind）；condition 查玩家条件；也可查册子通道 "
        "pc_profile / foundation / content / npc_location / history。"
        "不传 mode 返回索引。只读；写型参数或未知模式会被拒绝。",
        {"type": "object", "required": [],
         "properties": {
             "mode": {"type": "string",
                      "enum": list(_round_blueprint.QUERY_STATE_MODES),
                      "description": "查询模式；不传返回索引"},
             "ref": {"type": "string",
                     "description": "实体 ID 或精确名称（placement/entity）"},
             "kind": {"type": "string",
                      "enum": ["person", "pc", "npc", "item", "place", "any"],
                      "description": "实体类型过滤（placement/entity，可选）"},
             "key": {"type": "string",
                     "description": "可选：关键词/实体名/问题（按 mode 解释）"},
             "field": {"type": "string",
                       "description": "可选：字段/过滤（pc_profile: bg/all；"
                                      "history: 实体名；npc_location: npc_id 时按 ID 查）"},
             "keyword": {"type": "string",
                         "description": "关键词（foundation/content）"},
             "entity_id": {"type": "string",
                           "description": "实体 ID（content）"},
             "npc_id": {"type": "string",
                        "description": "NPC 实体 ID（npc_location）"},
             "name": {"type": "string",
                      "description": "NPC 名称（npc_location）"},
             "question": {"type": "string",
                          "description": "问题（history）"},
             "entity": {"type": "string",
                        "description": "限定对象名或 ID（history）"},
         }},
        query_state, source="trunk")
