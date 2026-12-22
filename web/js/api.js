/* API 层：fetch 封装 + SSE 消费 + 卡片渲染单点 + OOC 唯一判定 */
"use strict";

/* ---- fetch 封装 ---- */
async function api(method, url, body) {
  const opt = { method, headers: { "Content-Type": "application/json" } };
  if (body) opt.body = JSON.stringify(body);
  const res = await fetch(url, opt);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw new Error(msg);
  }
  return res.json();
}

/* ---- 卡片渲染单点（三渲染位统一；沉浸模式在此接入）----
   沉浸=不渲染任何工具卡片（检定结果融入叙事，仅显示层，注入零改动）；
   渲染位①实时 SSE（下方 handleEvent）②读档回放（view-mods）均经此门；位③=透明时刻预留。
   经典模式仅亮 🎲检定（coc__ 前缀）与 ⏳时间推进（gen__advance_time）；
   📌登记实体与其余 gen__ 前缀、trunk__ 前缀卡不再渲染（与后端三档白名单配套：徽标事件仅名字过网）。 */
function shouldRenderCard(toolName) {
  if (store.mode === "immersive") return false;
  const n = String(toolName || "");
  return n.startsWith("coc__") || n === "gen__advance_time";
}

/* ---- 六工具映射 ---- */
const TOOL_META = {
  "coc__check":            { icon: "🎲", title: "技能检定" },
  "coc__san_check":        { icon: "🎲", title: "理智检定" },
  "coc__offer_dice":       { icon: "🎲", title: "检定" },
  "gen__register_entity":  { icon: "📌", title: "登记实体" },
  "gen__advance_time":     { icon: "⏳", title: "时间推进" },
  "trunk__change_hp":      { icon: "❤️", title: "HP 结算" },
  "trunk__add_possession": { icon: "🎒", title: "获得物品" },
};

/* ---- 成功等级四级着色 ---- */
function levelClass(lvl) {
  if (!lvl) return "";
  if (lvl === "大成功") return "lvl-crit";
  if (lvl === "失败大") return "lvl-fumble";
  if (lvl.includes("成功")) return "lvl-pass";
  return "lvl-fail";
}

/* ---- 时间推进卡世界内转写 ----
   渲染契约：advanced=true → "时间推进了——{时间消耗描述}"；
             advanced=false → "时间未推进——{原因描述}"。
   描述槽优先级：reason（AI 的世界内原话，剥离开发术语词段）→ note 闭集转写
   （note 值域 = time_flow.py 程序常量八分支）→ 通用世界内兜底。
   纯展示：只读 toolArgs/toolResult，不写不消费——结构化数据仍在消息体内
   供程序侧使用（后端发送数据零改动）。错误轮（result.error）不进此路，
   模板层回退原卡片链（✖ 错误行语义不变）。 */
const TIME_DEV_SEG = /短距离移动|连续短行动|中距离移动|长距离移动|实质行动|不消耗|时段|action_type|advance_time|叙事理由|brief|substantial|long_travel|reason/i;
const TIME_DEV_NOTE = /时段|短距离|连续短行动|中距离|长距离|实质行动|不消耗|action_type|advance_time|叙事理由|调用|报告|轮次|brief|substantial|long_travel|reason/i;

function timeReason(raw) {
  return String(raw || "")
    .split(/[,，、;；]+/)
    .map(s => s.trim())
    .filter(s => s && !TIME_DEV_SEG.test(s))
    .join("，")
    .replace(/[。，、；\s]+$/, "")
    .slice(0, 40);              // 单行卡护栏：超长 reason 截断
}

