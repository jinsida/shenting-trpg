# Changelog

## 0.4.0-alpha

功能：

- 意图路由：新增三意图路由前缀；前缀只注入当前轮 KP 输入。
- 建局 / 地点：编剧背景卡新增必填 `initial_place`；地点侧加入 anchor/local 新 room 规则。
- 记忆相关：事实原子化抽取（提示词级）与回忆槽位检索作为实验能力接入，默认开启，可用开关回退。
- 询问证据门：询问轮加入带编号证据包与引用门；证据门过滤后正文为空时追加受控抽取。
- 临时藏身：落地后端状态骨架（进入 / 离开 / 快照）。

实验与验证边界：

- 事实原子化、槽位检索、询问证据门均为 `0.4.0-alpha` 实验能力，不代表稳定记忆或语义正确；事实原子化仍依赖 LLM 输出与后续验证，不是程序硬约束。
- 询问证据门 + 指代澄清路由 + 信息状态因果母体真实 30 条 query-level 判官输出：13 hit / 13 unanswered / 3 wrong / 1 contradiction。不得直接当召回成绩：clarify 无独立标签、f5a 是假 hit、f7b 是实体/时间错配不是状态矛盾；严格口径明确状态矛盾 0。
- 全量测试 240/240（HYGIENE）；Linux/macOS CI 与依赖锁版本仍缺。
- 指代澄清路由：扫描最近三轮对话，唯一强指代走证据，无/多候选先反问；信息状态新增信息指针与 sound/rumor/state_change 三套因果母体，声音不再强制落到最近 NPC。
- 信息状态 `information_state` 已接入：source=unknown 允许但需模板+provisional；player_knows_source=false 时只给 observation，不泄露后台 source/cause。
- 地点 anchor/local 新 room 规则与旧预设父子关系尚未迁移，两套口径仍可能并存。
- 临时藏身仅后端骨架，未接玩家入口；`fact_link` 暂不建。

## 0.3.1（2026-12-11）

- 版本统一 0.3.1；移除坏 wheel 的 `pyproject.toml`，明确“源码运行”。
- `CONTENT_SAMPLE_ENABLED` 默认 0；`.env.example` 移除测试后门。
- `/api/module_config/load` 限制在 `scenarios/` 白名单。
- 清理死链、`/debug` 引用、logs/saves/pyc。
- 新增 `docs/PROTOCOL.md`：四原语 + async helper、禁止项、三态提交、例外表。
- 新增 `examples/minimal_kernel/`：296 行最小内核。
- 新增协议墙测试：新绕墙必红；现有 19 处冻结基线 + `character_setup` 例外。
- 新增协议不变量测试：墙 / 单写 / 拒绝 / 回滚 / 原语基数。
- 新增 `REFERENCE_PROFILE.md` + `start_reference.bat`：WB/COMMIT/ADJ/SCENE/LOC opt-in。
- 新增 `docs/ARCHITECTURE-TOUR.md` 与 README“5 分钟看架构”。

## 0.3.0（2026-12-10）

- 首个 COC-only 候选包：伴侣只给接口，26 模块，5 项冒烟。

## 从 0.2 迁移（v0.3.x 破坏性变更）

- **建局 schema**：`NewGameReq` 移除 `scenario` 字段，required 收窄为 `[name]`；按 0.2 传 `scenario` 的建局调用（`POST /api/session/new`）需删掉该字段，至少传 `name`，其余 COC 角色字段（age/gender/bg/attributes/skills/possessions/traits…）按新 schema 传。
- **目录重排**：0.2 的 `engine/*` 平铺结构改为 `coc/`（COC 世界背景）+ `engine/`（引擎核心）+ `web/`（UI）；按旧路径引用的脚本、部署配置与文档链接需同步改。
- **依赖缩减**：`requirements.txt` 移除 `sklearn`、`python-multipart`，不再需要这两个包，虚拟环境/镜像可卸载。
- **开源边界（COC-only）**：`governance/`、`research/`、根 `CONSTITUTION.md` 为内部资产，v0.3 起不随 COC-only 开源包发布（有意收紧，非遗漏）。
