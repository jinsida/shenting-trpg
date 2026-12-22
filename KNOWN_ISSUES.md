# Known Issues · 0.4.0-alpha

> 当前源码树；全量测试 240/240（HYGIENE logs=0 / saves=0 / pyc=0）。
> 本文档只列**已知**，不宣称已解决；不要把“测试通过”误读为“理论上没有缺陷”，也不要把 `0.4.0-alpha` 的实验能力读成稳定记忆。

## 1. 版本与交付边界

- 当前版本：`0.4.0-alpha`；源码运行，不提供 pip 安装包。
- 最新全量测试：240/240；HYGIENE 通过。
- `0.4.0-alpha` 未跑新 100 轮；验证口径见第 7 节。
- CI workflow（`.github/workflows/ci.yml`）已含 `windows-latest` 与 `ubuntu-latest`（Linux）；**已在 GitHub Actions 实跑通过**（2026-12-22，run `51103352923`）；macOS CI 与依赖锁版本仍缺；生产部署需自行锁定依赖并运行 `pip-audit`。

## 2. 实验性 / 默认关闭

- **事实原子化**：`FACT_ATOMIC_ENABLED` 为 `0.4.0-alpha` 实验能力，默认 1；只改抽取提示与上限，原子性仍依赖 LLM 输出和后续验证，不是程序硬约束；未完成端到端验证。
- **槽位检索**：`RECALL_SLOT_ENABLED` 为 `0.4.0-alpha` 实验能力，默认 1；在回忆排序中加入槽位匹配，显式 0 可回退旧排序；不得据此宣称稳定记忆。
- **询问证据门**：`QUERY_EVIDENCE_ENABLED` 默认 1；只做 E# 引用存在性校验，不做语义支持/蕴含判定；证据为空走固定兜底，证据门过滤后正文为空时追加受控抽取；显式 0 可回退。
- `ENTITY_SCAN_ENABLED` 默认 1；显式 0 可回退。本轮的“回检实体扫描/用户提案 pair”默认开启。
- `FACT_WRITEBACK_ENABLED` / `FACT_COMMIT_ENABLED` 默认 1；不同配置下行为可能不同。
- `adjudication` 默认关闭，仍存在直接写入口；未统一到 fact_commit。
- 旧 LLM 裁决/推断路径在部分配置下仍可能未启用或未完整接入。
- **临时藏身**：仅后端骨架（`temporary_hide` 状态 API），尚未接玩家入口/前端；不是玩家可用功能。
- **`fact_link`**：暂不建；当前事实相关能力不包含事实关系链接。

## 3. 地点

- **anchor/local 新 room 与旧预设父级**：地点侧已加入 anchor/local 新 room 规则，但旧预设的父子关系尚未迁移；两套口径仍可能并存，地点树可能继续出现“人当地点 / 回廊成新根”等错位。
- **地点变体**：`note_location` 已支持名称/别名、括号、分隔、方位/结构后缀，但 `无星湖岸·上坡沙地`、`黄王宫门前` 等仍可能未归一或未登记，按 `place_not_registered` 拒绝。

## 4. 已知状态层缺陷

- **条目/实体边界**：`entity_scan` 对物品部件仍可能建独立 item 实体；例如同一骨头被拆成多个 item。设计上部件应是整体实体下的 entry/alias，而不是独立实体。
- **手电基线**：当前 AI 玩家 50 轮开场基线只有折叠地图、外套、皮手套；玩家可在叙事中使用未登记手电，后续才入栏。开场基线/装备门槛未收口。
- **脱鞋/状态**：`coc/status.py` 已提供 condition/equipment 统一原语，但尚未从叙事自动提取“脱鞋”等状态；鞋子也未纳入开场装备。
- **掷骰**：引擎 `check_request` 已产生，但 AI 玩家测试 harness 尚未消费并回执；在真实玩家 UI 中应由前端骰子通道处理。

## 5. 已知公开层叙事问题

AI 玩家 50 轮（ENTITY_SCAN=1）与独立审计发现：

- A30/A31 金属板尺度描述冲突；
- A41/A43 呼吸声连续性疑点；
- A16/A21 水位表述含混（姿态不明，未确认是否矛盾）；
- A29 脱鞋后 A35 直接“鞋踏上去”的穿回省略；
- A06 玩家看地图/试水等动作存在局部漏回执；
- 若干语言混入/病句（`thinner`、`照片被照在胸口`、`实景不软`、`到了地`、`它带着光`、`行头` 等）。

这些属于“概率叙事/文本质量/局部状态衔接”，不否定核心探索体验；在严格发布前应修或声明为已知。

