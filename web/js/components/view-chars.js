/* 角色档案馆（主菜单第2项承接，#/chars）——三层结构
   数据源：store.charCard 会话级只读映射（round_end state_summary 回写）；
   无会话 / 无 PC → 空态「暂无角色档案」零操作按钮。
   会话级生命周期：刷新 / 读档前为空——hint 明示，跨会话角色档案需 /api 契约增量。
   详情页 = 十字段（只读档案，无操作按钮区）：
     姓名 / 属性（attr-grid 复用）/ 衍生（HP·MP·SAN）/ 技能（skill-chip 复用）/
     精神状态（SAN bar 复用 + 状态字）/ 物品（possessions）/ 关系（npc-card 复用）/
     性格 / 背景 / 经历（bg 三段前缀解析）/ 属性来源（store.rollMeta 透传）。
   bg 三段解析：创卡页 bgSummary 合成「性格：…\n身份背景：…\n过往经历：…」——按行前缀拆三段；
   无任何前缀（旧档/自由格式）→ 整段归「背景」；缺段占位「—」（dim 样式，非空白）。
   性格栏互斥双源三态：charF_persona 值区
   traits chips 优先（新档主通道，core.traits 会话级透出）→ bg「性格：」行解析回退
   （旧档现状零变化）→ 「—」dim 占位（新档未填 traits 现状零变化）。互斥不双显。
   属性来源：store.rollMeta（view-new 开局透传）；无值 → 「—（本次会话无掷骰记录）」。
   样式：role-card-* 通用段（三界面共用）+ char-panel 系复用，零新增结构类。
   新建卡固定末位（有卡态 charList 尾部 / 空态
   charNewList 单卡），点击直达 #/new（不记录滚动、不进详情）；rc-new 虚线变体。 */
"use strict";

