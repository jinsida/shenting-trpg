/* 右侧数据区容器：三书签横向排列，共享同一内容面板；
   标签 = 角色卡 / 物品栏 / 历史记录，下方内容随标签切换。
   v-show 保持三面板挂载态（笔记输入/滚动位不因切换丢失）；切到标签即清该标签小圆点（已读）。 */
"use strict";

const SidePanel = {
  name: "SidePanel",
  setup() {
    function pick(tab) {
      store.sideTab = tab;
      store.badges[tab] = false;
    }
    return { store, pick };
  },
  template: `
  <div class="side-panel">
    <div class="side-tabs">
      <button class="stab" :class="{ active: store.sideTab==='char' }" @click="pick('char')">
        角色卡<span v-if="store.badges.char" class="badge-dot"></span></button>
      <button class="stab" :class="{ active: store.sideTab==='inv' }" @click="pick('inv')">
        物品栏<span v-if="store.badges.inv" class="badge-dot"></span></button>
      <button class="stab" :class="{ active: store.sideTab==='hist' }" @click="pick('hist')">
        历史记录<span v-if="store.badges.hist" class="badge-dot"></span></button>
    </div>
    <div class="side-body">
      <char-panel v-show="store.sideTab==='char'" />
      <inv-panel v-show="store.sideTab==='inv'" />
      <hist-panel v-show="store.sideTab==='hist'" />
    </div>
  </div>`,
};
