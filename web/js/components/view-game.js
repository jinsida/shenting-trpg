/* 游戏主界面（消息流 / 输入区 / 状态栏 A7 / 卡片渲染 / 光标）
   三书签数据区：固定左右两栏——左叙事区（60-70%）+ 右数据区（30-40% 顶部三标签：
   角色卡/物品栏/历史记录，下方内容随标签切换，上下两层结构）。
   左栏 chatScroll / statusBar / inputBar 三段固定。 */
"use strict";

const ViewGame = {
  name: "ViewGame",
  setup() {
    const input = Vue.ref("");
    const scrollEl = Vue.ref(null);

    function send() {
      const text = input.value.trim();
      if (!text || !store.sessionId || store.busy) return;
      input.value = "";
      runRound(text);
    }
    /* Enter 发送 / Shift+Enter 换行 */
    function onKey(e) {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); }
    }

    /* 卡片参数行：过滤 _pc_name，已知字段转中文标签后以 · 连接；未知字段保留原名 */
    const ARG_LABELS = {
      skill: "技能", difficulty: "难度", count: "次数", reason: "理由",
      target: "目标", bonus_dice: "奖励骰", penalty_dice: "惩罚骰",
    };
    function argsText(m) {
      return Object.entries(m.toolArgs || {})
        .filter(([k]) => k !== "_pc_name")
        .map(([k, v]) => `${ARG_LABELS[k] || k}: ${v}`).join(" · ");
    }
    /* 通用结果预览：JSON 截断 200 字符 */
    function jsonPreview(m) {
      if (!m.toolResult) return "";
      return JSON.stringify(m.toolResult).slice(0, 200);
    }
    function toolMeta(name) {
      return TOOL_META[name] || { icon: "🔧", title: name };
    }

    /* 状态栏 bar：max>0 时钳制 [0,100]，pct<=30 加 low */
    function barPct(cur, max) {
      return max > 0 ? Math.max(0, Math.min(100, (cur / max) * 100)) : 0;
    }
    function barLow(cur, max) { return barPct(cur, max) <= 30; }

    /* A7 状态栏 MP：pc.core.mp（rules_engine 落卡 max(1,POW//5)），缺省 — */
    const pc = Vue.computed(() => (store.charCard && store.charCard.pc) || {});

    /* 滚底：每次消息/增量后（watch 数据信号 + tick） */
    Vue.watch(
      () => [store.messages.length, store.thinking, streamTick.value],
      () => {
        Vue.nextTick(() => {
          const el = scrollEl.value;
          if (el) el.scrollTop = el.scrollHeight;
        });
      }
    );

    return { store, input, scrollEl, send, onKey,
             argsText, jsonPreview, toolMeta, levelClass, splitOocLines,
             timeCardText, resolveDice,
             barPct, barLow, pc };
  },
  template: `
  <section id="gameLayout">
  <section id="chatCol">
    <div id="chatScroll" ref="scrollEl">
      <div id="welcome" class="welcome" v-if="!store.sessionId && !store.messages.length">
        <div class="welcome-card">
          <h2>守秘人已就位</h2>
          <p>从主页创建调查员开始你的调查。<br>
             检定结果由规则引擎掷骰判定，KP 只负责讲故事。</p>
        </div>
      </div>
      <div id="messages">
        <template v-for="(m, i) in store.messages" :key="i">

          <!-- 用户消息（// 开头 = OOC 场外发言，ooc 标记经 splitOocLines 唯一判定写入，样式复用 .ooc-line） -->
          <div v-if="m.type==='user'" class="msg user">
            <div class="bubble"><div class="who">你</div><span class="txt" :class="{ 'ooc-line': m.ooc }">{{ m.text }}</span></div>
          </div>

          <!-- AI 消息（行级 OOC 混排 = A8；streaming 光标） -->
          <div v-else-if="m.type==='ai'" class="msg ai">
            <div class="bubble">
              <div class="who">{{ m.who || 'KP' }}</div>
              <span class="txt"><template v-for="(l, j) in splitOocLines(m.text)" :key="j"><span v-if="l.text!==''" :class="{ 'ooc-line': l.ooc }">{{ l.text }}</span><br v-if="j < splitOocLines(m.text).length-1" /></template><i v-if="m.streaming" class="cursor"></i></span>
            </div>
          </div>

          <!-- 状态行 -->
          <div v-else-if="m.type==='status'" class="status-line">{{ m.text }}</div>

          <!-- 工具卡（按工具名逐形态渲染） -->
          <!-- 时间推进卡：⏳ 世界内语言单行；
               action_type/裸 JSON 不出现（结构化数据仍在消息体内，程序侧可用）；
               错误轮回原链；其余卡片走通用渲染 -->
          <div v-else-if="m.type==='tool'" class="dice-card">
            <template v-if="m.toolName==='gen__advance_time' && !(m.toolResult && m.toolResult.error)">
              <div class="dice-result time-line">⏳ {{ timeCardText(m) }}</div>
            </template>
            <template v-else>
              <div class="dice-head">{{ toolMeta(m.toolName).icon }} {{ toolMeta(m.toolName).title }}</div>
              <div v-if="argsText(m)" class="dice-args">{{ argsText(m) }}</div>
              <div v-if="m.toolResult && m.toolResult.error" class="tool-error">✖ {{ m.toolResult.error }}</div>
              <div v-else-if="m.toolName==='coc__check'" class="dice-result"><b>{{ m.toolResult.roll }}</b> / {{ m.toolResult.skill_value }}
                <span :class="levelClass(m.toolResult.success_level)">{{ m.toolResult.success_level }}</span></div>
              <div v-else-if="m.toolName==='coc__san_check'" class="dice-result"><b>{{ m.toolResult.roll }}</b> / {{ m.toolResult.san_before }}
                <span :class="levelClass(m.toolResult.success_level)">{{ m.toolResult.success_level }}</span>
                ｜SAN −{{ m.toolResult.loss }} → {{ m.toolResult.san_after }}</div>
              <!-- 骰子交棒：交棒态=等你掷；结果态=点数/成败（读档回放同形态） -->
              <div v-else-if="m.toolName==='coc__offer_dice' && m.toolResult && m.toolResult.summary" class="dice-result">
                <b>{{ m.toolResult.roll }}</b> / {{ m.toolResult.target }}
                <span :class="levelClass(m.toolResult.level)">{{ m.toolResult.level }}</span>
                <template v-if="(m.toolResult.rolls || []).length > 1">　共 {{ m.toolResult.rolls.length }} 次：{{ (m.toolResult.rolls || []).map(r => r.roll).join(' / ') }}</template>
              </div>
              <div v-else-if="m.toolName==='coc__offer_dice'" class="dice-result">骰子在你手里——掷出之后再继续。</div>
              <div v-else class="dice-result">{{ jsonPreview(m) }}</div>
            </template>
          </div>

        </template>
        <!-- 思考中状态行（首 delta 到达即清空，handleEvent 内置） -->
        <div v-if="store.thinking" class="status-line">{{ store.thinking }}</div>
      </div>
    </div>

    <!-- A7 状态栏（HP/SAN bar 复用 .bar 类；MP 显示） -->
    <div id="statusBar" v-if="store.charCard">
      <div class="sb-item"><label>HP</label><div class="bar"><i :style="{width: barPct(pc.hp, pc.hp_max)+'%'}" :class="{low: barLow(pc.hp, pc.hp_max)}"></i></div><b>{{ pc.hp ?? 0 }}/{{ pc.hp_max ?? 0 }}</b></div>
      <div class="sb-item"><label>SAN</label><div class="bar"><i :style="{width: barPct(pc.san, pc.san_max)+'%'}" :class="{low: barLow(pc.san, pc.san_max)}"></i></div><b>{{ pc.san ?? 0 }}/{{ pc.san_max ?? 0 }}</b></div>
      <div class="sb-item"><label>MP</label><b>{{ pc.mp ?? '—' }}</b></div>
      <div class="sb-item"><label>时间</label><b>{{ store.charCard.time || '—' }}</b></div>
      <div class="sb-item"><label>回合</label><b>{{ store.charCard.round ?? 0 }}</b></div>
    </div>

    <div id="inputBar">
      <textarea v-model="input" rows="2" placeholder="描述你的行动……（Enter 发送，Shift+Enter 换行）&#10;// 开头 = 场外发言"
                :disabled="!store.sessionId || store.busy" @keydown="onKey"></textarea>
      <button class="btn btn-accent" :disabled="!store.sessionId || store.busy" @click="send">行动</button>
    </div>

    <!-- 中央骰子模态（COC 骰子交棒）：check_request → 屏幕正中一颗
         骰子（图标 30pt）+ 技能/难度/理由 + 「掷」；点击 → POST resolve → 结果显示
         → 模态收起 → 同一 SSE 流里自动开下一轮（叙事接着写）。 -->
    <div v-if="store.dicePending" class="dice-modal-mask" data-test="diceModal">
      <div class="dice-modal" role="dialog" aria-label="检定骰子">
        <div class="dice-icon" data-test="diceIcon">🎲</div>
        <div class="dice-title" data-test="diceSkill">{{ store.dicePending.skill }} 检定</div>
        <div class="dice-meta">
          {{ store.dicePending.difficulty }}<template v-if="store.dicePending.count > 1"> ×{{ store.dicePending.count }}</template><template v-if="store.dicePending.target">　目标 {{ store.dicePending.target }}</template>
        </div>
        <div v-if="store.dicePending.reason" class="dice-reason" data-test="diceReason">“{{ store.dicePending.reason }}”</div>

        <div v-if="store.diceResult" class="dice-roll-result" data-test="diceResult">
          <div class="dice-num">{{ store.diceResult.roll }}</div>
          <div class="dice-level" :class="levelClass(store.diceResult.level)">{{ store.diceResult.summary }}</div>
          <div v-if="(store.diceResult.rolls || []).length > 1" class="dice-rolls">
            共 {{ store.diceResult.rolls.length }} 次：{{ (store.diceResult.rolls || []).map(r => r.roll + ' ' + r.level).join('；') }}
          </div>
        </div>
        <button v-else class="btn btn-accent dice-btn" :disabled="store.diceBusy"
                @click="resolveDice" data-test="diceRoll">{{ store.diceBusy ? '掷骰中…' : '掷' }}</button>
      </div>
    </div>
  </section>

  <!-- 右侧数据区（三书签：角色卡/物品栏/历史记录；未开局时面板内空态引导） -->
  <aside id="sideCol"><side-panel /></aside>
  </section>`,
};
