/* 设置页（setBlocks 3 块：显示模式 / KP 分身 / 数据使用授权）
   职责边界：创建/编辑 = 设置页 KP 管理；选择 = 新建模组页【选择KP】；不重复。
   内置 4 分身不可删（出厂种子）；自建可编辑可删除，同名拦截。
   显示模式块 = 双入口之设置页位（顶栏快捷为另一位）；默认经典；
   沉浸边界 = 仅隐藏卡片显示层（框架定义，不改规则与判定）；存档记忆当前选择。 */
"use strict";
const ViewSettings = {
  name: "ViewSettings",
  setup() {
    const { ref, onMounted } = Vue;
    const setBlocks = [
      { key: "mode", title: "显示模式",
        hint: "经典：显示检定卡片与工具卡。沉浸：检定结果融入叙事，隐藏卡片。切换只影响之后的显示；存档会记住当前选择。",
        btn: "" },
      { key: "kp", title: "KP 分身",
        hint: "创建 / 编辑审卡与主持风格分身（名称 + 风格描述；暂不入局）。开局选用在「新建模组 → 选择KP」进行；内置分身不可删除。",
        btn: "" },
      { key: "consent", title: "数据使用授权",
        hint: "匿名统计与对话内容审阅相互独立、均非强制；修改即时保存，撤回立即生效（撤回对话审阅后，已收集的对话记录将删除）。",
        btn: "" },
    ];
    /* setBlocks 无 misc「通用设置」空面板（无可调项整块暂撤，
       实装可调项后恢复：数组 +1 项即整块回归）。 */

    /* ---- 块四：数据使用授权节（显示当前状态 / 修改即时保存 / 撤回立即生效）----
       与授权页的双选项互斥对不同，设置页每选项一个 checkbox（勾=授权，去勾=撤回），
       即「显示两个 checkbox 当前状态」原义；真值服务端，本节每次进入现拉。 */
    const csAgree = ref(false), crAgree = ref(false), consentMsg = ref("");
    onMounted(async () => {
      try {
        const d = await api("GET", "/api/user/consent");
        csAgree.value = !!(d.data_consent && d.data_consent.anonymous_stats);
        crAgree.value = !!(d.data_consent && d.data_consent.content_review);
        store.termsAccepted = !!d.terms_accepted;
      } catch { consentMsg.value = "授权状态读取失败"; }
    });
    async function setConsent(field, val) {
      try {
        const body = {};
        body[field] = !!val;
        const d = await api("POST", "/api/user/consent", body);
        csAgree.value = !!(d.data_consent && d.data_consent.anonymous_stats);
        crAgree.value = !!(d.data_consent && d.data_consent.content_review);
        consentMsg.value = (field === "content_review" && !crAgree.value)
          ? "已撤回：已收集的对话记录已删除"
          : (val ? "已保存" : "已撤回");
      } catch {
        consentMsg.value = "保存失败，请重试";   // 失败不本地翻转，回显以下一次拉取为准
      }
    }


    /* ---- KP 分身管理（写入口；store.kps 全局共享，main.js 持久化）---- */
    const addName = ref(""), addDesc = ref("");
    const editId = ref(""), editName = ref(""), editDesc = ref("");
    const kpMsg = ref("");
    function kpFlash(m) { kpMsg.value = m; }
    function addKp() {
      const name = addName.value.trim();
      if (!name) return;
      if (store.kps.some(k => k.name === name)) { kpFlash("已有同名分身"); return; }
      store.kps.push({
        id: "kp_u" + Date.now().toString(36) + Math.random().toString(36).slice(2, 5),
        name, desc: addDesc.value.trim(), builtin: false,
      });
      addName.value = ""; addDesc.value = ""; kpFlash("");
    }
    function startEdit(k) { editId.value = k.id; editName.value = k.name; editDesc.value = k.desc; kpFlash(""); }
    function saveEdit() {
      const k = store.kps.find(x => x.id === editId.value);
      if (!k) { cancelEdit(); return; }
      const name = editName.value.trim();
      if (!name) { kpFlash("名称不能为空"); return; }
      if (store.kps.some(x => x.id !== k.id && x.name === name)) { kpFlash("已有同名分身"); return; }
      k.name = name; k.desc = editDesc.value.trim();
      cancelEdit();
    }
    function cancelEdit() { editId.value = ""; kpFlash(""); }
    function delKp(k) {
      if (k.builtin) return;                       // 内置不可删（出厂种子）
      store.kps = store.kps.filter(x => x.id !== k.id);
      kpFlash("");
    }

    return { setBlocks, store, addName, addDesc, editId, editName, editDesc, kpMsg,
             addKp, startEdit, saveEdit, cancelEdit, delKp,
             csAgree, crAgree, consentMsg, setConsent };
  },
  template: `<div class="view-page">
    <div class="panel-note">设置</div>
    <div class="settings-block" v-for="b in setBlocks" :key="b.key" :data-test="'set_' + b.key">
      <h3>{{ b.title }}</h3>
      <p class="empty-hint">{{ b.hint }}</p>
      <!-- 显示模式双选（设置页入口；顶栏 chip 为另一位） -->
      <template v-if="b.key === 'mode'">
        <div class="mode-tabs" data-test="modeSwitch">
          <button :class="{ on: store.mode === 'classic' }" @click="store.mode = 'classic'"
                  data-test="modeClassic">🎲 经典模式</button>
          <button :class="{ on: store.mode === 'immersive' }" @click="store.mode = 'immersive'"
                  data-test="modeImmersive">📖 沉浸模式</button>
        </div>
        <div class="mode-now" data-test="modeNow">当前：{{ store.mode === 'immersive' ? '沉浸' : '经典' }}模式</div>
      </template>
      <!-- KP 分身管理面（创建/编辑唯一入口） -->
      <div v-if="b.key === 'kp'" class="kp-mgr" data-test="kpMgr">
        <div class="kp-mgr-row" v-for="k in store.kps" :key="k.id" :data-test="'kpRow_' + k.name">
          <template v-if="editId === k.id">
            <input class="kp-in" v-model="editName" :data-test="'kpEditName_' + k.name">
            <input class="kp-in kp-in-desc" v-model="editDesc" placeholder="风格描述">
            <button class="btn btn-sm" @click="saveEdit" :data-test="'kpSave_' + k.name">保存</button>
            <button class="btn btn-sm" @click="cancelEdit">取消</button>
          </template>
          <template v-else>
            <b class="kp-name">{{ k.name }}</b>
            <span class="kp-tag" v-if="k.builtin">内置</span>
            <span class="kp-desc">{{ k.desc }}</span>
            <span class="kp-ops" v-if="!k.builtin">
              <button class="btn btn-sm" @click="startEdit(k)" :data-test="'kpEdit_' + k.name">编辑</button>
              <button class="btn btn-sm" @click="delKp(k)" :data-test="'kpDel_' + k.name">删除</button>
            </span>
          </template>
        </div>
        <div class="kp-mgr-add" data-test="kpAddRow">
          <input class="kp-in" v-model="addName" placeholder="新分身名称" data-test="kpAddName">
          <input class="kp-in kp-in-desc" v-model="addDesc" placeholder="风格描述（爱掷骰？多描写？出手狠不狠……）" data-test="kpAddDesc">
          <button class="btn btn-sm" @click="addKp" :disabled="!addName.trim()" data-test="kpAddBtn">新增分身</button>
        </div>
        <div class="kp-mgr-msg" v-if="kpMsg" data-test="kpMsg">{{ kpMsg }}</div>
      </div>
      <!-- 块四：数据使用授权节（每选项一个 checkbox，勾=授权，去勾=撤回，即时 POST） -->
      <template v-if="b.key === 'consent'">
        <div class="consent-row" data-test="consentStats" style="margin:8px 0;display:flex;gap:12px;align-items:center">
          <b>匿名统计</b>   <!-- 行名去「选项 N ·」前缀（与授权页各自不同名） -->
          <label style="cursor:pointer">
            <input type="checkbox" :checked="csAgree" @change="setConsent('anonymous_stats', $event.target.checked)"
                   data-test="consentStatsChk"> 同意收集
          </label>
          <span class="empty-hint">{{ csAgree ? '已授权' : '未授权' }}</span>
        </div>
        <div class="consent-row" data-test="consentReview" style="margin:8px 0;display:flex;gap:12px;align-items:center">
          <b>对话内容审阅</b>
          <label style="cursor:pointer">
            <input type="checkbox" :checked="crAgree" @change="setConsent('content_review', $event.target.checked)"
                   data-test="consentReviewChk"> 同意
          </label>
          <span class="empty-hint">{{ crAgree ? '已授权' : '未授权（内容不进审阅日志）' }}</span>
        </div>
        <div class="kp-mgr-msg" v-if="consentMsg" data-test="consentMsg">{{ consentMsg }}</div>
      </template>
      <button v-if="b.btn" class="btn" disabled :data-test="'btn_' + b.key">{{ b.btn }}（待接入）</button>
    </div>
  </div>`,
};