## 6. 未完成的架构项

- 生成期工具的两阶段提案：P1 契约/测试探针已实现，但**生产工具仍未迁移**；P1 开关默认 0，成功轮仍存在生成期直接写。
- 强制冲突注入：已有确定性单轮样本；尚未纳入 50 轮必测臂。
- N-822-47 剩余：adjudication 直接写、物品事实投影、时间权威等。
- `fact_writeback` / `fact_commit` 的拒绝词表（negation_marker/guess_marker）按用户裁决保持保守；未完全解决英文/中文变体与误拒。
- 未做跨产品、外部测试集、独立双评、重复方差；当前只能给内部体验报告，不能宣称“客观稳定优势”。

## 7. 验证边界

### 7.1 测试/读数口径矩阵

| 口径 | 读数 | 入口 | 计数关系与边界 |
|---|---|---|---|
| reference kernel 自测 | **26/26** | `python -B examples/narrative_kernel/test_narrative.py` | `examples/narrative_kernel/` 独立自测，不经过 COC 引擎；计数上作为 examples 入口单列 |
| 主测试套件 | **240/240** | `python -B tests/run_all.py` | 逐文件子进程运行，启动时清理 logs/saves；HYGIENE logs=0 / saves=0 / pyc=0；240 为 `tests/run_all` 的测试文件数 |
| examples 附加 | **+2**（minimal_kernel **5/5**、narrative_kernel **26/26**） | `python -B examples/minimal_kernel/test_minimal.py`；`python -B examples/narrative_kernel/test_narrative.py` | 240 + 2 = **242**；+2 是两个 examples 测试入口，不是 240 之外的 2 条断言 |
| 30 条 query-level 判官输出 | **13 hit / 13 unanswered / 3 wrong / 1 contradiction** | 询问证据门 + 指代澄清路由 + 信息状态因果母体（真实 30 条） | 只证明引用存在/可追溯，**不是语义正确率**；判官列原始读数边界见下 |

> 计数口径：242 = 240（`tests/run_all` 测试文件数）+ 2（examples 的两个独立测试入口）；这是入口计数，examples 断言数不并入 240。
> 判官读数边界：`clarify` 没有独立标签（合理澄清被计入 unanswered）；f5a 被判 hit 但只是询问“哪一块石板”，是假命中；f7b 被判 contradiction 但实际是第 8 轮大圆环刻痕与第 11 轮小圆环的实体/时间错配，不是同实体同时间相反值；按严格“同实体、同槽位、同时间版本、相反值”口径，当前 30 条明确状态矛盾为 **0**。

- 最新全量测试：240/240（`python -B tests/run_all.py`，逐文件运行，清理 logs/saves；HYGIENE 通过）。
- 询问证据门 + 指代澄清路由 + 信息状态因果母体真实 30 条 query-level 判官输出：**13 hit / 13 unanswered / 3 wrong / 1 contradiction**。引用校验只证明引用存在/可追溯，**不等于语义证明**；该读数不是语义正确率，也不能外推为稳定记忆；未跑新 100 轮。
- 该 30 条判官输出**不能直接当召回成绩**：
  - `clarify` 没有独立标签，合理澄清被计入 unanswered；
  - f5a 被判 hit，但回答只是询问“哪一块石板”，是假命中；
  - f7b 被判 contradiction，但实际是第 8 轮大圆环刻痕与第 11 轮小圆环的实体/时间错配，不是同实体同时间相反值；
  - 按严格“同实体、同槽位、同时间版本、相反值”口径，当前 30 条明确状态矛盾为 0。
- 指代解析仍是字面启发式，不是语义消解；“那声音”已不再强制落到最近 NPC，但没有 info 时转澄清，f5b/f5c 仍会在证据与澄清间摇摆。澄清路由只解决“无强指代”，不保证强指代正确。
- 信息状态 `information_state` 与三套因果母体（sound/rumor/state_change）已接入；player_knows_source=false 时只给 observation，不泄露后台 source/cause。
- 事实原子化、槽位检索为 `0.4.0-alpha` 实验能力；事实原子化未完成端到端验证，记忆相关能力未跑新 100 轮；均不构成稳定记忆承诺。
- 历史 50 轮 AI 玩家：P3 默认后 50/50（当时 132 测试基线，`ENTITY_SCAN=1`）；工具两阶段 P1 接入后尚未重跑 50。
- 状态模块：`test_status_module.py` 覆盖 condition/equipment；但没有真实 50 轮脱鞋/中毒自动提取闭环。
- 独立审计只给公开 transcript；状态层结论来自 raw/工具日志，需分开复核。