function timeCardText(m) {
  const args = (m && m.toolArgs) || {};
  const res = (m && m.toolResult) || {};
  const note = String(res.note || "");
  const reason = timeReason(args.reason);
  if (res.advanced === true) {
    let desc;
    if (note.includes("长途旅行完成"))          // long_travel 第二段
      desc = reason ? `${reason}，长途旅行终于完成。` : "长途旅行终于完成。";
    else if (note.includes("长距离移动共消耗"))  // long_travel 第一段（AI 指令语剥离）
      desc = reason ? `${reason}；旅途漫漫，时间走完一程，余下的路仍在前方。`
                    : "旅途漫漫，时间走完一程，余下的路仍在前方。";
    else if (reason)                           // substantial（AI 原话优先）
      desc = `${reason}，一段时光就此流过。`;
    else if (res.now)                          // 无 reason 时用同源时间行
      desc = `时光流过，已至${res.now}。`;
    else if (note && !TIME_DEV_NOTE.test(note))
      desc = note;                             // note 本身已是世界内语言 → 直接用
    else
      desc = "一段时光悄然流过。";
    return `时间推进了——${desc}`;
  }
  let desc;
  if (note.includes("需要叙事理由") || res.rejected === true)
    desc = "远行不是小事，总得说清要去哪儿、为何而去。";
  else if (note.includes("本轮时间已推进"))     // 单轮护栏
    desc = "时间刚刚走过一程，暂且停驻。";
  else if (note.includes("时间未变化"))
    desc = "时间如常，未显波澜。";
  else if (reason)                             // brief（用户例形态：你只是……）
    desc = `你只是${reason}。`;
  else if (note && !TIME_DEV_NOTE.test(note))
    desc = note;                               // note 本身已是世界内语言 → 直接用
  else
    desc = "不过是些琐碎小事，时间如常。";
  if (note.includes("长途旅途")) desc += "而那段远行，还悬在半途。";   // brief 带未完长途尾巴
  return `时间未推进——${desc}`;
}

/* ---- OOC 行解析（唯一判定路径）----
   规则：仅行首 "//" 前缀命中；"//" 单独成行不判 OOC（对齐 config.py：
   分隔符违规非 OOC）；无正则/无子串/无标记位；仅作用于 AI 消息（调用方保证）。 */
function splitOocLines(text) {
  return String(text).split("\n").map(line => ({
    ooc: line.startsWith("//") && line.trim() !== "//",
    text: line,
  }));
}

/* ---- replace 清屏锚 ----
   scope=round 需区分「本轮 KP 草稿气泡」与历史消息：用 runRound 作用域
   的 aiEls 数组逐一登记，store 模型下改为轮始消息下标锚（runRound 每轮刷新），
   handleEvent 的 replace case 只清锚后 AI 气泡（who!=='系统'，只
   登记 KP 草稿泡同构）。 */
let roundAiStart = 0;

/* ---- SSE 消费（事件→store 动作逐条映射）---- */
async function runRound(text) {
  if (store.busy) return;
  store.busy = true;
  roundAiStart = store.messages.length;   // replace 清屏锚：本轮消息起点
  /* 骰子交棒：玩家在“等骰子”时又说了一句 → 放弃这一颗（模态收起；
     服务端 process_round 同口径作废 pending，不自动掷）。 */
  store.dicePending = null;
  store.diceResult = null;
  if (text !== "__START__") store.messages.push({ type: "user", text, ooc: splitOocLines(text)[0].ooc });
  store.thinking = "KP 思考中…";
  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: store.sessionId, message: text, mode: store.mode }),
    });
    if (!res.ok || !res.body) throw new Error("连接失败");
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        if (!part.startsWith("data: ")) continue;
        const __ev = JSON.parse(part.slice(6));
        handleEvent(__ev);
      }
    }
  } catch (e) {
    store.thinking = "";
    store.messages.push({ type: "ai", who: "系统", text: "⚠ 连接中断：" + e.message });
  } finally {
    /* 流式封口：finally 兜底 */
    streamSeal();
    streamTick.value++;
    store.thinking = "";
    store.busy = false;
  }
}

/* ---- 骰子交棒 ----
   服务端协议：KP 调 coc__offer_dice → 本轮结束 → SSE check_request；
   玩家点「掷」→ POST /api/check/resolve → 服务端掷骰 → SSE 先 check_resolved
   （数字/成败）再自动开下一轮（结果作为 user 消息注入，叙事接着写）。
   同一 request_id 幂等：重复点只回放 JSON（replayed:true），不开新轮。
   diceTimer：结果在模态里停留 ~1.4s 后收起（让玩家看清点数再回到叙事）。 */
