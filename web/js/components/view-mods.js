/* 模组档案馆（主菜单第3项承接，#/mods）——三层结构
   数据源：GET /api/sessions 卡片列表（既有契约零改动）+ 点卡时 GET /api/session/{sid} 取
   pc_core 概要（既有只读接口，非契约改动；PC 概要字段（年龄/性别/HP/SAN 等）不在列表字段中，
   经既有 detail 接口异步填充）。
   卡片 = role-cards 通用组件（头像首字 + pc_name）；id = session_id（同名 PC 独立卡）；
   anchor = modItem_{session_id}（uuid 全串，稳定唯一）。
   详情层 = 存档信息（modInfo：PC 名/轮次/时间描述/存档时刻/显示模式）+ PC 概要（modPc：
   年龄/性别/HP/SAN/MP/状态/物品数，bg 不放——角色档案详情是角色档案馆职责）+ 操作区
   （「载入该存档」唯一 enabled；删除按钮不加）。
   mode 行数据源：当前会话存档 → store.mode；否则「—（载入后显示）」（list_sessions 无 mode
   字段，零契约增量）。
   loadSession 迁移自 view-home（读档行为保持一致约束）：
   meta.mode 恢复 → charCard 快照 → display 优先回放（tool 帧过 shouldRenderCard 门）→
   旧档 history 退化回放 → 提示行逐字 → #/game；失败页内错误行。
   样式：role-card-* 通用段 + .load-error 复用；home 弹层（loadPanel/save-item）已移除。
   约束：零后端触碰；空态零操作按钮；进视图即拉列表（onMounted，v-if 切换重挂载即刷新）。 */
"use strict";

