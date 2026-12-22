/* 历史记录面板（上半 AI 生成经历章节 + 下半玩家自由笔记）
   上半：经历章节——后端暂无章节数据流，结构定死 + 空态占位 +
         前向兼容读取 charCard.chapters（[{title, text}]，将来落卡即亮）。
   下半：玩家自由笔记——纯前端功能，store.notes + localStorage 持久化（main.js 接线）；
         加号扩展新条目，条目可编辑/删除。 */
"use strict";

const HistPanel = {
  name: "HistPanel",
  setup() {
    const chapters = Vue.computed(() => (store.charCard && store.charCard.chapters) || []);

    function addNote() {
      store.notes.push({ text: "", ts: Date.now() });
      /* 新条目渲染后聚焦其输入域（加号扩展的即时书写体验） */
      Vue.nextTick(() => {
        const boxes = document.querySelectorAll(".note-item textarea");
        if (boxes.length) boxes[boxes.length - 1].focus();
      });
    }
    function delNote(i) { store.notes.splice(i, 1); }

    return { store, chapters, addNote, delNote };
  },
  template: `
  <div class="hist-panel">
    <!-- 上半：AI 生成经历章节 -->
    <div class="panel-half hist-upper">
      <div class="sec-title">经历章节</div>
      <div v-if="!chapters.length" class="empty-hint">经历尚在书写——章节将在探险推进中沉淀。</div>
      <div v-for="(c, i) in chapters" :key="i" class="chapter-card">
        <b class="chapter-title">{{ c.title }}</b>
        <p class="chapter-text">{{ c.text }}</p>
      </div>
    </div>

    <!-- 下半：玩家自由笔记（加号扩展） -->
    <div class="panel-half hist-lower">
      <div class="sec-title note-head">我的笔记
        <button class="btn btn-mini note-add" title="新增笔记" @click="addNote">＋</button>
      </div>
      <div v-if="!store.notes.length" class="empty-hint">点击 ＋ 记下你的线索与猜想。</div>
      <div v-for="(n, i) in store.notes" :key="n.ts" class="note-item">
        <textarea v-model="n.text" rows="2" placeholder="自由记录……"></textarea>
        <button class="note-del" title="删除" @click="delNote(i)">✕</button>
      </div>
    </div>
  </div>`,
};
