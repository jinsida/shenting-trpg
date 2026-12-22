/* view-new 三段式新建模组
   【选择角色】= 四步向导（身份→属性→技能→确认）
   【选择世界】= 模组配置（/api/module_config/load 成功回显 / 4xx detail 透出）+ 清单五字段
   【开始探险】= 开局链（POST /api/session/new → #/game → __START__）
   属性步两档（随机=掷骰可重掷 / 手动=自由分配 15-90 总和≤460）；
     属性只留随机/手动两 UI 框，重排为纯前端逻辑，引擎零改动；
     技能步（总池 300 自由分配、单项钳 [基础值,75]、克苏鲁神话禁点）；
     配置一律后端下发（/api/character/roll creation/free_pool），前端不硬编码；
     提交 body +skills 完整字典（服务端可选字段向后兼容，不传走旧逻辑）。
   身份步：姓名/年龄/性别一行三列 + 性格标签气泡（fTraits，上限 ui.traits_max 默认 8）
     + 身份背景/过往经历两段（提交合成结构化 bg）+ 携带物气泡（fItems，预填手电筒/记事本，
     上限 ui.possessions_max 默认 15；引擎侧无固定两件兜底——键在=照传，键缺=legacy 两件）。
   技能面板网格化：一行 5-6 卡、技能名横向、输入框缩窄、克苏鲁神话置尾灰显
     （排序键=no_point_skills 下发）。
   确认步：审卡面板（reviewPanel：审卡者身份+card_note+台词+物品逐项改掉/坚持照带）；
     审卡无否决权（未处置默认照带）+ 失败降级不阻塞；开局 body +possessions（照带清单，服务端追加去重）；
     重复点「完成创卡」= 重审。
   选择世界：路径包装为「选择世界档案」（留空=沙盒默认，路径输入保留）；
     「构造」下拉（大纲-主线/时间导向/目标导向/混合；默认 hybrid，gravity_type 随 world_prefs 上送，
     开局定死游戏中不可改）；剧情构想文本框 + 随机生成（内容=玩家最终想要的文本，后端不记录来源不区分）。
   选择KP：从设置页 KP 管理栏读列表单选（store.kps），创建/编辑唯一入口 = 设置页；
     内置 4 分身不可删，缺省列表首位；无自定义描述框。
   「继续当前局」并入本页顶部横幅（store.sessionId 在场时）。
   角色档案馆选择位未实施。 */
"use strict";

