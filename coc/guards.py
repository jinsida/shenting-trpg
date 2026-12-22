# -*- coding: utf-8 -*-
"""COC 侧阶段钩子：3.95 输入覆盖 / 5.5 检定纪律守卫 / 5.65 圆谎润色。

钩子以 ctx 形参读写（由阶段钩子框架注入）：
  · _fact_cover_hook      —— pre_generate（order=0）：输入覆盖
    （conflict 轮改写玩家输入本身；三锁：①双层分离（动作声明未完成态
    「试图」+「事实：」物理事实行——不触格式守卫词表）②实参换值只改 llm_input
    （messages 里从不存在原文；history/display/模块钩子全不动）③兜底防呆：
    focused 缺失/空白/与原文或前缀版全同 → 回退 v1（fact_covered=False，
    核心 4.86 走确认问句；防呆：剥角色名前缀/剥「试图」叠词，剥空=改写失败）；
    覆盖成功回写 ctx.fact_covered=True，核心 4.86 改注收尾引导）
  · _check_discipline_hook —— round_guards（order=0.0）：
    检定纪律守卫（未走 coc__check 就叙述检定结果 → 重写循环：重写期仅开放
    检定工具防副作用重复；不 yield delta；上限 2 次后放行+trace）。
    触发门：CHECK_DISCIPLINE_ENABLED 且非空且非 // 场外回应
  · _retcon_polish_hook    —— round_guards（order=2.0）：圆谎润色
    （触发链全与门：本轮事实核查判冲突 ∧ coc__check 成功 ∧ gen__acquire_item
    registered；Ⅰ替换 round_text=v2；失败降级保留原叙事不阻塞）。
    本 hook 未注册到 round_guards 注册表，运行时守卫链为
    5.5(0.0)→5.6(1.0) 两环；**函数体与 RetconWeaver 源码保留不删**（只停用不删）。
  · _sensitive_persist_hook —— pre_persist（order=1.0）：轮末敏感词检测
    （开关/词表/清洗/缓冲语义一行不改）；
    敏感词命中缓冲四方法（_trace_sensitive / _trace_sensitive_batch /
    _current_sensitive_buffer / _take_sensitive_buffer）由本模块自持，
    核心侧零消费不留泛化通道

注册：coc/default_services.build_stage_hooks() 缺省装配（Engine() 无参
自动装配，向后兼容；圆谎不在装配表内）；经
ctx.round_text/llm_input 读写与核心回传，事件经 async generator yield
透传前端（status 提示与既有文案同序）。
"""

# ============================================================
# 守卫链一体声明：
# 轮末守卫链按 order 升序执行，行为本体不只一环：
#   5.5  检定纪律守卫   = _check_discipline_hook（本文件 · order=0.0 · 第一环）
#   5.6  格式白名单守卫 = _format_guard_hook（engine/game_loop.py · order=1.0
#                         · 第二环）
#   5.65 圆谎润色       = _retcon_polish_hook（本文件 · order=2.0 · 未注册）
# order 值即执行序：5.6 须扫 5.5 重写后的新文本，5.65 润色最终文本——任何
# 一环 order 变更 = 守卫链语义变更。order 注册位：5.5/5.65 =
# coc/default_services.build_stage_hooks；5.6 = Engine 装配白注册。
# 当前运行时守卫链为 5.5(0.0)→5.6(1.0) 两环（5.65 未注册，函数体保留）。
# ============================================================

import time as _time  # noqa: E402  （缓冲条目时间戳——与 ModuleBus trace 同源字段）

from config import MAX_TOOL_LOOP  # noqa: E402  （5.5 重写循环工具跳上限）
from engine.tool_gateway import detect_check_violation, mask_hard_hits, scan_sensitive_words  # noqa: E402  （5.5 检定违规检测；scan/mask 敏感词扫描）
from engine.state_access import writer_scope  # noqa: E402  （重写循环工具执行的 writer 归属）
from coc import inventory  # noqa: E402  （事实行取显示名）


