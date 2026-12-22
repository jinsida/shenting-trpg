/* 启动器：组件注册 + 路由 + 引擎徽标 */
"use strict";

const app = Vue.createApp(AppShell);
app.component("view-home", ViewHome);
app.component("view-new", ViewNew);
app.component("view-game", ViewGame);
app.component("role-cards", RoleCards);
app.component("view-chars", ViewChars);   // 角色档案馆
app.component("view-mods", ViewMods);     // 模组档案馆
app.component("view-settings", ViewSettings);
/* 三书签数据区四组件 */
app.component("char-panel", CharPanel);
app.component("inv-panel", InvPanel);
app.component("hist-panel", HistPanel);
app.component("side-panel", SidePanel);

/* 玩家自由笔记 localStorage 持久化（历史记录标签下半；key 固定，跨会话保留） */
try { store.notes = JSON.parse(localStorage.getItem("trpg_notes") || "[]") || []; } catch { store.notes = []; }
Vue.watch(() => store.notes,
  n => { try { localStorage.setItem("trpg_notes", JSON.stringify(n)); } catch {} },
  { deep: true });

/* KP 分身 localStorage 持久化（key 固定 trpg_kps）。
   内置 4 分身 = 出厂种子（不可删除）；
   创建/编辑唯一入口 = 设置页 KP 管理；【选择KP】只读单选。 */
const KP_SEEDS = [
  { id: "kp_normal",   name: "普通", desc: "标准守秘人：规则与氛围并重，检定公正，节奏平稳。", builtin: true },
  { id: "kp_generous", name: "慷慨", desc: "线索给得大方，检定尺度放宽，优先让故事推进顺畅。", builtin: true },
  { id: "kp_cautious", name: "谨慎", desc: "强调风险与后果，危险信号提示更勤，失败代价更重。", builtin: true },
  { id: "kp_silent",   name: "沉默", desc: "少描写、多留白，回应简洁冷峻，把想象空间留给玩家。", builtin: true },
];
try {
  const savedKps = JSON.parse(localStorage.getItem("trpg_kps") || "null");
  store.kps = Array.isArray(savedKps) && savedKps.length ? savedKps : KP_SEEDS.slice();
} catch { store.kps = KP_SEEDS.slice(); }
Vue.watch(() => store.kps,
  k => { try { localStorage.setItem("trpg_kps", JSON.stringify(k)); } catch {} },
  { deep: true });

/* 启动：组件与路由就绪后直接进入应用。 */
function __boot() {
  initRouter();
  app.mount("#app");
  initEngineBadge();
}

// 启动即进入应用。
__boot();