const ViewNew = {
  name: "ViewNew",
  setup() {
    const { ref, computed } = Vue;

    /* ===== 三段式骨架状态 ===== */
    const section = ref("");            // 当前展开区块："char" | "world" | ""
    const charDone = ref(false);
    const worldDone = ref(false);

    /* ===== 四步向导（选择角色展开内容）===== */
    const step = ref(0);                // 0 身份 → 1 属性 → 2 技能 → 3 确认
    const stepNames = ["身份", "属性", "技能", "确认"];
    const attrs = ref({});
    const rollMeta = ref({});
    /* ---- 属性两档 + 技能分配 ---- */
    const attrMode = ref("roll");       // roll 掷骰 | manual 手动
    const manualAttrs = ref({});        // 手动编辑值（首次切入预填当前骰值，切档保留）
    const skillAlloc = ref({});         // 技能分配（名→值；缺省 = 基础值）
    const fName = ref(""), fAge = ref(""), fGender = ref("");
    /* 性格标签气泡（上限 ui.traits_max，落 core.traits） */
    const fTraits = ref([]);
    const fTraitInput = ref("");
    /* 背景两段（身份背景/过往经历），提交时合成结构化 bg（性格走 traits） */
    const fBg = ref(""), fHistory = ref("");
    /* 携带物气泡（预填两件可删可改，
       引擎侧同步删除固定两件兜底——键在=照传，删光=空栏） */
    const fItems = ref(["手电筒", "记事本"]);
    const fItemInput = ref("");
    const reviewing = ref(false);
    const reviewRes = ref(null);        // { reviewer, card_note, items:[{name,ok,reason}], message }
    const reviewErr = ref("");
    const dropped = ref([]);            // [改掉]：从最终照带清单移除
    const kept = ref([]);               // [坚持照带]：仅标记高亮（归属不变——沉默即坚持）
    const charErr = ref("");
    const rolling = ref(false);

    /* ===== A9 模组配置 + 清单五字段（选择世界展开内容）===== */
    const cfgPath = ref("");
    const cfgInfo = ref(null);          // { ok, module_id, tone }
    /* 已载入档案的显示名：默认沙盒显示世界名，自定义档案显示文件名（不回显 module_id） */
    const cfgLabel = computed(() => {
      const p = (cfgPath.value || "").trim();
      if (!p) return "沙盒默认世界";
      const parts = p.split(/[\\/]/).filter(Boolean);
      return parts.length ? parts[parts.length - 1] : "自定义档案";
    });
    const cfgErr = ref("");
    const cfgLoading = ref(false);
    const prefs = ref({ era: "", tone: "", length: "", gravity_type: "hybrid", extra: "", plot: "" });
    /* 选择KP = 设置页 KP 分身列表单选（store.kps 只读；创建/编辑唯一入口
       = 设置页 KP 管理；无自定义描述框；引擎 persona 接入待后续，同 prefs 不随请求提交） */
    const kpSel = ref("");              // 选中分身 id（空 = 回落列表首位「普通」）
    const kpSelEff = computed(() =>
      store.kps.some(k => k.id === kpSel.value) ? kpSel.value
                                                : (store.kps[0] ? store.kps[0].id : ""));
    const worldErr = ref("");
    const starting = ref(false);

    /* 清单五字段选项（当前为前端态，数据承接待后续后端字段） */
    const ERA_OPTS = ["一战", "二战", "冷战", "近现代"];
    const TONE_OPTS = ["轻松", "正剧", "诡异", "自定义"];
    const LEN_OPTS = ["短", "中", "长", "自定义"];
    /* 构造下拉（剧情下拉 AI随机/自行编写/混合 已废——「来源」概念消除；
       构造 = 引力源类型 outline/time/goal/hybrid，默认 hybrid，开局定死游戏中不可改） */
    const GRAVITY_OPTS = [
      { v: "outline", label: "大纲-主线" },
      { v: "time", label: "时间导向" },
      { v: "goal", label: "目标导向" },
      { v: "hybrid", label: "混合" },
    ];

    /* 剧情随机生成（前端本地种子池；无「KP推荐」按钮——与随机生成功能重叠） */
    const PLOT_SEEDS = [
      "租屋广告照片里，那扇窗本不该是开着的。",
      "图书馆系统里出现一条你没借过的取书记录，预约人写着你的名字。",
      "港口小镇连续三晚停电，电工检查后坚持说线路没有问题。",
      "你收到一封没有邮票的信，邮戳日期是下周。",
      "医学院的地下标本室最近换了新锁，钥匙登记簿上只有两把。",
      "老宅阁楼的灰尘上，有一串从里侧走向门口的赤脚印。",
    ];

    /* ---- 区块展开/收起（并行任意顺序；收起后可重开修改 = 清单"返回上一项修改"）---- */
    function openSection(s) {
      charErr.value = ""; worldErr.value = "";
      if (s === "char" && section.value !== "char" && !Object.keys(attrs.value).length) {
        rollCharacter();                // 开窗即自动掷属性
      }
      if (s === "world" && section.value !== "world" && !cfgInfo.value && !cfgErr.value) {
        loadConfig();                   // 打开即预取默认沙盒（成功路径）
      }
      section.value = section.value === s ? "" : s;
    }

    /* ---- 掷骰（attrs/rollMeta，chip 重建=选中清空）---- */
    async function rollCharacter() {
      rolling.value = true;
      try {
        const d = await api("GET", "/api/character/roll");
        attrs.value = d.attributes;
        rollMeta.value = d;
      } finally { rolling.value = false; }
    }

    /* ---- 属性两档：随机=重掷 / 手动=预填编辑 ---- */
    const creationC = Vue.computed(() => rollMeta.value.creation || {});
    const manualTotal = Vue.computed(() => creationC.value.manual_total ?? 460);
    const attrMax = Vue.computed(() => creationC.value.attr_max ?? 90);
    const attrMin = Vue.computed(() => creationC.value.attr_min ?? 15);
    const manualSum = Vue.computed(() =>
      Object.values(manualAttrs.value).reduce((a, b) => a + (+b || 0), 0));
    const manualLeft = Vue.computed(() => manualTotal.value - manualSum.value);
    const manualOver = Vue.computed(() => manualLeft.value < 0);

    function pickAttrMode(m) {
      attrMode.value = m;
      charErr.value = "";
      if (m === "roll") rollCharacter();
      else if (m === "manual" && !Object.keys(manualAttrs.value).length) {
        manualAttrs.value = { ...attrs.value };   // 手动起点 = 当前骰值
      }
    }
    function clampAttr(k) {
      let v = Math.round(+manualAttrs.value[k] || 0);
      if (v < attrMin.value) v = attrMin.value;
      if (v > attrMax.value) v = attrMax.value;
      manualAttrs.value[k] = v;
    }

    /* ---- 技能分配：总池 300 自由分配，单项钳 [基础值, 75]，神话禁点 ---- */
    const freePoolC = Vue.computed(() => rollMeta.value.free_pool || {});
    const poolPoints = Vue.computed(() => freePoolC.value.points ?? 300);
    const poolCap = Vue.computed(() => freePoolC.value.cap ?? 75);
    const noPointSet = Vue.computed(() => new Set(freePoolC.value.no_point_skills || []));
    function spentExcept(exK) {
      const base = rollMeta.value.skill_defaults || {};
      let s = 0;
      for (const [k, v] of Object.entries(skillAlloc.value)) {
        if (k === exK || noPointSet.value.has(k)) continue;
        const b = base[k] ?? 0;
        s += Math.max(0, Math.min(+v || b, poolCap.value) - b);
      }
      return s;
    }
    const poolLeft = Vue.computed(() => poolPoints.value - spentExcept(null));
    const skillUps = Vue.computed(() => {   // 确认步摘要：有增量的项
      const base = rollMeta.value.skill_defaults || {};
      return Object.entries(skillAlloc.value)
        .filter(([k, v]) => !noPointSet.value.has(k) && (+v || 0) > (base[k] ?? 0))
        .map(([k, v]) => `${k} ${base[k] ?? 0}→${v}`);
    });
    /* 技能网格化——禁点技能（克苏鲁神话，键=后端 no_point_skills 下发）置尾，其余保原序 */
    const skillList = Vue.computed(() => {
      const entries = Object.entries(rollMeta.value.skill_defaults || {});
      return [...entries.filter(([k]) => !noPointSet.value.has(k)),
              ...entries.filter(([k]) => noPointSet.value.has(k))];
    });
    /* 两段背景合成（性格走 traits 独立通道落 core.traits） */
    const bgSummary = Vue.computed(() => {
      const parts = [];
      if (fBg.value.trim()) parts.push("身份背景：" + fBg.value.trim());
      if (fHistory.value.trim()) parts.push("过往经历：" + fHistory.value.trim());
      return parts.join("\n");
    });
    /* 气泡上限（后端下发 ui.traits_max/possessions_max，前端不硬编码；roll 未回时用默认） */
    const uiCaps = Vue.computed(() => rollMeta.value.ui || {});
    const traitsMax = Vue.computed(() => uiCaps.value.traits_max ?? 8);
    const itemsMax = Vue.computed(() => uiCaps.value.possessions_max ?? 15);
    function addTrait() {
      const v = fTraitInput.value.trim().slice(0, uiCaps.value.trait_max_chars ?? 16);
      if (!v || fTraits.value.includes(v) || fTraits.value.length >= traitsMax.value) return;
      fTraits.value.push(v);
      fTraitInput.value = "";
    }
    function removeTrait(i) { fTraits.value.splice(i, 1); }
    function addItem() {
      const v = fItemInput.value.trim().slice(0, uiCaps.value.item_max_chars ?? 20);
      if (!v || fItems.value.includes(v) || fItems.value.length >= itemsMax.value) return;
      fItems.value.push(v);
      fItemInput.value = "";
    }
    function removeItem(i) { fItems.value.splice(i, 1); }
    /* 携带物摘要 + 最终照带清单（气泡数组直传，无文本解析） */
    const itemsSummary = Vue.computed(() =>
      fItems.value.length ? fItems.value.join("、") : "无");
    const finalPossessions = Vue.computed(() =>
      fItems.value.filter(n => !dropped.value.includes(n)));
    function initAlloc() {
      if (Object.keys(skillAlloc.value).length) return;
      const o = {};
      for (const [k, v] of Object.entries(rollMeta.value.skill_defaults || {})) o[k] = v;
      skillAlloc.value = o;
    }
    function bumpSkill(s, d) {
      if (noPointSet.value.has(s)) return;
      const base = (rollMeta.value.skill_defaults || {})[s] ?? 0;
      const cur = +skillAlloc.value[s] || base;
      let v = cur + d;
      const room = poolPoints.value - spentExcept(s);   // 本项可用余池
      if (d > 0) v = Math.min(v, base + Math.max(0, room));
      skillAlloc.value[s] = Math.max(base, Math.min(poolCap.value, v));
    }
    function setSkill(s, raw) {
      if (noPointSet.value.has(s)) return;
      const base = (rollMeta.value.skill_defaults || {})[s] ?? 0;
      let v = Math.round(+raw || base);
      const room = poolPoints.value - spentExcept(s);
      v = Math.min(v, base + Math.max(0, room));        // 超池压回余池顶
      skillAlloc.value[s] = Math.max(base, Math.min(poolCap.value, v));
    }

    /* ---- 步骤流转（上一步/下一步；数据随组件态保留 = 步骤回退）----
       属性步→技能步：手动档超限拦截 + 分配表初始化（仅首次，回退重进保留编辑） */
    function nextStep() {
      if (step.value === 1) {
        if (attrMode.value === "manual" && manualOver.value) {
          charErr.value = `属性总和 ${manualSum.value} 超出上限 ${manualTotal.value}，请调低后再继续`;
          return;
        }
        charErr.value = "";
        initAlloc();
      }
      if (step.value < 3) step.value++;
    }
    function prevStep() { if (step.value > 0) step.value--; }

    /* ---- 确认步：完成创卡 → 审卡（一次审人物卡+携带物）→ charDone（审卡不阻塞）----
       空名校验文案；重复点击「完成创卡」= 天然重审入口 */
    async function finishChar() {
      if (!fName.value.trim()) { charErr.value = "给调查员起个名字吧"; return; }
      charErr.value = "";
      reviewing.value = true; reviewRes.value = null; reviewErr.value = "";
      dropped.value = []; kept.value = [];
      try {
        const kp = store.kps.find(k => k.id === kpSelEff.value) || {};
        reviewRes.value = await api("POST", "/api/character/review", {
          name: fName.value.trim(),
          age: +fAge.value || 26,
          gender: fGender.value.trim(),
          bg: bgSummary.value,
          items: [...fItems.value],   // 气泡数组直传（无文本解析）
          era: prefs.value.era,
          module_hint: (cfgInfo.value && cfgInfo.value.module_id) || "",
          kp_name: kp.name || "", kp_desc: kp.desc || "",
        });
      } catch (e) {
        reviewRes.value = null;
        reviewErr.value = "审卡者暂时离席……本次携带物将全部照带。";   // 降级行
      } finally { reviewing.value = false; }
      charDone.value = true;
      // 审卡后面板留在确认步（不过项处置需要面板可见）；收起由玩家手动完成
    }
    /* 不过项处置（无否决权：改掉/坚持照带；未处置默认照带） */
    function toggleDrop(n) {
      const i = dropped.value.indexOf(n);
      if (i >= 0) dropped.value.splice(i, 1); else dropped.value.push(n);
    }
    function toggleKeep(n) {
      const i = kept.value.indexOf(n);
      if (i >= 0) kept.value.splice(i, 1); else kept.value.push(n);
    }

    /* ---- 模组配置加载（成功回显档案名/基调；响应含 module_id/tone；失败 api() 已提取 detail）---- */
    async function loadConfig() {
      cfgLoading.value = true; cfgErr.value = "";
      try {
        cfgInfo.value = await api("POST", "/api/module_config/load", { path: cfgPath.value.trim() });
      } catch (e) {
        cfgInfo.value = null;
        cfgErr.value = e.message;
      } finally { cfgLoading.value = false; }
    }

    function confirmWorld() {
      worldErr.value = "";
      worldDone.value = true;
      section.value = "";
    }

    function randomPlot() {
      prefs.value.plot = PLOT_SEEDS[Math.floor(Math.random() * PLOT_SEEDS.length)];
    }

    /* ---- 开始探险（开局链）---- */
    async function startAdventure() {
      if (starting.value) return;
      if (!fName.value.trim()) {        // 最终提交点兜底校验
        charErr.value = "给调查员起个名字吧";
        section.value = "char";
        return;
      }
      starting.value = true; worldErr.value = "";
      try {
        const res = await api("POST", "/api/session/new", {
          name: fName.value.trim(),
          age: +fAge.value || 26,       // 26 岁缺省
          gender: fGender.value.trim(),
          bg: bgSummary.value,          // 两段合成（性格走 traits）
          attributes: attrMode.value === "manual" ? { ...manualAttrs.value } : { ...attrs.value },
          skills: { ...skillAlloc.value },   // 完整分配字典（空 = 服务端回退旧逻辑）
          occupation_skills: [],             // 兼容字段传空（服务端 skills 分支优先）
          mode: store.mode,                  // 新局快照当前显示模式（会话级存档记忆）
          traits: fTraits.value.filter(Boolean),     // 性格标签（落 core.traits）
          possessions: finalPossessions.value,   // 审卡后照带清单（键在=照传，引擎不追加固定两件）
          world_prefs: { ...prefs.value },       // era/tone/length/gravity_type/extra/plot（plotMode 来源概念已废；gravity_type=构造，引擎落 gravity_source 地基）
        });
        store.sessionId = res.session_id;
        store.rollMeta = rollMeta.value;   // 掷骰记录透传（角色档案馆「属性来源」数据源；须在 resetNewFlow 清空之前）
        store.messages = [];            // 清空消息流
        resetNewFlow();                 // 下次进入为干净三段式
        location.hash = "#/game";
        await runRound("__START__");    // 开场轮
      } catch (e) {
        worldErr.value = "开局失败：" + e.message;   // 页面内错误行
      } finally { starting.value = false; }
    }
    function resetNewFlow() {
      step.value = 0;
      attrs.value = {}; rollMeta.value = {};
      attrMode.value = "roll"; manualAttrs.value = {}; skillAlloc.value = {};
      fName.value = fAge.value = fGender.value = "";
      fTraits.value = []; fTraitInput.value = "";   // 气泡态复位
      fBg.value = fHistory.value = "";
      fItems.value = ["手电筒", "记事本"]; fItemInput.value = "";   // 预填两件（可删可改）
      reviewing.value = false;          // 审卡态复位
      reviewRes.value = null; reviewErr.value = ""; dropped.value = []; kept.value = [];
      kpSel.value = "";               // 复位 → 回落缺省分身（列表首位）
      charDone.value = false; worldDone.value = false; section.value = "";
      cfgPath.value = ""; cfgInfo.value = null; cfgErr.value = "";
      prefs.value = { era: "", tone: "", length: "", gravity_type: "hybrid", extra: "", plot: "" };
    }

    const startReady = computed(() => charDone.value && worldDone.value);
    const finalAttrs = computed(() =>
      attrMode.value === "manual" ? manualAttrs.value : attrs.value);
    const attrSummary = computed(() =>
      Object.entries(finalAttrs.value).map(([k, v]) => k + v).join("  "));

    return { store, section, charDone, worldDone, step, stepNames,
             attrs, rollMeta, attrSummary,
             attrMode, manualAttrs, manualTotal, attrMax, attrMin, manualSum, manualLeft, manualOver,
             poolPoints, poolCap, noPointSet, poolLeft, skillUps, skillAlloc,
             fName, fAge, fGender, fTraits, fTraitInput, addTrait, removeTrait, traitsMax,
             fBg, fHistory, charErr, rolling,
             fItems, fItemInput, addItem, removeItem, itemsMax, itemsSummary, finalPossessions,
             reviewing, reviewRes, reviewErr, dropped, kept, toggleDrop, toggleKeep,
             cfgPath, cfgInfo, cfgLabel, cfgErr, cfgLoading, prefs, worldErr, starting,
             ERA_OPTS, TONE_OPTS, LEN_OPTS, GRAVITY_OPTS, startReady, ATTR_NAMES,
             kpSel, kpSelEff, skillList, bgSummary,
             openSection, rollCharacter, nextStep, prevStep,
             pickAttrMode, clampAttr, bumpSkill, setSkill,
             finishChar, loadConfig, confirmWorld, randomPlot, startAdventure };
  },
  template: `
  <div class="view-page">
    <div class="welcome-card new-flow">
      <h2>新建模组</h2>
      <p class="new-sub">前两项任意顺序完成，随后【开始探险】解锁。</p>

      <!-- 「继续当前局」并入新建模组入口（SPA 内存态，刷新后消失） -->
      <div class="resume-row" v-if="store.sessionId" data-test="resumeRow">
        <span>有一场进行中的探险正等着你。</span>
        <a href="#/game" class="btn btn-accent" data-test="btnResume">继续当前局</a>
      </div>

      <!-- 区块1：选择角色（四步向导） -->
      <div class="flow-block" :class="{ done: charDone }">
        <div class="flow-head" @click="openSection('char')" data-test="headChar">
          <span class="flow-badge">1</span><b>选择角色</b>
          <span class="flow-state">{{ charDone ? "✓ 角色已就绪" : (section === "char" ? "" : "未开始") }}</span>
        </div>
        <div class="flow-body" v-if="section === 'char'">
          <div class="wizard-steps">
            <span v-for="(s, i) in stepNames" :key="s" :class="{ on: step === i }">{{ i + 1 }}. {{ s }}</span>
          </div>

          <div v-if="step === 0" class="wizard-pane">
            <!-- 姓名/年龄/性别一行三列，腾出纵向空间给三段背景 -->
            <div class="id-row">
              <label>姓名 *
                <input v-model="fName" data-test="fName" placeholder="调查员姓名">
              </label>
              <label>年龄
                <input v-model="fAge" type="number" min="15" max="90" placeholder="26" data-test="fAge">
              </label>
              <label>性别
                <input v-model="fGender" placeholder="可留空" data-test="fGender">
              </label>
            </div>
            <label>性格（标签气泡）</label>
            <div class="tag-chips" data-test="traitChips">
              <span class="tag-chip" v-for="(t, i) in fTraits" :key="t" :data-test="'traitChip_' + i">
                {{ t }}<button class="tag-x" @click="removeTrait(i)" :data-test="'traitX_' + i" aria-label="删除">×</button>
              </span>
              <input class="tag-input" v-model="fTraitInput" data-test="fTraitInput"
                     placeholder="性格标签" maxlength="16" @keyup.enter="addTrait">
              <button class="tag-add" @click="addTrait" :disabled="fTraits.length >= traitsMax"
                      data-test="btnAddTrait" aria-label="添加">＋</button>
            </div>
            <div class="dim-note" v-if="fTraits.length >= traitsMax">已达上限 {{ traitsMax }} 个标签</div>
            <label>身份背景</label>
            <textarea v-model="fBg" rows="2" placeholder="职业、出身、社会关系……" data-test="fBg"></textarea>
            <label>过往经历</label>
            <textarea v-model="fHistory" rows="2" placeholder="塑造 TA 的关键事件……" data-test="fHistory"></textarea>
            <label>随身携带物（审卡者会过目；可删可改）</label>
            <div class="tag-chips" data-test="itemChips">
              <span class="tag-chip" v-for="(it, i) in fItems" :key="it" :data-test="'itemChip_' + i">
                {{ it }}<button class="tag-x" @click="removeItem(i)" :data-test="'itemX_' + i" aria-label="删除">×</button>
              </span>
              <input class="tag-input" v-model="fItemInput" data-test="fItemInput"
                     placeholder="携带物" maxlength="20" @keyup.enter="addItem">
              <button class="tag-add" @click="addItem" :disabled="fItems.length >= itemsMax"
                      data-test="btnAddItem" aria-label="添加">＋</button>
            </div>
            <div class="dim-note" v-if="fItems.length >= itemsMax">已达上限 {{ itemsMax }} 件</div>
          </div>

          <div v-else-if="step === 1" class="wizard-pane">
            <div class="pane-hint">属性由规则引擎掷出（程序裁决，AI 不参与）。随机可反复重掷；手动自由分配（总和 ≤ {{ manualTotal }}，单项 {{ attrMin }}~{{ attrMax }}）。</div>
            <div class="mode-tabs" data-test="attrTabs">
              <button :class="{ on: attrMode==='roll' }" @click="pickAttrMode('roll')" data-test="tabRoll">🎲 随机</button>
              <button :class="{ on: attrMode==='manual' }" @click="pickAttrMode('manual')" data-test="tabManual">✍ 手动</button>
            </div>
            <!-- 随机：只读九宫格 -->
            <div v-if="attrMode !== 'manual'" class="attr-grid" data-test="attrGrid">
              <div class="attr-cell" v-for="(v, k) in attrs" :key="k"><label>{{ k }}{{ ATTR_NAMES[k] ? "（" + ATTR_NAMES[k] + "）" : "" }}</label><b>{{ v }}</b></div>
            </div>
            <!-- 手动：9 项编辑 + 实时剩余点数 + 超限提示 -->
            <div v-else>
              <div class="alloc-bar" :class="{ over: manualOver }" data-test="allocBar">
                剩余点数 <b data-test="manualLeft">{{ manualLeft }}</b> / {{ manualTotal }}
                <span class="alloc-note">单项 {{ attrMin }}~{{ attrMax }}</span>
                <span class="alloc-err" v-if="manualOver" data-test="manualOver">超出 {{ -manualLeft }} 点，请调低后再继续</span>
              </div>
              <div class="attr-grid" data-test="manualGrid">
                <div class="attr-cell" v-for="(v, k) in manualAttrs" :key="k">
                  <label>{{ k }}{{ ATTR_NAMES[k] ? "（" + ATTR_NAMES[k] + "）" : "" }}</label>
                  <input type="number" :min="attrMin" :max="attrMax" v-model.number="manualAttrs[k]"
                         @change="clampAttr(k)" :data-test="'m_' + k">
                </div>
              </div>
            </div>
            <button class="btn" v-if="attrMode === 'roll'" @click="rollCharacter" :disabled="rolling" data-test="btnRoll">🎲 重新掷骰</button>
            <div class="form-err" v-if="charErr" data-test="charErr">{{ charErr }}</div>
          </div>

          <div v-else-if="step === 2" class="wizard-pane">
            <div class="alloc-bar" :class="{ over: poolLeft < 0 }" data-test="poolBar">
              剩余点数 <b data-test="poolLeft">{{ poolLeft }}</b> / {{ poolPoints }}
              <span class="alloc-note">单项上限 {{ poolCap }}；灰色技能不可加点</span>
            </div>
            <!-- 网格卡片（一行 5-6 张），禁点技能置尾（skillList） -->
            <div class="skill-alloc" data-test="skillAlloc">
              <div class="sa-row" v-for="([s, v]) in skillList" :key="s"
                   :class="{ locked: noPointSet.has(s) }" :data-skill="s">
                <div class="sa-top">
                  <span class="sa-name">{{ s }}</span>
                  <span class="sa-base">基础 {{ v }}</span>
                </div>
                <div class="sa-ctrl">
                  <template v-if="!noPointSet.has(s)">
                    <button class="sa-btn" @click="bumpSkill(s, -1)" :data-test="'dec_' + s">−</button>
                    <input class="sa-input" type="number" :value="skillAlloc[s]"
                           @change="setSkill(s, $event.target.value)" :data-test="'inp_' + s">
                    <button class="sa-btn" @click="bumpSkill(s, 1)" :data-test="'inc_' + s">＋</button>
                  </template>
                  <span v-else class="sa-locked" data-test="noPointTag">不可加点</span>
                </div>
              </div>
            </div>
          </div>

          <div v-else class="wizard-pane">
            <div class="confirm-row"><span>姓名</span><b>{{ fName || "—" }}</b></div>
            <div class="confirm-row"><span>年龄 / 性别</span><b>{{ +fAge || 26 }} · {{ fGender || "未指定" }}</b></div>
            <div class="confirm-row"><span>属性</span><b class="mono">{{ attrSummary || "—" }}</b></div>
            <div class="confirm-row"><span>技能分配</span><b>{{ skillUps.length ? skillUps.join("、") : "未分配（全部基础值）" }}</b></div>
            <!-- 性格行（fTraits 表单态直达；bg 两段前行首=恢复原三段语义序；
                 bg-cell 复用=字重 400 与他处 chips 同视觉；空数组整行卸载） -->
            <div class="confirm-row" v-if="fTraits.length" data-test="confTraits"><span>性格</span><b class="bg-cell"><span class="skill-grid"><span v-for="t in fTraits" :key="t" class="skill-chip">{{ t }}</span></span></b></div>
            <div class="confirm-row"><span>背景</span><b class="bg-cell">{{ bgSummary || "—" }}</b></div>
            <div class="confirm-row"><span>携带物</span><b class="bg-cell">{{ itemsSummary }}</b></div>
            <!-- 审卡面板：审卡者身份+人物卡评价+台词+物品逐项（无否决权） -->
            <div class="review-panel" v-if="reviewRes" data-test="reviewPanel">
              <div class="review-head">审卡者 · {{ reviewRes.reviewer }}</div>
              <div class="review-note" v-if="reviewRes.card_note">{{ reviewRes.card_note }}</div>
              <div class="review-msg">{{ reviewRes.message }}</div>
              <div class="review-item" v-for="(it, i) in reviewRes.items" :key="it.name"
                   :class="{ bad: !it.ok }" :data-test="'revItem_' + i">
                <span class="review-verdict">{{ it.ok ? "✓" : "✗" }}</span>
                <span class="review-item-name">{{ it.name }}</span>
                <span class="review-reason" v-if="it.reason">{{ it.reason }}</span>
                <span class="review-ops" v-if="!it.ok">
                  <button class="btn review-btn" :class="{ on: dropped.includes(it.name) }"
                          @click="toggleDrop(it.name)" :data-test="'revDrop_' + i">改掉</button>
                  <button class="btn review-btn" :class="{ on: kept.includes(it.name) }"
                          @click="toggleKeep(it.name)" :data-test="'revKeep_' + i">坚持照带</button>
                </span>
                <span class="review-persisted" v-if="kept.includes(it.name)">（按你的坚持照带）</span>
              </div>
              <div class="review-tail">未处理的物品将按你的坚持照带——世界会记住的。</div>
            </div>
            <div class="review-err" v-if="reviewErr" data-test="reviewErr">{{ reviewErr }}</div>
            <div class="review-reviewing" v-if="reviewing" data-test="reviewing">审卡者正在查看你的调查员……</div>
            <div class="form-err" v-if="charErr" data-test="charErr">{{ charErr }}</div>
          </div>

          <div class="wizard-nav">
            <button class="btn" v-if="step > 0" @click="prevStep" data-test="btnPrev">← 上一步</button>
            <span v-else></span>
            <button class="btn" v-if="step < 3" @click="nextStep" data-test="btnNext">下一步 →</button>
            <button class="btn btn-accent" v-else @click="finishChar" :disabled="reviewing" data-test="btnFinish">{{ reviewing ? "审卡中…" : "完成创卡" }}</button>
          </div>
        </div>
      </div>

      <!-- 区块2：选择世界（模组配置 + 清单五字段 + 剧情框） -->
      <div class="flow-block" :class="{ done: worldDone }">
        <div class="flow-head" @click="openSection('world')" data-test="headWorld">
          <span class="flow-badge">2</span><b>选择世界</b>
          <span class="flow-state">{{ worldDone ? "✓ 世界已定" : (section === "world" ? "" : "未开始") }}</span>
        </div>
        <div class="flow-body" v-if="section === 'world'">
          <!-- 路径包装为「选择世界档案」（功能不变：留空=沙盒默认，路径输入保留） -->
          <div class="arch-box">
            <div class="arch-head" data-test="archHead">选择世界档案</div>
            <div class="cfg-load">
              <input v-model="cfgPath" data-test="cfgPath" placeholder="世界档案路径（留空 = 沙盒默认世界）">
              <button class="btn" @click="loadConfig" :disabled="cfgLoading" data-test="btnLoadCfg">载入档案</button>
            </div>
            <div class="arch-note">留空直接进入沙盒默认世界；也可粘贴已有世界档案的路径载入。</div>
            <div class="cfg-ok" v-if="cfgInfo" data-test="cfgOk">已载入档案：{{ cfgLabel }} · 基调「{{ cfgInfo.tone }}」</div>
            <div class="form-err" v-if="cfgErr" data-test="cfgErr">{{ cfgErr }}</div>
          </div>

          <div class="pref-grid">
            <label>时代
              <select v-model="prefs.era"><option value="">—</option><option v-for="o in ERA_OPTS" :key="o">{{ o }}</option></select>
            </label>
            <label>基调
              <select v-model="prefs.tone"><option value="">—</option><option v-for="o in TONE_OPTS" :key="o">{{ o }}</option></select>
            </label>
            <label>时长
              <select v-model="prefs.length"><option value="">—</option><option v-for="o in LEN_OPTS" :key="o">{{ o }}</option></select>
            </label>
            <label>构造
              <select v-model="prefs.gravity_type" data-test="gravitySel">
                <option v-for="o in GRAVITY_OPTS" :key="o.v" :value="o.v">{{ o.label }}</option>
              </select>
            </label>
          </div>
          <label class="pref-extra">补充
            <textarea v-model="prefs.extra" rows="2" placeholder="对这个世界，还想补充点什么……"></textarea>
          </label>

          <!-- 选择KP = 分身列表单选（数据源 = 设置页 KP 管理栏 store.kps） -->
          <div class="kp-box">
            <div class="kp-head" data-test="kpHead">选择KP</div>
            <div class="kp-hint">今晚由哪位 KP 审卡、定主持风格？（暂不入局）新增分身请前往「设置 → KP 分身」。</div>
            <div class="kp-list" data-test="kpPick">
              <div v-for="k in store.kps" :key="k.id" class="kp-item"
                   :class="{ on: kpSelEff === k.id }" @click="kpSel = k.id"
                   :data-test="'kp_' + k.name">
                <b>{{ k.name }}</b>
                <span class="kp-item-desc">{{ k.desc }}</span>
              </div>
            </div>
          </div>

          <div class="plot-box">
            <div class="plot-head">剧情构想</div>
            <textarea v-model="prefs.plot" rows="3" data-test="plotInput" placeholder="写下你想要的剧情走向（手写，或点「随机生成」后再改成你想要的）"></textarea>
            <div class="plot-actions">
              <!-- 只保留随机生成（「KP推荐」与随机生成重叠） -->
              <button class="btn" @click="randomPlot" data-test="btnRandomPlot">随机生成</button>
            </div>
          </div>

          <div class="wizard-nav">
            <span></span>
            <button class="btn btn-accent" @click="confirmWorld" data-test="btnConfirmWorld">确认世界配置</button>
          </div>
        </div>
      </div>

      <!-- 区块3：开始探险（charDone && worldDone 解锁；审卡后台进行不主动显示） -->
      <div class="flow-block flow-start">
        <button class="btn btn-accent btn-start" :disabled="!startReady || starting"
                @click="startAdventure" data-test="btnStart">
          {{ starting ? "正在进入…" : "开始探险" }}
        </button>
        <div class="start-hint" v-if="!startReady">完成「选择角色」与「选择世界」后解锁</div>
        <div class="form-err" v-if="worldErr" data-test="worldErr">{{ worldErr }}</div>
      </div>
    </div>
  </div>`,
};