async def _fact_cover_hook(ctx):
    """3.95 输入覆盖（conflict 轮改写玩家输入）。"""
    if not ctx.fact_conflict:
        return
    _focused = str((ctx.verdict or {}).get("focused_input") or "").strip()
    # 形态A防呆：模型违规自带角色名开头 → 剥离（剥空即视为改写失败）
    if _focused and ctx.pc_name and _focused.startswith(ctx.pc_name):
        _focused = _focused[len(ctx.pc_name):].lstrip("：: ").strip()
    if (_focused and _focused != str(ctx.player_input or "").strip()
            and _focused != str(ctx.llm_input or "").strip()):
        # 防呆②：模型违规自带"试图"开头 → 剥离（防"试图试图"叠词）
        if _focused.startswith("试图"):
            _focused = _focused[2:].strip()
        _poss = list(((ctx.state.list_entities() and []) or []))
        # 物品行与 fact_sheet 物品行同源（pc core.possessions → 名字投影）
        _pc = next((e for e in ctx.state.list_entities() if e["type"] == "pc"), None)
        _poss = inventory.names(ctx.state, _pc) if _pc else []
        if ctx.pc_name:
            # 文案经 ctx.messages_text（键控单源；核心 HookContext 构造点
            # 统一注入），文案常量不在 game_loop 侧 import（工具引用
            # _seg_find_cut / Engine._safe_json 仍为直接 import）。
            if _poss:
                _fact_line = ctx.messages_text["fact_cover_fact_owned"].format(
                    name=ctx.pc_name, possessions="、".join(str(x) for x in _poss))
            else:
                _fact_line = ctx.messages_text["fact_cover_fact_empty"].format(name=ctx.pc_name)
            ctx.llm_input = f"{ctx.pc_name}试图{_focused}\n{_fact_line}"
        else:
            # PC 名缺失（兜底，实际不可达）→ 裸 focused 单层通过（不虚构主语不造假事实）
            ctx.llm_input = _focused
        ctx.fact_covered = True
        ctx.bus.trace("engine", "fact_cover",
                      f"输入覆盖：{ctx.player_input[:30]} → {_focused[:30]}")
    else:
        ctx.bus.trace("engine", "fact_cover_fallback",
                      f"覆盖不可用回退v1（focused={_focused[:30] or '空'}）")


# [第一环] 5.5 检定纪律守卫——
#   守卫链 5.5(0.0)→5.6(1.0) 按序执行的第一环（一体声明见本文件头部）。
async def _check_discipline_hook(ctx):
    """5.5 检定纪律守卫。"""
    import config  # 开关/上限运行时读，测试可 patch（与核心原位同款纪律）
    if (not config.CHECK_DISCIPLINE_ENABLED
            or not ctx.round_text.strip()
            or ctx.round_text.strip().startswith("//")):
        return
    violations = detect_check_violation(ctx.round_text, ctx.tool_log)
    _rw = 0
    if violations:
        # 文案经 ctx.messages_text（文案常量不在 game_loop 侧 import）
        _limit = config.TUNABLE["check_discipline"]["rewrite_limit"]
        # 副作用防御：重写期间仅开放检定工具，防 gen__/trunk__ 副作用重复
        # （SAN 双扣/HP 双扣/时间双推进/实体重复登记；v1 已执行的副作用保留不撤销）。
        # ⚠️ 未来新增有副作用工具必须评估是否纳入重写期门禁清单。
        _disc_tools = [t for t in ctx.gateway.openai_tools()
                       if t["function"]["name"] in ("coc__check", "coc__san_check")]
        # 重写循环用 fork 独立实例——
        # 主流未结束时嵌套 stream_chat 也只重置 fork 的三个产物缓冲，不清零/污染
        # 主 client 的 assistant_text / collected_tool_calls / reasoning_text。
        # 测试替身无 fork 方法时退化为原实例（逐位等价）。
        _rw_llm = ctx.llm.fork() if hasattr(ctx.llm, "fork") else ctx.llm
        while violations and _rw < _limit:
            _rw += 1
            yield {"type": "status", "text": ctx.messages_text["status_rewrite_thinking"]}
            ctx.messages.append({"role": "user",
                                 "content": ctx.messages_text["check_rewrite_warn"]})
            _v2_text, _v2_tools = "", []
            for _loop2 in range(MAX_TOOL_LOOP):
                stream_gen = _rw_llm.stream_chat(ctx.messages, _disc_tools)
                ctx.llm_calls += 1
                _tcs: list[dict] = []
                async for ev in stream_gen:
                    if ev["type"] == "delta":
                        _v2_text += ev["text"]          # 重写期不 yield delta
                    elif ev["type"] == "stream_reset":
                        _v2_text = ""   # 重试残片作废（残词拼接防线）
                    elif ev["type"] == "finish_truncated":
                        from engine.game_loop import _seg_find_cut
                        _tc = _seg_find_cut(_v2_text)   # 截断句界裁齐
                        _v2_text = _v2_text[:_tc] if _tc else ""
                    elif ev["type"] == "finish_tool_calls":
                        _tcs = _rw_llm.collected_tool_calls
                if not _tcs:
                    break
                ctx.messages.append({"role": "assistant", "content": _rw_llm.assistant_text or None,
                                     "tool_calls": [
                                         {"id": tc["id"], "type": "function",
                                          "function": {"name": tc["name"], "arguments": tc["arguments"]}}
                                         for tc in _tcs]})
                import json as _json
                from engine.game_loop import Engine   # _safe_json 静态方法（args 安全解析）
                for tc in _tcs:
                    # 直接 gateway.execute 也按工具归属设 writer（不经主工具循环）。
                    _writer_of = getattr(ctx.gateway, "writer_of", None)
                    _writer = _writer_of(tc["name"]) if callable(_writer_of) else None
                    with writer_scope(_writer):
                        result = await ctx.gateway.execute(tc["name"], tc["arguments"])
                    _v2_tools.append({"name": tc["name"],
                                      "args": Engine._safe_json(tc["arguments"]),
                                      "result": result})
                    ctx.bus.trace("gateway", "tool",
                                  f"rewrite {_rw}: {tc['name']} → {_json.dumps(result, ensure_ascii=False)[:120]}")
                    ctx.messages.append({"role": "tool", "tool_call_id": tc["id"],
                                         "content": _json.dumps(result, ensure_ascii=False)})
                _v2_text += "\n"
            ctx.round_text = _v2_text
            ctx.tool_log = ctx.tool_log + _v2_tools
            violations = detect_check_violation(ctx.round_text, _v2_tools)
        if violations:
            # 第 4 层放行：只留痕不惩罚（引擎不兜底掷骰/不接管叙事）
            ctx.bus.trace("engine", "warn",
                          f"检定未走引擎，AI 自编结果已放行（round={ctx.round_no} "
                          f"玩家输入={ctx.player_input[:50]} AI输出片段={ctx.round_text[:80]}）")
    ctx.rewrite_count += _rw


