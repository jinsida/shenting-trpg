/* 物品栏面板（上半物品列表 + 下半法术/禁忌知识/禁书）
   物品数据源 = store.charCard.pc.possessions（trunk__add_possession / gen__acquire_item 落卡）。
   法术/禁忌知识/禁书：后端暂无落卡字段——结构定死 + 空态占位 + 前向兼容读取
   （pc.spells / pc.forbidden / pc.tomes 将来落卡即亮，零前端改动）。 */
"use strict";

const InvPanel = {
  name: "InvPanel",
  setup() {
    const items = Vue.computed(() => (store.charCard && store.charCard.pc && store.charCard.pc.possessions) || []);
    const spells = Vue.computed(() => (store.charCard && store.charCard.pc && store.charCard.pc.spells) || []);
    const forbidden = Vue.computed(() => (store.charCard && store.charCard.pc && store.charCard.pc.forbidden) || []);
    const tomes = Vue.computed(() => (store.charCard && store.charCard.pc && store.charCard.pc.tomes) || []);
    return { store, items, spells, forbidden, tomes };
  },
  template: `
  <div class="inv-panel">
    <!-- 上半：物品列表 -->
    <div class="panel-half inv-upper">
      <div class="sec-title">物品</div>
      <div v-if="!items.length" class="empty-hint">背包空空如也。</div>
      <div v-for="(it, i) in items" :key="i" class="inv-item"><span class="inv-ico">🎒</span>{{ it }}</div>
    </div>

    <!-- 下半：法术 / 禁忌知识 / 禁书（三段定死，空态占位） -->
    <div class="panel-half inv-lower">
      <div class="sec-title">法术</div>
      <div v-if="!spells.length" class="empty-hint">尚未习得任何法术。</div>
      <div v-for="(s, i) in spells" :key="'s'+i" class="inv-item"><span class="inv-ico">✦</span>{{ s }}</div>
      <div class="sec-title">禁忌知识</div>
      <div v-if="!forbidden.length" class="empty-hint">尚未触及禁忌。</div>
      <div v-for="(f, i) in forbidden" :key="'f'+i" class="inv-item"><span class="inv-ico">👁</span>{{ f }}</div>
      <div class="sec-title">禁书</div>
      <div v-if="!tomes.length" class="empty-hint">未曾翻阅禁书。</div>
      <div v-for="(t, i) in tomes" :key="'t'+i" class="inv-item"><span class="inv-ico">📖</span>{{ t }}</div>
    </div>
  </div>`,
};
