/* App 根组件：全局顶栏 + 路由分发
   徽标三态：mock / real / offline（+checking 过渡态）
   导航高亮跟随；游戏中（#/game）顶栏收窄为「返回 + 快捷状态」
   顶栏诊断链接隐藏
   顶栏快捷模式 chip ×2（双入口之顶栏位：常规导航 + 游戏收窄栏）
   视图分发 +view-chars（角色档案馆）+view-mods（模组档案馆） */
"use strict";

const AppShell = {
  name: "AppShell",
  computed: {
    store() { return store; },
    modeLabel() { return store.mode === "immersive" ? "沉浸" : "经典"; },
  },
  methods: {
    /* 顶栏快捷切换（渲染门只管新事件，切换不追溯已渲染卡片） */
    toggleMode() { store.mode = store.mode === "immersive" ? "classic" : "immersive"; },
  },
  template: `
  <header id="topbar">
    <div class="brand">
      <span class="brand-mark">◈</span>
      <div>
        <div class="brand-title">深庭·叙事引擎</div>
        <div class="brand-sub" id="engineMode">
          <span v-if="store.engineStatus==='checking'">检测引擎中…</span>
          <span v-else-if="store.engineStatus==='mock'">LLM：<span class="mock">Mock 演练模式</span>（未配置 API Key）</span>
          <span v-else-if="store.engineStatus==='real'">LLM：真实 API · {{ store.engineModel }}</span>
          <span v-else>引擎未连接</span>
        </div>
      </div>
    </div>

    <!-- 常规导航（非游戏视图）；诊断链接已隐藏 -->
    <nav class="top-nav" v-if="store.currentView!=='game'">
      <a href="#/home" :class="{active: store.currentView==='home'}">主页</a>
      <a href="#/game" :class="{active: store.currentView==='game'}">游戏</a>
      <a href="#/settings" :class="{active: store.currentView==='settings'}">设置</a>
      <button class="btn btn-mode" @click="toggleMode" title="切换经典/沉浸模式（存档会记住当前选择）"
              data-test="topModeBtn">{{ modeLabel }}模式</button>
    </nav>

    <!-- 游戏中收窄形态（返回 + 快捷状态 + 模式快捷） -->
    <div class="game-topbar" v-else-if="store.currentView==='game'">
      <a href="#/home" class="btn-back">← 主页</a>
      <span class="game-quick" v-if="store.charCard">
        第 {{ store.charCard.round ?? 0 }} 回合 · {{ store.charCard.time || '—' }}
      </span>
      <button class="btn btn-mode" @click="toggleMode" title="切换经典/沉浸模式"
              data-test="gameModeBtn">{{ modeLabel }}模式</button>
    </div>
  </header>
  <!-- game-mode：#/game 固定高内滚（输入框钉底，chatScroll 内部滚动） -->
  <main id="view-root" :class="{ 'game-mode': store.currentView==='game' }">
    <view-home v-if="store.currentView==='home'" />
    <view-new v-else-if="store.currentView==='new'" />
    <view-game v-else-if="store.currentView==='game'" />
    <view-chars v-else-if="store.currentView==='chars'" />
    <view-mods v-else-if="store.currentView==='mods'" />
    <view-settings v-else-if="store.currentView==='settings'" />
  </main>`,
};
