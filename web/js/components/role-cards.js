/* 通用角色卡片组件
   适用范围：PC 档案（角色档案馆）/ KP 分身（KP 管理）——同一套组件，仅数据源不同。
   布局：卡片网格响应式——宽屏每行 5 格，窄屏 auto-fill 自适应减少；每卡片 = 头像（主）+ 名字（下方）。
   卡片比例：竖版矩形（高 > 宽，约 3:4，aspect-ratio）。
   头像：占位色块（无图像资源；内嵌名字首字低透明度作区分），后期可换玩家上传 / AI 生成。
   卡片信息量：不放大段文本——不显示简介 / 状态等，详情页才展示完整信息。
   点击卡片 → emit("select", id)；详情承接由宿主视图负责（进入详情页）。
   data-test 锚：anchor 字段优先（宿主定名保持既有断言兼容），缺省 rc_{id}。 */
"use strict";

const RoleCards = {
  name: "RoleCards",
  props: {
    items: { type: Array, default: () => [] },   // [{ id, name, anchor?, cls? }]（cls 可选卡片变体类，缺省零影响、向后兼容）
  },
  emits: ["select"],
  setup(props, { emit }) {
    const pick = it => emit("select", it.id);   // 契约：select(id)——宿主凭 id 查自有数据源
    const initial = it => (it.name || "?").slice(0, 1);
    return { pick, initial };
  },
  template: `
  <div class="rc-grid">
    <div class="rc-card" v-for="it in items" :key="it.id" @click="pick(it)"
         :class="it.cls || ''"
         :data-test="it.anchor || 'rc_' + it.id">
      <div class="rc-avatar"><span class="rc-avatar-ch">{{ initial(it) }}</span></div>
      <div class="rc-name">{{ it.name }}</div>
    </div>
  </div>`,
};