# [未注册 · 停用不删] 5.65 圆谎润色——
#   守卫链原序 5.5(0.0)→5.6(1.0)→5.65(2.0)；本环未注册到 round_guards，
#   运行时守卫链为 5.5(0.0)→5.6(1.0)。函数体保留不删（只停用不删）。
async def _retcon_polish_hook(ctx):
    """5.65 圆谎润色。

    【停用 · 不删】
    本函数未注册到 coc/default_services.build_stage_hooks() 的 round_guards
    注册表，无任何消费方，process_round 不再进入（ctx.services["retcon"]
    实例仍由 build_all 构造，仅不再被本 hook 消费）。源码/函数体/
    RetconWeaver 一律保留（只停用不删）。

    行为：检定成功 → LLM 圆谎合理化玩家行为。
    事实核查器前置拦截——冲突轮输入被覆盖 + 事实行注入，
    KP 按事实行叙事，本 hook 触发门通常不成立；结构上与门仍可达——
    KP 若无视事实行仍走「检定成功→source=exception 入栏」，门即成立。
    """
    if not ctx.fact_conflict or not ctx.round_text.strip() \
            or ctx.round_text.strip().startswith("//"):
        return
    _check_ok = any(t["name"] == "coc__check"
                    and t["result"].get("success") is True
                    for t in ctx.tool_log)
    _acq_ok = any(t["name"] == "gen__acquire_item"
                  and t["result"].get("status") == "registered"
                  for t in ctx.tool_log)
    if _check_ok and _acq_ok:
        # 文案经 ctx.messages_text（文案常量不在 game_loop 侧 import）
        yield {"type": "status", "text": ctx.messages_text["status_retcon_polishing"]}
        # 事实清单 = acquire 之后的新版（枪已入栏）；时间/地点/在场三行已含于完整清单。
        # 权限分配：程序只把"冲突+检定成功+登记成功"三事实对齐，检定技能选择与
        # 调用全由 AI 决定，零机制信号（对话历史承载）。
        _retcon_v2 = await ctx.services["retcon"].weave(
            ctx.fact_sheet_builder(ctx.state), ctx.pc_name, ctx.player_input,
            ctx.round_text.strip())
        if _retcon_v2.strip():
            ctx.round_text = _retcon_v2
        else:
            ctx.bus.trace("engine", "retcon_fallback",
                          f"圆谎降级保留原叙事（round={ctx.round_no}）")


# ======================================================
# 敏感词命中缓冲（本模块自持）
# ======================================================
# 核心侧零消费，不给 ModuleBus 留零消费的泛化通道。
# 模块级自持（生产一进程一 Engine 无跨实例共享；
# 轮内写入 → 轮末取走打印，不跨轮累积）。
_sensitive_buffer: list[dict] = []