let diceTimer = null;

function diceCloseSoon() {
  if (diceTimer) clearTimeout(diceTimer);
  diceTimer = setTimeout(() => {
    store.dicePending = null;
    store.diceResult = null;
    diceTimer = null;
  }, 1400);
}

async function resolveDice() {
  const p = store.dicePending;
  if (!p || !store.sessionId || store.diceBusy) return;
  store.diceBusy = true;
  store.thinking = "";
  try {
    const res = await fetch("/api/check/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: store.sessionId, request_id: p.request_id }),
    });
    if (!res.ok) {
      let msg = "掷骰失败";
      try { msg = (await res.json()).detail || msg; } catch {}
      throw new Error(msg);
    }
    const ctype = String(res.headers.get("content-type") || "");
    if (ctype.indexOf("application/json") >= 0) {
      /* 幂等重放（同一 request_id 已掷过）：只回放结果，不开新轮 */
      const ev = await res.json();
      handleEvent(ev);
      return;
    }
    /* SSE：check_resolved → 自动下一轮（解析与 runRound 同款） */
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split("\n\n");
      buf = parts.pop();
      for (const part of parts) {
        if (!part.startsWith("data: ")) continue;
        const __ev = JSON.parse(part.slice(6));
        handleEvent(__ev);
      }
    }
  } catch (e) {
    store.thinking = "";
    store.messages.push({ type: "ai", who: "系统", text: "⚠ 掷骰失败：" + e.message });
    /* 失败不吞模态：还原可重试（服务端 pending 未消费时前端必须还能再点一次） */
    store.diceResult = null;
  } finally {
    streamSeal();
    streamTick.value++;
    store.thinking = "";
    store.diceBusy = false;
  }
}

