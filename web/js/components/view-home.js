/* 主页着陆 + 主菜单
   角色档案馆解锁（#/chars 独立视图）、模组档案馆独立视图化（#/mods）——
   读档面板（loadPanel 弹层 + openLoad/loadSession 整块）迁往 view-mods（loadSession 逐字
   迁移，读档行为保持一致）；本组件瘦身为纯菜单页。
   世界档案馆（contact_log 消费未实装）入口暂撤，功能实装后恢复（恢复点：本菜单 +1 行）。 */
"use strict";

const ViewHome = {
  name: "ViewHome",
  setup() {
    return { store };
  },
  template: `
  <div class="view-page">
    <div class="welcome-card">
      <h2>守秘人已就位</h2>
      <p>检定结果由规则引擎掷骰判定，KP 只负责讲故事。</p>
      <!-- 主菜单四入口（居中竖排大按钮） -->
      <div class="home-menu" data-test="homeMenu">
        <a href="#/new" class="btn home-menu-btn" data-test="menuNew">新建模组</a>
        <a href="#/chars" class="btn home-menu-btn" data-test="menuCharArchive">角色档案馆</a>
        <a href="#/mods" class="btn home-menu-btn" data-test="menuModArchive">模组档案馆</a>
        <a href="#/settings" class="btn home-menu-btn" data-test="menuSettings">设置</a>
      </div>
    </div>
  </div>`,
};