const ViewChars = {
  name: "ViewChars",
  setup() {
    const { ref, computed, nextTick } = Vue;
    const selId = ref("");
    const listScroll = ref(0);   // 列表滚动位置记忆

    /* ---- 数据源：charCard 会话级 ---- */
    const card = computed(() => store.charCard || null);
    const pc = computed(() => (card.value && card.value.pc) || null);
    const hasPc = computed(() => !!(pc.value && Object.keys(pc.value).length));
    const attrs = computed(() => (card.value && card.value.attributes) || {});
    const skills = computed(() => (card.value && card.value.skills) || {});
    const npcs = computed(() => (card.value && card.value.npcs) || []);
    const items = computed(() => (pc.value && pc.value.possessions) || []);
    const status = computed(() => (pc.value && pc.value.status) || "—");
    const traits = computed(() => (pc.value && pc.value.traits) || []);   // 性格标签（旧档 undefined → []）

    /* ---- 列表层：单卡 / 空态 ---- */
    /* 「+ 新建调查员」固定末位（有卡态/空态均在场）；点击 → #/new */
    const newItems = [{ id: "__new", name: "+ 新建调查员", anchor: "charItem_new", cls: "rc-new" }];
    const cardItems = computed(() => {
      const base = hasPc.value
        ? [{ id: "pc", name: (pc.value.name || "无名调查员"), anchor: "charItem_pc" }]
        : [];
      base.push(newItems[0]);
      return base;
    });
    const sel = computed(() => (hasPc.value && selId.value === "pc") ? pc.value : null);

    /* ---- 衍生（引擎既有衍生值，有啥展示啥不虚构）---- */
    const derived = computed(() => {
      if (!pc.value) return "";
      return `HP ${pc.value.hp ?? 0}/${pc.value.hp_max ?? 0} · MP ${pc.value.mp ?? "—"} · ` +
             `SAN ${pc.value.san ?? 0}/${pc.value.san_max ?? 0}`;
    });
    const sanPct = computed(() => {
      const cur = (pc.value && pc.value.san) || 0, max = (pc.value && pc.value.san_max) || 0;
      return max > 0 ? Math.max(0, Math.min(100, (cur / max) * 100)) : 0;
    });
    const sanLow = computed(() => sanPct.value <= 30);

    /* ---- bg 三段解析（性格：/身份背景：/过往经历： 行前缀；无前缀整段归背景）---- */
    const bgParts = computed(() => {
      const raw = ((pc.value && pc.value.bg) || "").trim();
      if (!raw) return { persona: "—", bg: "—", history: "—" };
      const SEGS = [["persona", /^性格[:：]/], ["bg", /^身份背景[:：]/], ["history", /^过往经历[:：]/]];
      const buckets = { persona: [], bg: [], history: [] };
      const seen = { persona: false, bg: false, history: false };
      let last = null;
      for (const ln of raw.split("\n").map(s => s.trim()).filter(Boolean)) {
        const hit = SEGS.find(([, re]) => re.test(ln));
        if (hit) { seen[hit[0]] = true; last = hit[0]; buckets[last].push(ln.replace(hit[1], "")); }
        else if (last) buckets[last].push(ln);
        else buckets.bg.push(ln);
      }
      if (!seen.persona && !seen.bg && !seen.history)   // 自由格式：整段归背景
        return { persona: "—", bg: raw, history: "—" };
      return {
        persona: seen.persona ? buckets.persona.join(" ") : "—",
        bg: seen.bg ? buckets.bg.join(" ") : "—",
        history: seen.history ? buckets.history.join(" ") : "—",
      };
    });

    /* ---- 属性来源（Ej-2：store.rollMeta 透传；无值占位 dim，非空白）---- */
    const rollsrc = computed(() => {
      const rm = store.rollMeta;
      if (rm && rm.attributes && Object.keys(rm.attributes).length)
        return Object.entries(rm.attributes).map(([k, v]) => `${k} ${v}`).join(" · ");
      return null;
    });

    /* ---- 滚动记忆（进详情记录 → 返回三次校正恢复）---- */
    const scrollRoot = () => document.getElementById("view-root");
    const openDetail = id => {
      if (id === "__new") { location.hash = "#/new"; return; }   // 新建卡直达新建页
      const el = scrollRoot();
      if (el) listScroll.value = el.scrollTop;
      selId.value = id;
    };
    const backToList = () => {
      selId.value = "";
      const restore = () => {
        const el = scrollRoot();
        if (el) el.scrollTop = listScroll.value;
      };
      nextTick(() => {
        restore();
        requestAnimationFrame(restore);
        setTimeout(restore, 80);
      });
    };

    return { store, selId, sel, pc, hasPc, cardItems, newItems, attrs, skills, npcs, items, status,
             traits, derived, sanPct, sanLow, bgParts, rollsrc, openDetail, backToList };
  },
  template: `
  <div class="view-page">

    <!-- 列表层（默认）：hint（会话级生命周期明示）+ 通用卡片单卡 / 空态零操作按钮 -->
    <template v-if="!sel">
      <div class="panel-note">角色档案馆</div>

      <div class="role-card-hint" data-test="charsHint">
        当前调查员的只读档案（属性 / 衍生 / 技能 / 精神状态 / 物品 / 关系 / 性格 / 背景 / 经历 / 属性来源）。
        档案随当前会话存在——刷新或读档前为空；载入存档可恢复角色核心数据（技能/关系暂不恢复）。
      </div>

      <div class="empty-hint" v-if="!hasPc" data-test="charEmpty">
        暂无角色档案——开始新模组并完成创卡后，此处登记当前调查员。
      </div>
      <!-- 空态也在场的新建卡（charNewList 容器与有卡态 charList 区分） -->
      <role-cards v-if="!hasPc" :items="newItems" @select="openDetail" data-test="charNewList"></role-cards>
      <role-cards v-else :items="cardItems" @select="openDetail" data-test="charList"></role-cards>
    </template>

    <!-- 详情层：返回 + 十字段骨架（只读，无操作按钮区） -->
    <template v-else>
      <div class="panel-note">角色档案馆 · 详情</div>

      <button class="role-card-back" data-test="charBack" @click="backToList">← 返回列表</button>

      <div class="role-card-detail" data-test="charDetail">
        <div class="role-card-avatar-lg"><span class="rc-avatar-ch">{{ (pc.name || "?").slice(0, 1) }}</span></div>
        <div class="role-card-fields">
          <div class="role-card-field" data-test="charF_name"><span class="role-card-field-k">姓名</span>
            <span class="role-card-field-v">{{ pc.name || "无名调查员" }}
              <span class="dim">（只读档案，随会话快照展示）</span></span></div>
          <div class="role-card-field" data-test="charF_derived"><span class="role-card-field-k">衍生</span>
            <span class="role-card-field-v">{{ derived }}</span></div>
          <div class="role-card-field" data-test="charF_sanity"><span class="role-card-field-k">精神状态</span>
            <span class="role-card-field-v">{{ status }}（SAN {{ pc.san ?? 0 }}/{{ pc.san_max ?? 0 }}）
              <span class="bar" style="max-width: 160px;"><i :style="{width: sanPct+'%'}" :class="{low: sanLow}"></i></span></span></div>
          <div class="role-card-field" data-test="charF_items"><span class="role-card-field-k">物品</span>
            <span class="role-card-field-v">{{ items.length ? items.join("、") : "无" }}</span></div>
          <div class="role-card-field" data-test="charF_persona"><span class="role-card-field-k">性格</span>
            <!-- 互斥双源三态——traits chips 优先 / bg 解析回退 / 「—」dim 占位 -->
            <span class="role-card-field-v" v-if="traits.length"><span class="skill-grid"><span
              v-for="t in traits" :key="t" class="skill-chip">{{ t }}</span></span></span>
            <span class="role-card-field-v" v-else :class="{dim: bgParts.persona === '—'}">{{ bgParts.persona }}</span></div>
          <div class="role-card-field" data-test="charF_bg"><span class="role-card-field-k">背景</span>
            <span class="role-card-field-v" :class="{dim: bgParts.bg === '—'}">{{ bgParts.bg }}</span></div>
          <div class="role-card-field" data-test="charF_history"><span class="role-card-field-k">经历</span>
            <span class="role-card-field-v" :class="{dim: bgParts.history === '—'}">{{ bgParts.history }}</span></div>
          <div class="role-card-field" data-test="charF_rollsrc"><span class="role-card-field-k">属性来源</span>
            <span class="role-card-field-v" :class="{dim: !rollsrc}">{{ rollsrc || "—（本次会话无掷骰记录）" }}</span></div>
        </div>
      </div>

      <div class="sec-title">属性</div>
      <div class="attr-grid" data-test="charF_attrs">
        <div v-for="(v, k) in attrs" :key="k" class="attr-cell"><label>{{ k }}</label><b>{{ v }}</b></div>
        <div v-if="!Object.keys(attrs).length" class="empty-hint">暂无属性数据</div>
      </div>

      <div class="sec-title">技能</div>
      <div class="skill-grid" data-test="charF_skills">
        <span v-for="(v, k) in skills" :key="k" class="skill-chip" :class="{ occ: v >= 50 }">{{ k }} {{ v }}</span>
        <span v-if="!Object.keys(skills).length" class="empty-hint">暂无技能数据</span>
      </div>

      <div class="sec-title">关系</div>
      <div data-test="charF_npcs">
        <div v-if="!npcs.length" class="empty-hint">尚未结识任何人。</div>
        <div v-for="(n, i) in npcs" :key="i" class="npc-card">
          <div class="npc-head"><b class="npc-name">{{ n.name }}</b><span class="npc-rel">{{ n.relation || "关系待沉淀" }}</span></div>
          <div class="npc-brief">{{ n.brief || "" }}</div>
          <div v-if="n.tags && n.tags.length" class="npc-tags"><span v-for="(t, j) in n.tags" :key="j" class="npc-tag">{{ t }}</span></div>
        </div>
      </div>

    </template>

  </div>`,
};