function handleEvent(ev) {
  switch (ev.type) {
    case "status":
      store.thinking = ev.text;
      break;
    case "delta": {
      /* 旧：el 失效（被 tool 封口）则新起气泡；新版 streamTarget===null 即新起 */
      if (!streamTarget) {
        store.thinking = "";  // 旧：首个 delta 到达时 status 行 remove
        const m = Vue.reactive({ type: "ai", who: "KP", text: "", streaming: true });
        store.messages.push(m);
        streamTarget = m;
        streamText = ev.text;
        scheduleStreamFlush();
      } else {
        streamAppend(ev.text);
      }
      break;
    }
    case "replace": {
      /* replace 事件处理：scope=round → 整轮丢弃旧草稿：移除本轮全部 KP 气泡，只留后续定稿；
         默认（bubble）→ 当前气泡置为 ev.text（截断句界裁齐同步/清空待重写）。 */
      if (ev.scope === "round") {
        streamTarget = null; streamText = "";   // 弃流式缓冲（挂起 flush 对空 target 无害）
        for (let i = store.messages.length - 1; i >= roundAiStart; i--) {
          const m = store.messages[i];
          if (m && m.type === "ai" && m.who !== "系统") store.messages.splice(i, 1);
        }
        if (ev.text) {   // 载文 replace：清屏后新起定稿气泡，后续 delta 续接
          store.thinking = "";
          const m = Vue.reactive({ type: "ai", who: "KP", text: ev.text, streaming: true });
          store.messages.push(m);
          streamTarget = m; streamText = ev.text;
          streamTick.value++;
        }
        break;
      }
      {  // 默认（bubble）：当前气泡置为 ev.text
        if (!ev.text && !streamTarget) break;   // 无气泡且空文 = 无可清，静默
        if (!streamTarget) {
          store.thinking = "";
          const m = Vue.reactive({ type: "ai", who: "KP", text: "", streaming: true });
          store.messages.push(m);
          streamTarget = m;
        }
        streamText = ev.text;
        streamFlush();
        streamTick.value++;
      }
      break;
    }
    case "tool": {
      /* 封口当前气泡 + renderToolCard */
      streamSeal();
      store.thinking = "";
      /* stub 事件（后端仅名字过网喂徽标）不渲染卡片——无 args/result 可渲；
         徽标点亮不经过渲染门（小圆点语义） */
      if (shouldRenderCard(ev.name) && !ev.stub) {
        store.messages.push({
          type: "tool", toolName: ev.name,
          toolArgs: ev.args || {}, toolResult: ev.result,
        });
      }
      /* 小圆点（新物品/新线索 → 对应标签小圆点；
         切到该标签即清零=已读，side-panel pick 内完成） */
      if (ev.name === "trunk__add_possession" || ev.name === "gen__acquire_item") {
        store.badges.inv = true;
      } else if (ev.name === "gen__register_entity") {
        store.badges.char = true;   // 新实体登记 → 关系栏有新面孔
      } else if (ev.name === "gen__register_content") {
        store.badges.hist = true;   // 新内容记录（线索）→ 历史记录
      }
      break;
    }
    case "round_end":
      store.thinking = "";
      store.charCard = ev.state;
      break;
    case "check_request": {
      /* 骰子交棒：本轮在“把骰子交给玩家”处结束 → 中央模态。
         同一 request_id 不重复插卡（幂等）；模态期间输入框照旧（玩家也可能选择
         不掷、直接说别的——那会作废 pending，见服务端 process_round）。 */
      streamSeal();
      store.thinking = "";
      store.diceResult = null;
      const rid = ev.request_id || "";
      const dup = store.messages.some(m => m.type === "tool" &&
        m.toolName === "coc__offer_dice" && m.toolResult && m.toolResult.request_id === rid);
      if (!dup) {
        store.messages.push(Vue.reactive({
          type: "tool", toolName: "coc__offer_dice",
          toolArgs: { skill: ev.skill, difficulty: ev.difficulty, count: ev.count, reason: ev.reason },
          toolResult: { status: "awaiting_player_roll", request_id: rid,
                        target: ev.target, base_skill: ev.base_skill },
        }));
      }
      store.dicePending = {
        request_id: rid, skill: ev.skill || "", difficulty: ev.difficulty || "常规",
        count: ev.count || 1, reason: ev.reason || "",
        target: ev.target, base_skill: ev.base_skill, round: ev.round,
      };
      break;
    }
    case "check_resolved": {
      /* 骰点结果：模态里显示数字/成败，同一张 dice 卡补成结果（读档回放形态一致） */
      store.diceResult = ev;
      for (let i = store.messages.length - 1; i >= 0; i--) {
        const m = store.messages[i];
        if (m && m.type === "tool" && m.toolName === "coc__offer_dice" &&
            m.toolResult && m.toolResult.request_id === ev.request_id) {
          m.toolResult = Object.assign({}, ev, { status: "resolved" });
          break;
        }
      }
      diceCloseSoon();
      break;
    }
    case "error":
      store.thinking = "";
      store.messages.push({ type: "ai", who: "系统", text: "⚠ " + ev.message });
      break;
    case "notice": {
      /* T1.4a 可见告警：strict_commit 文本声称未对账 → 一条系统消息。
         服务端在 done 之后追加；仍先封口流式气泡，避免系统消息与后续 delta 交叉。
         复用既有系统消息形态（type=ai + who=系统；error 分支同款），不新增消息类型。 */
      streamSeal();
      store.thinking = "";
      store.messages.push({ type: "ai", who: "系统", text: ev.text || "" });
      break;
    }
    case "done":
      streamSeal();
      store.thinking = "";
      break;
  }
}

/* ---- 引擎徽标（三态）---- */
async function initEngineBadge() {
  try {
    const cfg = await api("GET", "/api/config");
    store.engineStatus = cfg.mock ? "mock" : "real";
    store.engineModel = cfg.model || "";
  } catch {
    store.engineStatus = "offline";
  }
}
