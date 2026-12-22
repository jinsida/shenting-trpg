/* 角色卡面板（上半 PC 属性/数值/状态 + 下半关系栏）
   数据源 = store.charCard（round_end state 单源；状态栏与视图两处同源）视图侧。
   姓名行下 traits 只读 chips（.skill-chip 复用零新 CSS；空数组/旧档 undefined 整行卸载，
   pc.traits || [] 兜底）。
   数据面：姓名/元信息/HP/SAN/时间/回合/已见实体/状态/技能九项全保留；
   物品移至物品栏标签。 */
"use strict";

const CharPanel = {
  name: "CharPanel",
  setup() {
    const card = Vue.computed(() => store.charCard || {});
    const pc = Vue.computed(() => card.value.pc || {});
    const attrs = Vue.computed(() => card.value.attributes || {});
    const skills = Vue.computed(() => card.value.skills || {});
    const npcs = Vue.computed(() => card.value.npcs || []);
    const traits = Vue.computed(() => pc.value.traits || []);   // core.traits 会话级透出

    /* bar 语义与 view-game 状态栏同式（max>0 钳制 [0,100]，pct<=30 加 low） */
    function barPct(cur, max) {
      return max > 0 ? Math.max(0, Math.min(100, (cur / max) * 100)) : 0;
    }
    function barLow(cur, max) { return barPct(cur, max) <= 30; }

    return { store, card, pc, attrs, skills, npcs, traits, barPct, barLow, ATTR_NAMES };
  },
  template: `
  <div class="char-panel">
    <!-- 上半：PC 属性/数值/状态 -->
    <div class="panel-half char-upper">
      <div v-if="!store.charCard" class="empty-hint">尚未开局——开始探险后此处显示角色数据。</div>
      <template v-else>
        <div class="cp-name-row">
          <b class="cp-name">{{ pc.name || '—' }}</b>
          <span class="cp-meta">{{ pc.age ?? '?' }} 岁 · {{ pc.gender || '?' }}</span>
        </div>
        <!-- 只读性格 chips（.skill-grid 容器复用=间距零新 CSS；空档整行卸载） -->
        <div class="skill-grid cp-traits" v-if="traits.length" data-test="cpTraits">
          <span v-for="t in traits" :key="t" class="skill-chip">{{ t }}</span>
        </div>
        <div class="cp-status-row">
          <span class="status-pill">{{ pc.status || '—' }}</span>
          <span class="cp-meta2">{{ card.time || '—' }}</span>
        </div>
        <div class="cp-bars">
          <div class="sb-item"><label>HP</label><div class="bar"><i :style="{width: barPct(pc.hp, pc.hp_max)+'%'}" :class="{low: barLow(pc.hp, pc.hp_max)}"></i></div><b>{{ pc.hp ?? 0 }}/{{ pc.hp_max ?? 0 }}</b></div>
          <div class="sb-item"><label>SAN</label><div class="bar"><i :style="{width: barPct(pc.san, pc.san_max)+'%'}" :class="{low: barLow(pc.san, pc.san_max)}"></i></div><b>{{ pc.san ?? 0 }}/{{ pc.san_max ?? 0 }}</b></div>
          <div class="sb-item"><label>MP</label><b>{{ pc.mp ?? '—' }}</b></div>
        </div>
        <div class="sec-title">属性</div>
        <div class="attr-grid cp-attrs">
          <div v-for="(v, k) in attrs" :key="k" class="attr-cell"><label>{{ k }}{{ ATTR_NAMES[k] ? "（" + ATTR_NAMES[k] + "）" : "" }}</label><b>{{ v }}</b></div>
          <div v-if="!Object.keys(attrs).length" class="empty-hint">暂无属性数据</div>
        </div>
        <div class="sec-title">技能</div>
        <div class="skill-grid cp-skills">
          <span v-for="(v, k) in skills" :key="k" class="skill-chip" :class="{ occ: v >= 50 }">{{ k }} {{ v }}</span>
          <span v-if="!Object.keys(skills).length" class="empty-hint">暂无技能数据</span>
        </div>
        <div class="cp-kv"><span>第 {{ card.round ?? 0 }} 回合</span><span>已见实体 {{ card.entity_count ?? 0 }}</span></div>
      </template>
    </div>

    <!-- 下半：关系栏（NPC 及关系；relation 值字段占位，逻辑挂 contact_log） -->
    <div class="panel-half char-lower">
      <div class="sec-title">关系栏</div>
      <div v-if="!npcs.length" class="empty-hint">尚未结识任何人。</div>
      <div v-for="(n, i) in npcs" :key="i" class="npc-card">
        <div class="npc-head"><b class="npc-name">{{ n.name }}</b><span class="npc-rel">{{ n.relation || '关系待沉淀' }}</span></div>
        <div class="npc-brief">{{ n.brief || '' }}</div>
        <div v-if="n.tags && n.tags.length" class="npc-tags"><span v-for="(t, j) in n.tags" :key="j" class="npc-tag">{{ t }}</span></div>
      </div>
    </div>
  </div>`,
};
