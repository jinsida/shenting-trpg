"""
深庭 COC 引擎 - 服务入口
============================
运行：python main.py  →  浏览器打开 http://127.0.0.1:8000
架构：FastAPI + SSE 流式推送；前端为静态页面（无需构建步骤）
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from pydantic import BaseModel

import sys, os
import config  # noqa: E402
from coc import kp_pool  # noqa: E402  （KP 身份池读取，纯函数；COC 入口直连 COC 包）
from coc import strict_commit  # noqa: E402  （T1.4a 可见告警：只读对账记录常量；不改其逻辑）
from engine import consent_store  # noqa: E402  （协议与数据授权单点）
from engine import daily_limit  # noqa: E402  （删除邀请码，改服务端每日限流）
from engine.game_loop import Engine  # noqa: E402
from engine.errors import BackgroundIntegrationError  # noqa: E402  （背景源整合：开局失败提示用户通道，窄捕获）
from engine.errors import SessionError  # noqa: E402  （未知档 404/400 面）
from engine.llm_client import LLMClient, mock_enabled  # noqa: E402
from coc import coc_mock  # noqa: E402  （COC Mock 剧本——lifespan 装配注入；COC 入口直连 COC 包）
from coc import content_sampling  # noqa: E402  （content 采样策略——lifespan 装配注入；COC 入口直连 COC 包）
from coc import entity_model  # noqa: E402  （实体只读 API：快照 → 身份/条目/卡纯函数）
from coc import inventory  # noqa: E402  （物品栏 ID：存档详情/UI 只读面 ID→名字投影）
from coc.module_registry import MODULE_CLASSES  # noqa: E402  （26 类注册表单源移入 coc/——同对象判据见 coc/module_registry.py 头注）
from coc.assembly import build_coc_engine  # noqa: E402  （COC 整机工厂——lifespan 装配显式化；Engine import 供类型注解）

engine: Engine | None = None              # 缺省实例引擎（= engines["default"]·旧路由兼容层——多实例前行为等价）
engines: dict[str, Engine] = {}           # M2 实例注册表运行态：instance_id → Engine（lifespan 循环构造填充）


# ============================================================
# M2 实例注册表辅助（多实例挂载设计报告 §三 前置①）
#   · _instance_saves_dir —— 实例 → saves 路径路由（M1 通道之上的注册表接线）
#   · _instance_persona_text —— 实例级 KP 身份（kp_pool 池内名优先，否则文件路径）
#   · _default_engine —— 旧路由（无实例标识）引擎单点：default 实例兜底
#   · _resolve_engine —— /api/i/{id} 路由引擎单点：未知实例 404
# 缺省注册表 {"default": {}} 下：_default_engine() 与 M2 前全局 engine 逐字等价
# （零回归通道）；实例标识缺省 = 单实例兜底（向后兼容硬要求）。
# ============================================================
def _instance_saves_dir(iid: str, icfg: dict | None) -> str | None:
    """实例 → saves 路径：显式 saves_root 优先；default 实例 = None（→全局
    缺省 config.SAVES_DIR·存量档零搬家）；其余实例 = saves/<instance_id>/
    子目录约定见 config/实例配置。"""
    root = (icfg or {}).get("saves_root")
    if root:
        return root
    if iid == "default":
        return None
    return os.path.join(config.SAVES_DIR, iid)


def _instance_persona_text(persona: str) -> str:
    """实例级 KP 身份文本：kp_pool 池内名优先（与 /api/kp/apply 同源机制），
    否则按提示词文件路径读取；均失败快速抛出（启动即报错不静默回退——
    注册表声明形错配属部署错误，与沙盒配置快速失败同纪律）。"""
    text = kp_pool.read_pool_text(persona)
    if text is not None:
        return text
    with open(persona, "r", encoding="utf-8") as f:
        return f.read()


def _default_engine() -> Engine:
    """旧路由（无实例标识）引擎单点：实例标识缺省 = default 实例兜底。
    注册表无 default（纯多实例部署形态）→ 503 干净拒绝（不走不明池）。"""
    if engine is None:
        raise HTTPException(503, "默认实例未配置（config.INSTANCES 无 default）——"
                                 "旧路由不可用，请走 /api/i/<instance_id>/ 路由")
    return engine


def _resolve_engine(instance_id: str) -> Engine:
    """/api/i/{instance_id}/ 路由引擎单点：注册表命中返回该实例引擎；
    未知实例 404（含 default——注册表没配就是没有）。"""
    _eng = engines.get(instance_id)
    if _eng is None:
        raise HTTPException(404, f"实例不存在: {instance_id}")
    return _eng


# ============================================================
# M3 实例级锁（多实例挂载设计报告 §五 前置③ · 缺口②本体）
#   InstanceRuntime —— 引擎 + 实例级锁的运行时包装（一实例一锁）
#   runtimes —— M3 运行态注册表：instance_id → InstanceRuntime（lifespan 填充）
#   _default_runtime / _resolve_runtime —— 旧路由/实例路由的锁单点
#     （与 _default_engine/_resolve_engine 同语义·503/404 同步）
# 锁定对象＝该实例全部轮事务三段（缺口②形态）：
#   load（含 state.restore 整档替换）→ 全程改内存（引擎级单例）→ save 落盘。
# 锁位＝web 调用侧（process_round 消费循环外包 async with·engine/ L0 零改）；
# SSE 懒消费驱动 process_round 逐段执行，故锁必须包住整个消费循环而非仅调用入口。
# 粒度＝实例级而非会话级（typed_data 引擎级共享·会话级锁锁不住跨会话 state 写）。
# 单人场景锁空转零感知；多人场景正确性优先（吞吐串行＝产品语义
# 「同一时间只服务一个会话」）。锁内无第二锁
# （单锁无嵌套·死锁预查清）；LLM 调用在锁内 await 属预期（长 IO 排队同上定性）；
# 异常/客户端断流时 async with 保证锁释放（无泄漏）。
# ============================================================
class InstanceRuntime:
    """实例运行时：Engine + asyncio.Lock。"""

    __slots__ = ("engine", "lock")

    def __init__(self, engine: Engine):
        self.engine = engine
        self.lock = asyncio.Lock()


runtimes: dict[str, InstanceRuntime] = {}  # M3 运行态：instance_id → 运行时（lifespan 循环构造填充）


def _default_runtime() -> InstanceRuntime:
    """旧路由锁单点：default 实例兜底（与 _default_engine 同语义）。
    注册表无 default → 503 干净拒绝（锁与引擎同命运，不存在无锁引擎路径）。"""
    _rt = runtimes.get("default")
    if _rt is None:
        raise HTTPException(503, "默认实例未配置（config.INSTANCES 无 default）——"
                                 "旧路由不可用，请走 /api/i/<instance_id>/ 路由")
    return _rt


def _resolve_runtime(instance_id: str) -> InstanceRuntime:
    """/api/i/{instance_id}/ 路由锁单点：注册表命中返回该实例运行时；
    未知实例 404（与 _resolve_engine 同语义）。"""
    _rt = runtimes.get(instance_id)
    if _rt is None:
        raise HTTPException(404, f"实例不存在: {instance_id}")
    return _rt


# ============================================================
# 客户端模式响应过滤（默认开启——trace/layers/module_health 与 GM 专属内容不出网，
# 工具事件三档白名单（与前端 shouldRenderCard 卡片收窄配套）：
#   全量透传：coc__*（检定卡）+ gen__advance_time（时间推进卡）——args/result 无 GM 专属内容；
#   仅名字过网（stub:true，喂前端侧栏徽标）：gen__register_entity / gen__register_content /
#     gen__acquire_item / trunk__add_possession——徽标语义保留，实体/物品内容不出网；
#   整事件剔除：其余 gen__*（query_content/register_clue/note_temp 等）与 trunk__change_hp。
# 过滤是响应出口行为，引擎事件契约与存档本体零改动。
# ============================================================
_TOOL_FULL_PREFIX = "coc__"                    # visible_checks：检定类卡片全量透传
_TOOL_FULL_EXACT = ("gen__advance_time",)       # 时间推进卡全量透传（前端亮卡）
_TOOL_STUB_NAMES = ("gen__register_entity", "gen__register_content",
                    "gen__acquire_item", "trunk__add_possession")  # 徽标喂点：仅名字过网


def _filter_sse_events(ev: dict) -> list[dict]:
    """白名单过滤（返回待发事件列表）。"""
    _one = _filter_sse_event(ev)
    return [_one] if _one is not None else []


def _filter_sse_event(ev: dict) -> dict | None:
    """按白名单过滤单个 SSE 事件。返回 None 表示整事件剔除。"""
    # 注意：新增 SSE 事件类型时，必须同步更新此处白名单，否则新事件会被静默剔除（默认安全，但会静默失败）。
    t = ev.get("type")
    if t in ("delta", "status", "done", "error", "replace", "notice"):
        return ev
    # 骰子交棒：两事件都是玩家可见的 UI 面
    # （check_request＝中央骰子模态；check_resolved＝骰点数字/成败），白名单放行。
    # 未列入白名单的新事件类型会被静默剔除（下方默认分支）——加事件必须同步这里。
    if t in ("check_request", "check_resolved"):
        return ev
    if t == "tool":
        name = str(ev.get("name", ""))
        if name.startswith(_TOOL_FULL_PREFIX) or name in _TOOL_FULL_EXACT:
            return ev  # 检定卡 + 时间推进卡：全量透传（前端渲染位）
        if name in _TOOL_STUB_NAMES:
            # 徽标喂点：仅名字过网（前端 handleEvent 以 name 点亮侧栏徽标，不渲染卡片）
            return {"type": "tool", "name": name, "stub": True}
        return None  # 其余 gen__·trunk__ 原始工具调用整事件剔除（含 args/result）
    if t == "round_end":  # visible_state：保留角色卡字段，剔除 trace/layers/module_health
        state = dict(ev.get("state") or {})
        state.pop("module_health", None)
        return {"type": "round_end", "state": state}
    return None  # 未知事件类型保守剔除（防线语义：白名单外不留）


def _filter_display(display: list) -> list:
    """存档回放出口过滤（与 /api/chat 同规则）：仅保留可见卡片工具
    （coc__ 检定 + gen__advance_time 时间推进；回放无徽标语义，无 stub）。
    仅过滤响应出口，存档本体（display 全量留档）不被回写。"""
    out = []
    for r in display or []:
        r2 = dict(r)
        r2["tools"] = [t for t in (r.get("tools") or [])
                       if str(t.get("name", "")).startswith(_TOOL_FULL_PREFIX)
                       or str(t.get("name", "")) in _TOOL_FULL_EXACT]
        out.append(r2)
    return out


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global engine, engines, runtimes
    # 装配（COC 侧注入）：剧本=coc/coc_mock，文案=config.ERROR_HINTS，采样=coc/content_sampling（随件迁 coc/）
    # 装配：Engine( → build_coc_engine( 工厂一行换一行——满配装配显式化
    #（缺省知识自 Engine.__init__ 上移至 coc/assembly.py；行为等价）
    # M2 新装配入口（设计报告 §三 前置①）：按实例注册表 config.INSTANCES
    # 循环构造——每实例一次 build_coc_engine + 各自模块注册（实例级开关表优先）+
    # 各自 saves 池（M1 通道·实例→saves 路径路由）+ 可选实例级 persona。
    # 缺省注册表 {"default": {}} = 单实例兜底：构造序与 M2 前逐字等价（零回归通道）。
    # M3 实例级锁（设计报告 §五前置③）：每实例随引擎建一个
    # InstanceRuntime（engine + asyncio.Lock）——锁与引擎同生命周期同注册表，
    # 单实例形态锁空转（零感知·M3 判据②）。
    engines = {}
    runtimes = {}
    for _iid, _icfg in (getattr(config, "INSTANCES", None) or {"default": {}}).items():
        _eng = build_coc_engine(llm=LLMClient(mock_backend=coc_mock.mock_stream,
                                                error_hints=config.ERROR_HINTS,
                                                sample_hooks=(content_sampling.log_content_sample,)),
                                 saves_dir=_instance_saves_dir(_iid, _icfg))
        # 可插拔模块注册（顺序即 execution_order 声明；开关默认值来自 config.MODULE_DEFAULTS）
        # M2：实例级开关表优先（icfg.modules 覆盖 MODULE_DEFAULTS·缺省不设全走全局表）
        for mod_cls in MODULE_CLASSES:
            mod = mod_cls()
            mod.default_enabled = ((_icfg or {}).get("modules") or {}).get(
                mod.name, config.MODULE_DEFAULTS.get(mod.name, True))
            _eng.register_module(mod)
        # 关闭词表代语义：默认关模块的 schema 引导。
        # 开关法只关「每轮钩子」，不关 on_register 的状态类型/工具定义：
        # 运行期经 /api/modules 开回时，状态类型必须已在（否则 set_data 触发
        # StateStoreError 熔断）；工具仍由 AIPrimitives.register_tool 的开关门禁
        # 拦截（禁用态返回「该工具当前不可用」），禁用语义不变。
        for _m in _eng.bus.all_modules():
            if _eng.bus.is_enabled(_m.name):
                continue
            _eng.bus.enable_module(_m.name)
            try:
                _eng.bus.run_hook(_m.name, "on_register",
                                  _eng.module_ctx(_m.name, "boot", 0))
            finally:
                _eng.bus.disable_module(_m.name)
        # 沙盒配置预加载（快速失败：配置不合法启动即报错）
        _eng.get_module("module_config_parser").load_config()
        # 实例级 KP 身份（注册表声明·启动即生效；机制与 /api/kp/apply 同源）
        _persona = (_icfg or {}).get("persona")
        if _persona:
            _eng.assembler.set_prompt("kp_general.txt", _instance_persona_text(_persona))
        engines[_iid] = _eng
        runtimes[_iid] = InstanceRuntime(_eng)   # M3 锁复用（实例同注册表同锁纪律——不新造）
    # 缺省实例兜底：旧路由读全局 engine（单配置时 = engines["default"]·与 M2 前同语义）
    engine = engines.get("default")
    mode = "Mock（未检测到 DEEPSEEK_API_KEY）" if mock_enabled() else f"真实API（{config.LLM_MODEL}）"
    print("=" * 60)
    print("深庭·叙事引擎 已启动")
    print(f"  LLM 模式：{mode}")
    print(f"  访问地址：http://127.0.0.1:{config.SERVER_PORT}")
    if len(engines) > 1:  # 多实例形态才打印（单实例启动输出与 M2 前逐字节一致）
        print(f"  实例挂载：{', '.join(engines)}（路由前缀 /api/i/<实例>/）")
    print("=" * 60)
    if mock_enabled():
        # bugfix-Mock静默接管：Mock 模式启动时显眼警告（此前仅一行 mode 标注，无感降级导致
        # "AI 无视玩家输入"误报——Mock 假 KP 关键词不命中时回固定模板，输出与输入无关属预期）
        print("!" * 60)
        print("!! 警告：当前为 Mock 离线模式 —— AI 是脚本假 KP（关键词+模板）")
        print("!! 玩家输入不会被真实 AI 处理；输出与输入无关属预期现象。")
        print("!! 修复：复制 .env.example 为 .env，填入 DEEPSEEK_API_KEY 后重启。")
        print("!" * 60)
    try:
        yield
    finally:
        # 退出收尾（依据：有序度——关闭失败容忍，不阻塞退出）：
        # 每实例 LLM 客户端各关一次（Mock 的 _client=None 在 aclose 内直接返回；
        # 二次调用幂等）。单个实例失败不影响其它实例，也不影响进程退出。
        # 不改启动/路由/引擎行为——只补 yield 之后的关闭。
        for _shutdown_eng in engines.values():
            try:
                await _shutdown_eng.llm.aclose()
            except Exception:
                pass


app = FastAPI(title="深庭 COC 引擎", lifespan=lifespan)


# ============================================================
# 元信息
# ============================================================
@app.get("/api/config")
def api_config():
    return {
        "mock": mock_enabled(),
        "model": config.LLM_MODEL,
        "engine_version": "0.4.0-alpha",
        # 本包实际可用的线（落地页据此隐藏缺的前端卡）。
        # 单线交付包里缺的那条线不打前端，但 API 与引擎仍可能在场。
        "lines": {
            "coc": os.path.isdir(config.WEB_DIR),
        },
        # 交棒开关（运维/排查可见；前端不据此分叉——
        # =0 时后端根本不会发 check_request，前端零感知）。
        "coc_dice_pause": bool(getattr(config, "COC_DICE_PAUSE", True)),
    }


# ============================================================
# 创卡
# ============================================================
def _impl_character_roll(eng: Engine):
    """COC 标准创卡掷骰（规则引擎行使判定权：属性由程序掷出，AI 不参与）。"""
    stats = eng.rules.roll_stats()
    return {
        "attributes": stats["attributes"],
        "hp_max": stats["hp_max"], "san": stats["san"], "mp": stats["mp"],
        "skill_defaults": eng.rules.cfg["skills"]["defaults"],
        "occupation_pick_count": eng.rules.cfg["skills"]["occupation_pick_count"],
        "occupation_skill_value": eng.rules.cfg["skills"]["occupation_skill_value"],
        # 创卡约束配置下发（属性手动档 + 技能自由分配；前端不硬编码）
        "creation": eng.rules.cfg["attributes"].get("creation", {}),
        "free_pool": eng.rules.cfg["skills"].get("free_pool", {}),
        # 身份步气泡上限下发（性格/携带物；前端不硬编码，同上纪律）
        "ui": dict(config.TUNABLE.get("creation_ui", {})),
    }


@app.get("/api/character/roll")
def character_roll():
    return _impl_character_roll(_default_engine())


class ReviewReq(BaseModel):
    """审卡请求：人物卡 + 携带物一次审（创卡期，无会话零状态）。"""
    name: str = ""
    age: int = 25
    gender: str = "未指定"
    bg: str = ""
    items: list[str] = []
    era: str = ""
    module_hint: str = ""
    kp_name: str = ""
    kp_desc: str = ""


async def _impl_character_review(eng: Engine, req: ReviewReq):
    """审卡者=当前模组主持人（普通模组→KP）。
    审卡无否决权：不过项只给 reason，改掉/坚持由前端处置；失败降级全照带不阻塞。"""
    mcp_cfg = eng.get_module("module_config_parser").get_base_config()
    return await eng.reviewer.review(
        {"name": req.name, "age": req.age, "gender": req.gender, "bg": req.bg},
        req.items, era=req.era, module_hint=req.module_hint,
        kp_name=req.kp_name, kp_desc=req.kp_desc, mcp_cfg=mcp_cfg)


@app.post("/api/character/review")
async def character_review(req: ReviewReq):
    return await _impl_character_review(_default_engine(), req)


class NewGameReq(BaseModel):
    name: str
    age: int = 25
    gender: str = "未指定"
    bg: str = ""
    attributes: dict = {}
    occupation_skills: list[str] = []
    # 技能自由分配（可选字段，向后兼容）：完整分配字典 {技能名: 数值}；
    # 不传/传空 = 旧逻辑（occupation_skills 选 N 项设固定值）逐字原样。
    skills: dict = {}
    # 模式切换（可选字段，向后兼容）：classic|immersive；不传 = classic（默认）
    mode: str = ""
    # 背景携带物清单（可选字段，向后兼容）：审卡后照带项；不传/空 = 仅默认两件
    possessions: list[str] = []
    # 性格标签气泡（可选字段，向后兼容）：落 core.traits；不传/空 = [] 旧档同形
    traits: list[str] = []
    # 缺口③安全半：档归属——不传 = 单用户缺省（owner=None·旧档同形默认通过）
    user_id: str = ""
    # 选择世界面板偏好（可选字段，向后兼容）：
    # （era/tone/length/extra/plot）；不传/空 = 零影响（旧客户端/旧断言原样）。
    # 经 character dict 携带进引擎 → world_prefs 地基落库 → 每轮 static 注入。
    # plotMode（来源）出白名单——来源概念消除，后端不记录不区分；
    # 新增 gravity_type（构造：outline/time/goal/hybrid），非法值由引擎归一 hybrid。
    world_prefs: dict = {}


def _impl_session_new(eng: Engine, req: NewGameReq):
    if not req.name.strip():
        raise HTTPException(400, "角色需要名字")
    cfg_skills = eng.rules.cfg["skills"]
    applied = []
    if req.skills:
        # ---- 自由分配合并（增量总和 ≤ 池；单项钳 [基础值, cap]；禁点技能强制基础值）----
        base = dict(cfg_skills["defaults"])
        fp = cfg_skills.get("free_pool", {})
        pool, cap = int(fp.get("points", 300)), int(fp.get("cap", 75))
        no_point = set(fp.get("no_point_skills", []))
        merged, spent = dict(base), 0
        for k, v in (req.skills or {}).items():
            if k not in merged:
                continue  # 白名单外未知技能忽略（defaults 为唯一技能表）
            if k in no_point:
                continue  # 禁点技能（如克苏鲁神话）恒为基础值
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise HTTPException(400, f"技能数值非法：{k}={v!r}")
            delta = min(max(v, merged[k]), cap) - merged[k]
            spent += max(0, delta)
            merged[k] = min(max(v, merged[k]), cap)
        if spent > pool:
            raise HTTPException(400, f"技能分配超池：已用 {spent} 点 / 上限 {pool} 点")
        skills = merged
    else:
        # ---- 旧逻辑逐字原样（兼容回退：选 N 项设固定值）----
        skills = dict(cfg_skills["defaults"])
        pick_n = cfg_skills["occupation_pick_count"]
        val = cfg_skills["occupation_skill_value"]
        for s in (req.occupation_skills or [])[:pick_n]:
            if s in skills:
                skills[s] = val
                applied.append(s)  # 实际应用的职业选技能留档（原行为合并进 skills 后丢弃列表）
    _cui = config.TUNABLE.get("creation_ui", {})
    character = {"name": req.name.strip()[:20], "age": max(15, min(90, req.age)),
                 "gender": req.gender.strip()[:10] or "未指定", "bg": req.bg.strip()[:200],
                 "attributes": req.attributes, "skills": skills,
                 "occupation_skills": applied,
                 "possessions": list(dict.fromkeys(
                     str(x).strip() for x in req.possessions if str(x).strip()))
                                 [: int(_cui.get("possessions_max", 15))],
                 "traits": list(dict.fromkeys(str(x).strip()[: int(_cui.get("trait_max_chars", 16))]
                                              for x in req.traits if str(x).strip()))
                                 [: int(_cui.get("traits_max", 8))]}
    # 世界偏好透传（白名单键+钳长；空值/未知键丢弃；不传 = 零影响）
    # plotMode 移出白名单（来源不记录）；gravity_type 入白名单（构造）
    if req.world_prefs:
        _wp = {k: str(v).strip()[:300] for k, v in req.world_prefs.items()
               if k in ("era", "tone", "length", "gravity_type", "extra", "plot") and str(v).strip()}
        if _wp:
            character["world_prefs"] = _wp
    # 背景源整合：背景卡重试耗尽/LLM 异常 → 开局失败提示用户
    # （窄捕获仅此一异常，其余异常原样冒泡零扩大；503=上游 LLM 暂不可完成，可重试）
    try:
        session_id = eng.new_game(character, mode=req.mode, user_id=req.user_id or None)
    except BackgroundIntegrationError as e:
        raise HTTPException(503, str(e))
    return {"session_id": session_id, "state": eng.state_summary(0)}


@app.post("/api/session/new")
async def session_new(req: NewGameReq):
    # 换 async 并持实例锁——new_game 会 state.reset + 重建
    # 会话档；与进行中的轮并发时若不互斥，会把轮内状态/存档清掉（脏档）。
    # 锁内调用走线程（new_game 含同步 LLM 请求），不阻塞事件循环。
    _rt = _default_runtime()
    async with _rt.lock:
        return await asyncio.to_thread(_impl_session_new, _rt.engine, req)


# ============================================================
# 对话（SSE 流式）
# ============================================================
class ChatReq(BaseModel):
    session_id: str
    message: str
    # 前端当前显示模式回传（可选字段，向后兼容）：变更时落存档（自愈持久化）
    mode: str = ""
    # 缺口③安全半：档归属校验（面4）——不传 = 匿名（无主档通过·已归属档 403）
    user_id: str = ""


# ============================================================
# 缺口③安全半：档归属校验单点——owner 未设（旧档/单用户缺省）默认
# 通过；已设 → 请求方 user_id 须匹配，否则 403。身份绑定（登录/密钥映射）
# 不在本半，随多人产品语义拍板（M2 线）推进。
# ============================================================
def _owner_deny(eng: Engine, session_id: str, user_id: str | None) -> None:
    owner = eng.sessions.owner_of(session_id)
    if owner is not None and owner != (user_id or None):
        raise HTTPException(403, "无权访问该会话")


# ============================================================
# T1.4a 可见告警：strict_commit「文本声称未对账」→ 一条系统 notice
# ------------------------------------------------------------
# 依据（宪法）：
# · 分工原则 / AI 判断权保留——程序只把客观存在的 `unreconciled` 标记搬上屏，
#   不 repair / drop 叙事、不写 item 到 state、不接管 AI 的判断；
# · 剃刀原理——只在有未对账时发一次，无则零事件、零改动；
# · 开关法——严格提交关（`enabled()` False）或无对账记录 → 一次判断返回 None。
# 唯一读面：`state.typed_data.strict_commit.records`（与存档同源，纯读）。
# ============================================================
def _strict_unreconciled_notice(eng: Engine) -> dict | None:
    """读取本轮 strict_commit 最后一条对账记录；`unreconciled` 非空才返回 notice。

    · 取**本轮**最后一条记录（`round` 对齐当前 state 轮次）——避免读档/冲突轮
      沿用上一轮旧记录造成误报；
    · 返回 `{"type":"notice","level":"warning","text":...}`；否则 None；
    · 纯读：不 set_data / 不 note_record，state 快照前后不变。
    """
    _sc = getattr(eng, "_strict_commit", None)
    if _sc is None or not _sc.enabled():
        return None
    try:
        _round = int(eng.state.get_round())
        _recs = eng.state.get_data(strict_commit.STATE_TYPE,
                                   strict_commit.RECORD_KEY, []) or []
    except Exception:
        return None
    _rec = None
    for _row in reversed(_recs):
        try:
            if int((_row or {}).get("round") or 0) == _round:
                _rec = _row
                break
        except Exception:
            continue
    if not isinstance(_rec, dict):
        return None
    _n = len(_rec.get("unreconciled") or [])
    if _n <= 0:
        return None
    return {"type": "notice", "level": "warning",
            "text": f"本轮有 {_n} 处文本声称未对账（未写入状态）"}


async def _impl_chat(eng: Engine, req: ChatReq, lock: asyncio.Lock):
    """chat SSE 共享体。
    lock＝该实例轮事务锁（路由侧经 _default_runtime/_resolve_runtime 解析传入——
    锁与引擎同命运，不存在无锁引擎路径）；锁包 process_round 消费循环：
    SSE 懒消费驱动轮事务三段逐段执行，锁必须在流上而非仅调用入口。"""
    _owner_deny(eng, req.session_id, req.user_id)  # 缺口③面4：restore+续玩前校验（403 早拒·SSE 不开流）
    async def gen():
        try:
            # M3 实例级锁（设计报告 §五前置③）：轮事务三段互斥＝缺口②本体——
            # load（state.restore 整档替换）→ 全程改内存 → save 落盘。
            # 锁包整个消费循环；流毕/异常/客户端断流 async with 释放（无泄漏）；
            # 锁内无第二锁（死锁预查清·设计判据③）。
            async with lock:
                async for ev in eng.process_round(req.session_id, req.message, mode=req.mode):
                    if config.RESPONSE_FILTER_ENABLED:
                        _outs = _filter_sse_events(ev)   # 白名单过滤
                    else:
                        _outs = [ev]
                    for out in _outs:
                        if out is None:
                            continue
                        yield f"data: {json.dumps(out, ensure_ascii=False)}\n\n"
                # T1.4a：消费循环结束后追加一条可见告警——不插队，delta/tool/done
                # 既有顺序不变；只有本轮 strict_commit 记录里有 unreconciled 才发一次。
                _notice = _strict_unreconciled_notice(eng)
                if _notice is not None:
                    _n_outs = (_filter_sse_events(_notice)
                               if config.RESPONSE_FILTER_ENABLED else [_notice])
                    for _n_out in _n_outs:
                        if _n_out is None:
                            continue
                        yield f"data: {json.dumps(_n_out, ensure_ascii=False)}\n\n"
        except Exception as e:  # 兜底：流中途异常也以 SSE 错误事件呈现（锁已随 async with 先行释放）
            yield f"data: {json.dumps({'type': 'error', 'message': f'服务异常：{type(e).__name__}'}, ensure_ascii=False)}\n\n"
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/chat")
async def chat(req: ChatReq):
    _rt = _default_runtime()
    return await _impl_chat(_rt.engine, req, _rt.lock)


# ============================================================
# 模块开关（开关法：任何模块必须能通过禁用验证是否真实生效）
# ============================================================
def _impl_modules_list(eng: Engine):
    return [
        {
            "name": m.name, "description": m.description,
            "enabled": eng.bus.is_enabled(m.name),
            "execution_order": m.execution_order,
            "reads": sorted(m.reads), "writes": sorted(m.writes),
            "requires": list(m.requires),
        }
        for m in eng.bus.all_modules()
    ]


@app.get("/api/modules")
def modules_list():
    return _impl_modules_list(_default_engine())


class ToggleReq(BaseModel):
    enabled: bool
    session_id: str = ""


def _impl_modules_toggle(eng: Engine, name: str, req: ToggleReq):
    if eng.bus.get_module(name) is None:
        raise HTTPException(404, f"模块不存在: {name}")
    if req.enabled:
        eng.bus.enable_module(name)
    else:
        eng.bus.disable_module(name)
    # 立即持久化开关状态（不丢状态）。
    # 调用方（路由）必须已持实例锁；此处 load 到的是锁内
    # 最新会话。只合并 switches 字段，state/history/meta/display 一律用刚读到
    # 的最新值回写——旧快照会把并发轮推进的 round/history 覆盖回去（回退）。
    if req.session_id:
        try:
            sess = eng.sessions.load(req.session_id)
            sess["switches"] = eng.bus.export_switches()
            eng.sessions.save(req.session_id, state_snapshot=sess["state"],
                                 history=sess["history"], switches=sess["switches"],
                                 meta=sess["meta"], display=sess.get("display", []))
        except Exception:
            pass  # 开关已生效于内存；存档延迟到下一回合
    return {"ok": True, "health": eng.bus.get_health_report().get(name)}


@app.post("/api/modules/{name}/toggle")
async def modules_toggle(name: str, req: ToggleReq):
    # 换 async 并持实例运行时锁——toggle 的 load→改 switches→save 与
    # 进行中的轮（load→改内存→save）必须互斥，否则并发时会用旧快照回写。
    _rt = _default_runtime()
    async with _rt.lock:
        return _impl_modules_toggle(_rt.engine, name, req)


def _impl_modules_health(eng: Engine):
    return eng.bus.get_health_report()


@app.get("/api/modules/health")
def modules_health():
    return _impl_modules_health(_default_engine())


# ============================================================
# 存档管理
# ============================================================
def _impl_sessions_list(eng: Engine, user_id: str = ""):
    # 缺口③面1：只列本 owner（无主旧档对所有人可见——默认通过与五面同口径）
    return eng.sessions.list_sessions(user_id=user_id or None)


@app.get("/api/sessions")
def sessions_list(user_id: str = ""):
    return _impl_sessions_list(_default_engine(), user_id)


def _impl_session_detail(eng: Engine, session_id: str, user_id: str = ""):
    _owner_deny(eng, session_id, user_id)  # 缺口③面2：history 全文读前校验
    try:
        sess = eng.sessions.load(session_id)
    except Exception:
        raise HTTPException(404, "存档不存在")
    meta = sess.get("meta", {})
    # 从快照提取 PC 概要（不完整恢复到引擎）
    pcs = [e for e in sess.get("state", {}).get("entities", {}).values() if e.get("type") == "pc"]
    # 物品栏 entity_id：快照里只存 ID，UI 只读面投影成名字（存档不改）。
    core = inventory.core_with_names(sess.get("state") or {},
                                     pcs[0]["data"]["core"]) if pcs else {}
    # 骰子交棒：pending 只读快照（详情接口不 restore——不碰引擎/其它会话
    # 的内存状态）。刷新页面后前端可据它重建中央骰子模态。
    _pend = ((sess.get("state", {}).get("typed_data", {}) or {})
             .get("dice_check", {}) or {}).get("pending") or None
    _pending_public = ({k: _pend.get(k) for k in
                        ("request_id", "skill", "difficulty", "count", "reason",
                         "target", "base_skill", "round")} if isinstance(_pend, dict) else None)
    return {"session_id": session_id, "meta": meta, "pc_core": core,
            "history": sess.get("history", []),
            "pending_check": _pending_public,
            "display": (_filter_display(sess.get("display", []))
                        if config.RESPONSE_FILTER_ENABLED else sess.get("display", []))}


@app.get("/api/session/{session_id}")
def session_detail(session_id: str, user_id: str = ""):
    return _impl_session_detail(_default_engine(), session_id, user_id)


# ============================================================
# 实体只读视图
# ------------------------------------------------------------
# 给未来 UI 留只读接口：session_id + entity_id → 实体登记身份 / 条目 / 卡。
# 宪法依据
# · 分工原则：只读存档里已有的客观状态，不生成叙事、不替 AI 判断实体内容；
# · AI 判断权保留：不预判"这个实体该有什么条目/卡"，读到什么返回什么；
# · 剃刀原理 / 开关法：一次只读 load（不 restore 引擎、不落档、不加实例锁，
#   不阻塞 /api/chat）；无写面（唯一写入路径不变）；
# · 权限边界：复用 _owner_deny（与详情/导出/删档同口径）。
# 实体不存在 → 404；存档不存在/损坏 → 404（与 /api/session/{id} 同文案）。
# ============================================================
def _impl_session_entity(eng: Engine, session_id: str, entity_id: str,
                         user_id: str = ""):
    _owner_deny(eng, session_id, user_id)  # 缺口③同口径：读实体内容前校验归属
    try:
        sess = eng.sessions.load(session_id)   # 只读快照；不 restore 引擎
    except Exception:
        raise HTTPException(404, "存档不存在")
    bundle = entity_model.bundle_from_snapshot(sess.get("state") or {}, entity_id)
    if bundle is None:
        raise HTTPException(404, "实体不存在")
    return bundle


@app.get("/api/session/{session_id}/entities/{entity_id}")
def session_entity(session_id: str, entity_id: str, user_id: str = ""):
    return _impl_session_entity(_default_engine(), session_id, entity_id, user_id)


# ============================================================
# 骰子交棒 · 恢复
# ------------------------------------------------------------
# 协议：KP 调 coc__offer_dice → 本轮结束（SSE check_request）→ 玩家点骰子 →
#   POST /api/check/resolve {session_id, request_id}
#     ① 校验 pending；服务端掷 d100（按技能值/难度）；
#     ② pending → resolved 落档（engine.check_resolve_roll，同步、无 LLM）；
#     ③ 同一 request_id 已掷 → 幂等重放（JSON，不开新轮、不重复叙事）；
#     ④ 新掷 → 返回该轮 SSE：先 check_resolved（数字/成败），再自动开下一轮
#        （骰点结果作为一条 user 消息注入，叙事接着写）。
# 锁纪律：与 /api/chat 同一把实例锁（M3）——掷骰与轮事务互斥；两次取锁之间
# 只隔着 JSONResponse 构造（微秒级），不跨流持锁（断流无泄漏）。
# ============================================================
class CheckResolveReq(BaseModel):
    session_id: str
    request_id: str = ""
    # 缺口③安全半：档归属校验（与 /api/chat 同口径）
    user_id: str = ""


async def _impl_check_resolve(eng: Engine, req: CheckResolveReq, lock: asyncio.Lock):
    from coc import dice_offer as _dice_offer  # noqa: E402  （COC 入口直连 COC 包；引擎侧零 import）
    _owner_deny(eng, req.session_id, req.user_id)   # 缺口③面4 同口径
    async with lock:
        # resolve 归属校验（锁内只读，早于
        # 掷骰/结算/LLM）。session 不存在 → 400；request_id 未命中该会话当前
        # pending/resolved → 409（不触发结算、不开新轮）。命中 resolved 仍走
        # 下面 check_resolve_roll 的幂等重放（replayed，不开新轮）。
        try:
            _target = eng.check_resolve_target(req.session_id, req.request_id)
        except SessionError:
            raise HTTPException(400, "会话不存在")
        if _target is None:
            raise HTTPException(
                409, "这次掷骰请求与当前会话对不上（session_id/request_id 不匹配）")
        try:
            _res = eng.check_resolve_roll(req.session_id, req.request_id)
        except Exception as e:
            _code = getattr(e, "code", None)
            _msg = getattr(e, "message", None) or str(e) or "掷骰失败"
            if _code in ("no_pending", "mismatch", "no_pc"):
                raise HTTPException(409, _msg)
            raise
    if _res.get("replayed"):
        # 幂等：同一 request_id 再点一次 → 只回放结果，不开新轮
        return JSONResponse(_dice_offer.replay_payload(_res["record"]))
    _rec = _res["record"]

    async def gen():
        async with lock:
            # ① 骰点结果（前端显示数字/成败 → 关模态）
            _ev0 = _dice_offer.result_event(_rec)
            yield f"data: {json.dumps(_ev0, ensure_ascii=False)}\n\n"
            # ② 结果注入 + 自动下一轮（同一 SSE 流里接着写；检查/存档链与普通轮同构）
            try:
                async for ev in eng.dice_resume_round(req.session_id, _rec):
                    _outs = (_filter_sse_events(ev)
                             if config.RESPONSE_FILTER_ENABLED else [ev])
                    for out in _outs:
                        if out is None:
                            continue
                        yield f"data: {json.dumps(out, ensure_ascii=False)}\n\n"
            except Exception as e:   # 兜底：与 /api/chat 同文案（锁随 async with 释放）
                _err = {"type": "error", "message": f"服务异常：{type(e).__name__}"}
                yield f"data: {json.dumps(_err, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/check/resolve")
async def check_resolve(req: CheckResolveReq):
    _rt = _default_runtime()
    return await _impl_check_resolve(_rt.engine, req, _rt.lock)


@app.get("/api/check/pending")
async def check_pending(session_id: str, user_id: str = ""):
    """只读：当前是否有一颗骰子正等你掷（刷新页面后前端重建模态用）。

    实例锁：本方法内部 `_load_session` 会把存档快照
    restore 进引擎单例 StateStore，必须与 chat/resolve 同锁——否则并发查询会把
    旧快照盖到进行中的轮上，轮末落盘再把旧状态写回。锁内只读：不掷骰、不落档。
    """
    _rt = _default_runtime()
    _eng = _rt.engine
    _owner_deny(_eng, session_id, user_id)
    async with _rt.lock:
        try:
            _pend = _eng.check_pending(session_id)
        except Exception:
            raise HTTPException(404, "存档不存在")
    if not _pend:
        return {"pending": None}
    return {"pending": {k: _pend.get(k) for k in
                        ("request_id", "skill", "difficulty", "count", "reason",
                         "target", "base_skill", "round")}}


def _impl_session_delete(eng: Engine, session_id: str, user_id: str = ""):
    _owner_deny(eng, session_id, user_id)  # 缺口③面5：删档前校验
    eng.sessions.delete(session_id)
    return {"ok": True}


@app.delete("/api/session/{session_id}")
def session_delete(session_id: str, user_id: str = ""):
    return _impl_session_delete(_default_engine(), session_id, user_id)


# ============================================================
# 模组配置加载接口（沙盒默认；保留自定义模组扩展入口）
# ============================================================
class ModuleConfigReq(BaseModel):
    path: str = ""


_MODULE_SCENARIOS_DIR = os.path.realpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenarios"))


def _resolve_module_config_path(raw: str) -> str:
    """把请求里的模组路径收敛到 scenarios/ 白名单内（空 path → 默认 sandbox）。

    - 空 path：显式回 sandbox.json（不沿用上一次 load 留下的 config_path）；
    - 非空：相对路径按包根解析，realpath 后必须落在 scenarios/ 内
      —— 防 `..`、绝对路径与符号链接越界；
    - 越界统一 400，错误文案不含任何绝对路径。
    """
    raw = (raw or "").strip()
    if not raw:
        target = os.path.realpath(config.SANDBOX_CONFIG_PATH)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
        target = os.path.realpath(
            raw if os.path.isabs(raw) else os.path.join(base, raw))
    try:
        inside = os.path.normcase(os.path.commonpath(
            [_MODULE_SCENARIOS_DIR, target])) == os.path.normcase(_MODULE_SCENARIOS_DIR)
    except ValueError:  # 不同盘符：必然越界
        inside = False
    if not inside or not os.path.isfile(target):
        raise HTTPException(400, "模组路径无效：必须位于 scenarios/ 目录内")
    return target


def _impl_module_config_load(eng: Engine, req: ModuleConfigReq):
    mcp = eng.get_module("module_config_parser")
    path = _resolve_module_config_path(req.path)
    try:
        cfg = mcp.load_config(path)
    except OSError:
        # 不把绝对路径带进出参（OSError 原文含路径）
        raise HTTPException(400, "模组配置读取失败")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "module_id": cfg.get("module_id"), "tone": cfg.get("tone")}


@app.post("/api/module_config/load")
def module_config_load(req: ModuleConfigReq):
    return _impl_module_config_load(_default_engine(), req)


# ============================================================
# KP 身份池（运维端点，零前端 UI）
# 全局生效（单 assembler，实例级；会话级隔离=远期 U-7）/ 下一轮生效 / 重启回落文件
# ============================================================
@app.get("/api/kp/pool")
def kp_pool_list():
    return {"pool": kp_pool.list_pool()}


class KpApplyReq(BaseModel):
    name: str = ""


def _impl_kp_apply(eng: Engine, req: KpApplyReq):
    """主持人切换 KP 身份文本。name 空/"default" = 恢复默认（set_prompt None 清缓存）；
    非法名 404（池白名单防穿越）；替换文本经 game_loop L243 load_prompt 静态层注入，
    仍走 _trim_layer 裁剪管道不绕硬上限（prompts/kp_general.txt 文件本体零触碰）。"""
    if req.name.strip() in ("", "default"):
        eng.assembler.set_prompt("kp_general.txt", None)  # 与 game_loop L243 同源，改动须同步
        return {"ok": True, "restored": True, "effective": "下一轮生效"}
    if req.name not in [p["name"] for p in kp_pool.list_pool()]:
        raise HTTPException(404, f"KP 身份不在池中：{req.name}")
    # 留痕：回退不再无痕——pool_text=None 说明读池失败/空，本次 applied 实为默认文本
    pool_text = kp_pool.read_pool_text(req.name)
    text = pool_text if pool_text is not None else kp_pool.get_kp_prompt(req.name)
    eng.assembler.set_prompt("kp_general.txt", text)
    return {"ok": True, "applied": req.name, "chars": len(text), "effective": "下一轮生效",
            "fallback": pool_text is None}


@app.post("/api/kp/apply")
def kp_apply(req: KpApplyReq):
    return _impl_kp_apply(_default_engine(), req)


# ============================================================
# 会话观测 CSV 导出（按字段内容理解=观测三项；缺数据 404）
# ============================================================
def _impl_session_export_csv(eng: Engine, session_id: str, user_id: str = ""):
    safe = "".join(c for c in session_id if c.isalnum() or c in "_-")
    if not safe or safe != session_id:
        raise HTTPException(404, "非法的会话 ID")
    _owner_deny(eng, session_id, user_id)  # 缺口③面3：观测导出前校验（在观测数据读取之前）
    obs_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           config.TUNABLE.get("observability", {}).get("dir", "logs/observability"),
                           safe)
    rows = []
    if os.path.isdir(obs_dir):
        for fn in sorted(os.listdir(obs_dir)):
            if not re.fullmatch(r"round_(\d+)\.json", fn):
                continue
            try:
                with open(os.path.join(obs_dir, fn), "r", encoding="utf-8") as f:
                    rows.append(json.load(f))
            except (OSError, json.JSONDecodeError):
                # 留痕：单轮损坏跳过不再无痕（CSV 结构零变化，消费方无感）
                print(f"[export] 观测轮文件损坏跳过：{os.path.join(obs_dir, fn)}")
                continue
    if not rows:
        raise HTTPException(404, "该会话无观测数据（未开观测或历史存档）")
    rows.sort(key=lambda r: r.get("round", 0))
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["round", "output_len", "rewrite_count"])
    for r in rows:
        writer.writerow([r.get("round", 0), r.get("output_len", 0), r.get("rewrite_count", 0)])
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="obs_{safe}.csv"'})


@app.get("/api/session/{session_id}/export.csv")
def session_export_csv(session_id: str, user_id: str = ""):
    return _impl_session_export_csv(_default_engine(), session_id, user_id)


# ============================================================
# 删除邀请码机制，改为服务端每日限流
# ------------------------------------------------------------
# 每日限流机制：
#   · 按客户端 IP 计「每日发言次数」，落盘 saves/_ratelimit.json（跨天清零）
#   · 只对 POST 且命中 _LIMITED_PREFIXES 的请求计数——查询面/静态资产/实例 CRUD 不计
#   · 超限 429，detail 带 used / limit
#   · 上限来自 config.DAILY_LIMIT（env DAILY_LIMIT；<=0 = 不限，运维逃生口）
# ============================================================
_LIMITED_RE = re.compile(
    r"^/api/(?:chat(?:/|$)|session/new(?:/|$)|check/resolve(?:/|$)"
    r"|i/[^/]+/(?:chat|check|session/new)(?:/|$))")


def _is_limited_path(path: str) -> bool:
    """限流受限面判定单点：命中返回 True（只对 POST 生效）。"""
    return bool(_LIMITED_RE.match(path or ""))


@app.middleware("http")
async def daily_limit_gate(request, call_next):
    # 额度口径不变——只对 POST 且命中 _LIMITED_RE
    # 的 LLM 消费面 consume。
    if request.method == "POST" and _is_limited_path(request.url.path):
        ip = getattr(request.client, "host", None) or "unknown"
        ok, used, lim = daily_limit.consume(ip)
        if not ok:
            return JSONResponse(
                status_code=429,
                content={"detail": f"今日额度已用完（{used}/{lim}），明天再来。",
                         "used": used, "limit": lim})
        resp = await call_next(request)
        resp.headers["X-Daily-Used"] = str(used)
        resp.headers["X-Daily-Limit"] = str(lim)
        return resp
    return await call_next(request)


# ============================================================
# 块四：测试协议与数据授权（GET/POST /api/user/consent）
# 身份 = sha256(access_key)[:16] 哈希桶（不存明文 key）；
# 门未启用（前端无 key / fail-open）落 default 桶（恒可用，协议门独立于软门）。
# 语义：terms_accepted 协议确认；data_consent 两布尔独立、默认 false、撤回即时生效——
# content_review true→false 转变即删除已收集对话记录（consent_store 撤回钩子）。
# ============================================================
class ConsentReq(BaseModel):
    access_key: str = ""
    terms_accepted: Optional[bool] = None      # None=不改（部分更新）
    anonymous_stats: Optional[bool] = None
    content_review: Optional[bool] = None


@app.get("/api/user/consent")
def user_consent_get(access_key: str = ""):
    return consent_store.get_state(access_key)


@app.post("/api/user/consent")
def user_consent_post(req: ConsentReq):
    try:
        if req.terms_accepted is not None:
            consent_store.set_terms(req.access_key, req.terms_accepted)
        if req.anonymous_stats is not None or req.content_review is not None:
            consent_store.set_consent(req.access_key,
                                      anonymous_stats=req.anonymous_stats,
                                      content_review=req.content_review)
        return consent_store.get_state(req.access_key)
    except OSError as e:   # 写失败显式 500（不静默假成功；读失败走缺省态不报错）
        raise HTTPException(500, f"授权状态写入失败: {e}")


# ============================================================
# M2 路由参数化（多实例挂载设计报告 §三 前置①）：
# /api/i/{instance_id}/ 前缀通道——19 条 API 路由中 13 条引擎相关路由的
# 实例标识版（实例无关——config / kp pool / consent×2——不参数化：无引擎面零实例语义）。
# 旧路由零改动走 default 实例兜底；/api/i/default/... 与旧路由同引擎（单配置双通道等价）。
# ============================================================
_i_router = APIRouter(prefix="/api/i/{instance_id}")


@_i_router.get("/character/roll")
def i_character_roll(instance_id: str):
    return _impl_character_roll(_resolve_engine(instance_id))


@_i_router.post("/character/review")
async def i_character_review(instance_id: str, req: ReviewReq):
    return await _impl_character_review(_resolve_engine(instance_id), req)


@_i_router.post("/session/new")
async def i_session_new(instance_id: str, req: NewGameReq):
    # 与旧路由同语义——持该实例锁（锁与引擎同注册表同命运）。
    _rt = _resolve_runtime(instance_id)
    async with _rt.lock:
        return await asyncio.to_thread(_impl_session_new, _rt.engine, req)


@_i_router.post("/chat")
async def i_chat(instance_id: str, req: ChatReq):
    _rt = _resolve_runtime(instance_id)
    return await _impl_chat(_rt.engine, req, _rt.lock)


@_i_router.post("/check/resolve")
async def i_check_resolve(instance_id: str, req: CheckResolveReq):
    _rt = _resolve_runtime(instance_id)
    return await _impl_check_resolve(_rt.engine, req, _rt.lock)


@_i_router.get("/check/pending")
async def i_check_pending(instance_id: str, session_id: str, user_id: str = ""):
    """只读：该实例当前是否有一颗骰子正等你掷（刷新页面后前端重建模态用）。

    实例锁：与旧路由同构——`_load_session`
    会把存档快照 restore 进引擎单例 StateStore，必须与 chat/resolve 同锁；
    否则并发查询会把旧快照盖到进行中的轮上，轮末落盘再把旧状态写回。
    锁内只读：不掷骰、不落档。
    """
    _rt = _resolve_runtime(instance_id)
    _eng = _rt.engine
    _owner_deny(_eng, session_id, user_id)
    async with _rt.lock:
        try:
            _pend = _eng.check_pending(session_id)
        except Exception:
            raise HTTPException(404, "存档不存在")
    if not _pend:
        return {"pending": None}
    return {"pending": {k: _pend.get(k) for k in
                        ("request_id", "skill", "difficulty", "count", "reason",
                         "target", "base_skill", "round")}}


@_i_router.get("/modules")
def i_modules_list(instance_id: str):
    return _impl_modules_list(_resolve_engine(instance_id))


@_i_router.post("/modules/{name}/toggle")
async def i_modules_toggle(instance_id: str, name: str, req: ToggleReq):
    # 与旧路由同语义——持该实例锁（锁内 load 最新存档再合并 switches）。
    _rt = _resolve_runtime(instance_id)
    async with _rt.lock:
        return _impl_modules_toggle(_rt.engine, name, req)


@_i_router.get("/modules/health")
def i_modules_health(instance_id: str):
    return _impl_modules_health(_resolve_engine(instance_id))


@_i_router.get("/sessions")
def i_sessions_list(instance_id: str, user_id: str = ""):
    return _impl_sessions_list(_resolve_engine(instance_id), user_id)


@_i_router.get("/session/{session_id}")
def i_session_detail(instance_id: str, session_id: str, user_id: str = ""):
    return _impl_session_detail(_resolve_engine(instance_id), session_id, user_id)


@_i_router.delete("/session/{session_id}")
def i_session_delete(instance_id: str, session_id: str, user_id: str = ""):
    return _impl_session_delete(_resolve_engine(instance_id), session_id, user_id)


@_i_router.post("/module_config/load")
def i_module_config_load(instance_id: str, req: ModuleConfigReq):
    return _impl_module_config_load(_resolve_engine(instance_id), req)


@_i_router.post("/kp/apply")
def i_kp_apply(instance_id: str, req: KpApplyReq):
    return _impl_kp_apply(_resolve_engine(instance_id), req)


@_i_router.get("/session/{session_id}/export.csv")
def i_session_export_csv(instance_id: str, session_id: str, user_id: str = ""):
    return _impl_session_export_csv(_resolve_engine(instance_id), session_id, user_id)


app.include_router(_i_router)


# ============================================================
# 静态前端 —— 必须最后挂载，避免吞掉 /api 路由
# ============================================================
# 入口布局：选线落地页 + 独立前缀：
#
#     GET /            → web_landing/index.html   选线页（COC 卡 + 引擎状态）
#     GET /coc/*       → web/                     COC 前端（KP 桌面）
#     GET /coc         → 307 → /coc/
#
#   本包为 COC 单线包：`/companion/*` 不挂载（无 web_companion/，404）；
#   `companion/` 仅为接口 stub（见 companion/INTERFACE.md）。
#
#   web/index.html 的 style/vendor/js 均为相对 `./...`——挂在 /coc/ 前缀下仍可解析。
#   COC 前端是 hash 路由（#/home）、api.js 走绝对 `/api/*`，两者都与挂载前缀无关，
#   故只需相对资源路径。
#
#   根 `/` 不挂 StaticFiles —— 根级静态资产（/style.css 等）随之取消；
#   COC 改走 /coc/style.css（相对解析）。/api/* 不受影响（路由先于挂载）。
# 落地页放在**共享目录** web_landing/：选线面由各线共用，应归共享；
# 缺文件时 `/` 降级为内联极简页（不 500）。
_LANDING_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "web_landing", "index.html")

# 挂载守卫：StaticFiles 在目录不存在时抛 RuntimeError，会让整个 app 起不来。
# 单线交付包缺 web/ 时应当降级（/coc/ 不挂载），不连带整个服务一起失败 ——
# 落地页据 /api/config.lines 隐藏对应卡。
_HAS_COC = os.path.isdir(config.WEB_DIR)


@app.get("/", include_in_schema=False)
def _landing():
    """选线落地页。文件缺失时降级为极简内联页（不 500）。"""
    if os.path.exists(_LANDING_FILE):
        return FileResponse(_LANDING_FILE, media_type="text/html; charset=utf-8")
    return HTMLResponse(
        '<meta charset="utf-8"><h1>深庭 · 叙事引擎</h1>'
        '<p><a href="/coc/">深庭 · 跑团</a></p>',
        media_type="text/html; charset=utf-8")


# 补斜杠重定向**跟着守卫走**：
# 单线包缺某条线时若仍注册它的重定向路由，会与 FastAPI redirect_slashes 互弹
# → `/coc/` 307 死循环。
if _HAS_COC:
    @app.get("/coc", include_in_schema=False)
    def _coc_no_slash():
        """不带斜杠的 /coc → /coc/（StaticFiles(html=True) 不会自动补）。"""
        return RedirectResponse(url="/coc/", status_code=307)

    app.mount("/coc", StaticFiles(directory=config.WEB_DIR, html=True), name="coc")
else:
    print("[web] 警告：web/ 目录缺失 —— COC 前端不可用（/coc/ 不挂载）")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.SERVER_HOST, port=config.SERVER_PORT)
