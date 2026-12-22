/* 全局响应式 store */
"use strict";

/* COC 九属性中英文映射（九宫格/角色卡 label 用）。
   键名（英文）是后端唯一事实来源（rules_engine 掷骰/存档/API），此表仅前端展示层映射；
   未知键回退只显英文（防御未来扩展）。 */
const ATTR_NAMES = {
  STR: "力量", CON: "体质", SIZ: "体型",
  DEX: "敏捷", APP: "外貌", INT: "智力",
  POW: "意志", EDU: "教育", LUK: "幸运",
};

const store = Vue.reactive({
  /* ---- 会话（旧 state.sessionId / busy）---- */
  sessionId: null,
  busy: false,

  /* ---- 创卡（attrs / rollMeta）---- */
  attrs: {},
  rollMeta: {},

  /* ---- UI ---- */
  thinking: "",        // status 行文本（旧 statusEl 生命周期 → 数据化）
  currentView: "home", // router.js 回写
  /* 顶栏引擎徽标三态（旧 init L8-17）：checking | mock | real | offline */
  engineStatus: "checking",
  engineModel: "",

  /* ---- 消息流（DOM 副作用 → 数据化）----
     项形态：{type: "user"|"ai"|"status"|"tool", text, who?, ooc?, toolName?, toolArgs?, toolResult?, streaming?}
     （ooc：user 消息 // 开头场外发言标记，runRound/回放双路经 splitOocLines 唯一判定写入） */
  messages: [],

  /* ---- 角色卡（round_end state 直存；数据源）---- */
  charCard: null,

  /* ---- 三书签数据区（固定左右两栏）----
     sideTab：右侧数据区当前标签 char|inv|hist（三标签共享同一内容面板）
     badges：新物品/新实体登记/新线索 → 对应标签小圆点（切到该标签即清零=已读） */
  sideTab: "char",
  badges: { char: false, inv: false, hist: false },

  /* ---- 玩家自由笔记（历史记录标签下半；纯前端 localStorage 持久化，main.js 接线）---- */
  notes: [],

  /* ---- KP 分身列表（localStorage trpg_kps，main.js 接线）----
     创建/编辑唯一入口 = 设置页 KP 管理；新建模组页【选择KP】只读单选；
     内置 4 分身（出厂种子）不可删除，保证选择面恒有缺省项。 */
  kps: [],

  /* ---- 模式切换（classic|immersive）----
     默认 classic；开局快照入新局 / 读档恢复存档时点（meta.mode）；
     渲染门收敛 shouldRenderCard 单点（api.js），切换不追溯已渲染卡片。 */
  mode: "classic",

  /* ---- 骰子交棒 ----
     KP 调用 coc__offer_dice 后本轮结束，SSE 发 check_request：前端把骰子摆到屏幕
     正中（dicePending），玩家点「掷」→ POST /api/check/resolve → check_resolved
     （骰点数字/成败）→ 模态收起 → 同一 SSE 流里自动开下一轮（叙事接着写）。
     diceBusy：请求在途（防双击重复掷）；同一 request_id 幂等（后端也幂等）。 */
  dicePending: null,
  diceResult: null,
  diceBusy: false,

  /* ---- 块四：测试协议与数据授权（真值在服务端 config/user_consents.json，store 仅镜像）----
     termsAccepted：服务端 terms_accepted 镜像（GET /api/user/consent，设置页读取）。 */
  termsAccepted: false,     // 服务端 terms_accepted 镜像（GET /api/user/consent）
  consent: { anonymous_stats: false, content_review: false },
});

/* ---- 流式渲染限频（delta 高频写 rAF 缓冲，统一提交 reactive）----
   delta 先入缓冲，每帧提交一次（避免逐 delta 直改 DOM）。 */
let streamTarget = null;  // 当前流式消息（store.messages 内 reactive 引用；封口后置 null）
let streamText = "";      // 缓冲全文
let streamScheduled = false;
/* rAF 节流 tick：view-game watch 它触发滚底 */
const streamTick = Vue.ref(0);

function streamAppend(chunk) {
  streamText += chunk;
  scheduleStreamFlush();
}

function scheduleStreamFlush() {
  if (streamScheduled) return;
  streamScheduled = true;
  /* 16ms 定时器限频（≈60fps）。注：headless 浏览器 rAF 不按 vsync 触发，
     会把整个流式缓冲堆成一次提交——故用 setTimeout。 */
  setTimeout(() => {
    streamScheduled = false;
    streamFlush();
    streamTick.value++;
  }, 16);
}

/* 强制提交缓冲（tool 封口/done/finally 兜底前必调） */
function streamFlush() {
  if (streamTarget) streamTarget.text = streamText;
}

/* 封口当前流式消息（tool 分支断气泡） */
function streamSeal() {
  streamFlush();
  if (streamTarget) { streamTarget.streaming = false; streamTarget = null; }
}