def _trace_sensitive(hit: str, category: str, blocked: bool | None = None) -> None:
    """敏感词命中写入：写独立缓冲 _sensitive_buffer，
    **不占用业务 trace 位**（不进 trace[-40:]，前端轨迹面板默认无变化，
    需要时经 _current/_take_sensitive_buffer 单独查看）。
    仅命中时被调用——无命中不产生任何条目。字段为顶层可选字段：
    W 级命中 = sensitive_word_hit + sensitive_word_category（不阻断，无 blocked 键）；
    H 级命中 = 上述两字段 + blocked: true（阻断并重写，重写由轮末钩子执行）。"""
    entry = {"ts": _time.time(), "module": "sensitive_scan", "event": "hit",
             "detail": f"AI 输出命中 {category} 级敏感词：{hit}",
             "sensitive_word_hit": hit, "sensitive_word_category": category}
    if blocked:
        entry["blocked"] = True
    _sensitive_buffer.append(entry)


def _trace_sensitive_batch(round_no: int, hits: list[dict]) -> None:
    """轮末批量写入（决策内聚）：命中数超过 5 条时只写一条汇总，
    否则逐条写入。汇总条目形态：{round, total_hits, categories, sample}
    （categories 取值 hard/warn，与单条字段值域一致）。"""
    if len(hits) > 5:
        cats: list[str] = []
        for h in hits:
            if h["category"] not in cats:
                cats.append(h["category"])
        _sensitive_buffer.append(
            {"ts": _time.time(), "module": "sensitive_scan", "event": "summary",
             "detail": f"第 {round_no} 轮共命中 {len(hits)} 处，已汇总",
             "round": round_no, "total_hits": len(hits),
             "categories": cats, "sample": hits[0]["hit"]})
    else:
        for h in hits:
            _trace_sensitive(h["hit"], h["category"],
                             blocked=True if h["category"] == "hard" else None)


def _current_sensitive_buffer() -> list[dict]:
    """只读查看敏感词缓冲（需要时单独查看通道）。"""
    return list(_sensitive_buffer)


def _take_sensitive_buffer() -> list[dict]:
    """取走并清空敏感词缓冲（轮末日志输出后清空，不跨轮累积）。"""
    t = list(_sensitive_buffer)
    _sensitive_buffer.clear()
    return t


async def _sensitive_persist_hook(ctx):
    """轮末敏感词检测（在 pre_persist 相位执行）。

    开关 config.
    SENSITIVE_WORD_SCAN_ENABLED 默认关闭=零行为；只扫 AI 叙事全文
    round_text（单一入参；玩家输入与工具结构数据不扫——I 级规则），
    不做状态遍历。H 级命中：重写后入档——注意这是【事后清洗】而非
    【实时阻断】（delta 已流式发出不可追回，玩家当轮已见原始内容；
    重写仅保证存档与后续轮次 LLM 上下文干净）。命中记录写独立缓冲
    （_trace_sensitive_batch：>5 条自动汇总），不占业务 trace[-40:]；
    缓冲轮末以日志行输出（服务端控制台可查）后清空，不跨轮累积。

    词表：机制词表=scan 缺省（settings 直读）；26 蛇形模块名
    =实例知识，经 hard_modules 显式传（实例侧读 config 合法依赖）。

    相位：order=1.0（当前相位内唯一 COC 钩子，
    排序语义预留「实例改写类钩子（<1.0）先改写、敏感词扫描最后看终稿」，
    与 round_guards 0.0/1.0/2.0 三相保序同构）。回写经 ctx.round_text
    → leak 检查/history/display 全链不变。

    降级：相位钩子形态单钩子
    异常 → trace(hook_error) 留痕后跳过（_run_stage_hooks 降级哲学=宁可
    漏不可误）——纯字符串操作实际不可达。
    """
    import config  # 开关/实例词表运行时读（实例侧合法；测试可 patch，与 5.5 同款纪律）
    import json as _json
    if not config.SENSITIVE_WORD_SCAN_ENABLED or not ctx.round_text:
        return
    _hits = scan_sensitive_words(ctx.round_text,
                                 hard_modules=config.SENSITIVE_HARD_MODULES)
    if _hits:
        _trace_sensitive_batch(ctx.round_no, _hits)
        if any(h["category"] == "hard" for h in _hits):
            ctx.round_text = mask_hard_hits(
                ctx.round_text, hard_modules=config.SENSITIVE_HARD_MODULES)
        _sbuf = _take_sensitive_buffer()
        print(f"[sensitive_scan] round={ctx.round_no} hits={len(_hits)} "
              f"buffer={_json.dumps(_sbuf, ensure_ascii=False)}", flush=True)