const ViewMods = {
  name: "ViewMods",
  setup() {
    const { ref, computed, nextTick, onMounted } = Vue;
    const selId = ref("");
    const listScroll = ref(0);
    const saves = ref([]);
    const loadState = ref("loading");   // loading | ready | empty
    const loadErr = ref("");
    const pcCore = ref(null);           // 详情层 PC 概要（点卡时异步拉取）
    const pcErr = ref("");

    /* ---- 列表（openLoad 语义迁移：loading → list/empty + 失败错误行）---- */
    async function fetchList() {
      loadErr.value = "";
      loadState.value = "loading";
      try {
        const list = await api("GET", "/api/sessions");
        saves.value = list;
        loadState.value = list.length ? "ready" : "empty";
      } catch (e) {
        loadState.value = "empty";
        loadErr.value = "读取存档列表失败：" + e.message;
      }
    }
    onMounted(fetchList);

    const cardItems = computed(() =>
      saves.value.map(s => ({ id: s.session_id, name: s.pc_name || "?", anchor: "modItem_" + s.session_id })));
    const sel = computed(() => saves.value.find(s => s.session_id === selId.value) || null);
    const modeText = computed(() => {
      if (!sel.value) return "";
      return store.sessionId === sel.value.session_id
        ? (store.mode === "immersive" ? "沉浸" : "经典")
        : "—（载入后显示）";
    });

    /* ---- 详情层 PC 概要：点卡时拉 session_detail（既有只读契约）---- */
    async function fetchCore(sid) {
      pcCore.value = null; pcErr.value = "";
      try {
        const detail = await api("GET", `/api/session/${sid}`);
        if (selId.value === sid) pcCore.value = detail.pc_core || {};   // 防竞态：已切走则弃
      } catch (e) {
        if (selId.value === sid) pcErr.value = "概要读取失败：" + e.message;
      }
    }

    /* ---- 滚动记忆 ---- */
    const scrollRoot = () => document.getElementById("view-root");
    const openDetail = id => {
      const el = scrollRoot();
      if (el) listScroll.value = el.scrollTop;
      selId.value = id;
      fetchCore(id);
    };
    const backToList = () => {
      selId.value = "";
      pcCore.value = null; pcErr.value = "";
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

    /* ---- loadSession（view-home 迁移；closeLoad 随弹层移除）----
       meta 快照恢复角色卡 → display 优先回放（input/tools/kp 按发生序）→
       旧档（无 display）退回 history 纯文本 → 末尾提示行逐字 → 输入恢复 */
    async function loadSession() {
      if (!sel.value) return;
      const sid = sel.value.session_id;
      loadErr.value = "";
      try {
        const detail = await api("GET", `/api/session/${sid}`);
        store.sessionId = sid;
        /* 读档恢复存档时点显示模式（meta.mode；旧档缺省回退 classic） */
        store.mode = detail.meta.mode === "immersive" ? "immersive" : "classic";
        store.messages = [];                           // 旧 resetChat（welcome 条件渲染自动回）
        store.charCard = {                             // meta 快照（逐字段）
          pc: detail.pc_core, round: detail.meta.round,
          time: detail.meta.time_desc, entity_count: "—",
          skills: {},
        };
        const disp = detail.display || [];
        if (disp.length) {
          disp.forEach(r => {
            if (r.input) store.messages.push({ type: "user", text: r.input, ooc: splitOocLines(r.input)[0].ooc });
            (r.tools || []).forEach(t => {             // 渲染门收敛 shouldRenderCard 单点
              if (shouldRenderCard(t.name)) store.messages.push({
                type: "tool", toolName: t.name,
                toolArgs: t.args || {}, toolResult: t.result,
              });
            });
            if (r.kp) store.messages.push({ type: "ai", who: "KP", text: r.kp });
          });
        } else {
          (detail.history || []).forEach(h => store.messages.push({
            type: h.role === "user" ? "user" : "ai",
            who: h.role === "user" ? undefined : "KP",
            text: h.content,
            /* OOC 落地：旧档无 type 字段，由文本判定兜住样式（splitOocLines 唯一判定） */
            ooc: h.role === "user" ? splitOocLines(h.content)[0].ooc : undefined,
          }));
        }
        /* 提示行（addStatus → type:"status"） */
        store.messages.push({ type: "status", text:
          `已载入存档：${detail.meta.pc_name}（第 ${detail.meta.round} 轮），对话已回放。继续你的行动。` });
        /* 骰子交棒：档里还有一颗没掷的骰子 → 恢复中央模态。
           只读端点 /api/check/pending（服务端从存档 snapshot 取），失败静默不阻塞读档。 */
        store.dicePending = null;
        store.diceResult = null;
        try {
          const pd = await api("GET", `/api/check/pending?session_id=${encodeURIComponent(sid)}`);
          if (pd && pd.pending) store.dicePending = pd.pending;
        } catch {}
        location.hash = "#/game";                      // 详情页载入 → 游戏视图（与原面板载入同终态）
      } catch (e) {
        loadErr.value = "读档失败：" + e.message;      // 旧 alert → 页面内错误行
      }
    }

    return { store, selId, sel, saves, loadState, loadErr, pcCore, pcErr, cardItems,
             modeText, openDetail, backToList, loadSession };
  },
  template: `
  <div class="view-page">

    <!-- 列表层（默认）：hint + 通用卡片网格 / 空态零操作按钮 -->
    <template v-if="!sel">
      <div class="panel-note">模组档案馆</div>

      <div class="role-card-hint" data-test="modsHint">
        存档卡片列表——点击卡片查看存档详情；载入入口在详情页。
        <span v-if="store.sessionId" class="dim">（当前会话进行中，载入其他存档将切换局面）</span>
      </div>

      <div class="empty-hint" v-if="loadState==='loading'" data-test="modLoading">读取中…</div>
      <div class="empty-hint" v-else-if="loadState==='empty'" data-test="modEmpty">暂无存档</div>
      <role-cards v-else :items="cardItems" @select="openDetail" data-test="modList"></role-cards>
      <div class="load-error" v-if="loadErr" data-test="modErr">{{ loadErr }}</div>
    </template>

    <!-- 详情层：返回 + 存档信息 + PC 概要 + 操作区（载入唯一 enabled） -->
    <template v-else>
      <div class="panel-note">模组档案馆 · 详情</div>

      <button class="role-card-back" data-test="modBack" @click="backToList">← 返回列表</button>

      <div class="role-card-detail" data-test="modDetail">
        <div class="role-card-avatar-lg"><span class="rc-avatar-ch">{{ (sel.pc_name || "?").slice(0, 1) }}</span></div>
        <div class="role-card-fields">
          <div class="role-card-field"><span class="role-card-field-k">PC 名</span>
            <span class="role-card-field-v">{{ sel.pc_name || "?" }}</span></div>
          <div class="role-card-field"><span class="role-card-field-k">进度</span>
            <span class="role-card-field-v">第 {{ sel.round }} 轮 · {{ sel.time_desc || "—" }}</span></div>
          <div class="role-card-field"><span class="role-card-field-k">存档时刻</span>
            <span class="role-card-field-v">{{ sel.saved_at || "—" }}</span></div>
          <div class="role-card-field"><span class="role-card-field-k">显示模式</span>
            <span class="role-card-field-v" :class="{dim: modeText.indexOf('—') === 0}">{{ modeText }}</span></div>
        </div>
      </div>

      <div class="sec-title">PC 概要</div>
      <div class="role-card-detail" data-test="modPc">
        <div class="role-card-fields" v-if="pcCore && Object.keys(pcCore).length">
          <div class="role-card-field"><span class="role-card-field-k">基本</span>
            <span class="role-card-field-v">{{ pcCore.name || "—" }} · {{ pcCore.age ?? "—" }} 岁 · {{ pcCore.gender || "—" }}</span></div>
          <div class="role-card-field"><span class="role-card-field-k">状态</span>
            <span class="role-card-field-v">HP {{ pcCore.hp ?? "—" }}/{{ pcCore.hp_max ?? "—" }} · MP {{ pcCore.mp ?? "—" }} · SAN {{ pcCore.san ?? "—" }}/{{ pcCore.san_max ?? "—" }} · {{ pcCore.status || "—" }}</span></div>
          <div class="role-card-field"><span class="role-card-field-k">物品</span>
            <span class="role-card-field-v">{{ (pcCore.possessions && pcCore.possessions.length) ? pcCore.possessions.join("、") : "无" }}</span></div>
        </div>
        <div class="empty-hint" v-else-if="pcErr">{{ pcErr }}</div>
        <div class="empty-hint" v-else>概要读取中…</div>
      </div>

      <div class="role-card-actions" data-test="modActions">
        <button class="btn btn-accent" data-test="modActLoad" @click="loadSession">载入该存档</button>
      </div>
      <div class="load-error" v-if="loadErr" data-test="modErrDetail">{{ loadErr }}</div>
    </template>

  </div>`,
};
