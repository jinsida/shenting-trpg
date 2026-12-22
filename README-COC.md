# 深庭 · TRPG 叙事引擎：COC 世界背景单线包

本包是「深庭」TRPG 叙事引擎的 **COC（克苏鲁的呼唤）世界背景**单线源码包：
只开源 COC 这一条世界线，以及它共享的引擎层。

完整说明（快速开始 / 架构 / 可靠性边界 / 已知限制 / 许可）见根目录
[`README.md`](README.md)；一页纸架构见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

- 引擎职责：建卡、属性/技能检定（`coc__check`）、理智检定、玩家掷骰/程序结算、
  事实清单、地点/实体/事件等 26 个可独立开关的模块、存读档；后端 FastAPI
  （`main.py`），前端为 KP 桌面（`web/`）。
- 快速跑（离线演练，无需 API Key）：`set ENGINE_MOCK=1` + `python main.py`，
  打开 <http://127.0.0.1:8000/coc/>。
- 冒烟测试（5 项，不依赖网络）：`python -B tests/test_coc_smoke.py`。
- 伴侣（陪伴聊天）是另一条独立产品线：本包只保留 `companion/` 占位接口，
  `/companion/` 不挂载（404），不含伴侣实现。
