# COC 核心 22 模块参考配置

> **本文回答**：核心 22 模块的参考配置是什么、怎么启动、按什么口径验证、哪些还没做。
> **本文不含**：实现细节（以 `config.py` 与各模块源码为准）；不把参考配置称作默认配置。
> **性质**：阶段 1 文档 + 契约测试；不是运行时验证报告。未跑 50 轮、未新增模块、未改产品默认。

## 一、定位

- **默认配置**：`python main.py` / `start.bat`，不设任何开关环境变量；模块开关取 `config.MODULE_DEFAULTS`（26 个模块 = 22 开 + 4 关）。
- **核心 22 参考配置**：现有 `start_reference.bat`（R5 五个 feature 开关，显式 opt-in）＋ 默认模块开关。它**不是新的默认配置**，也不改写 `config.py` 的任何缺省值；只是把「22 个核心模块 + R5 feature 开关」做成一个可复跑、可回退的参考入口。
- **开关法**（宪法第一编 §5）：参考配置的所有开关都能靠不设/显式 `0` 回到默认；封存 4 个模块在参考配置中仍保持关闭。

## 二、核心 22 模块清单（A / B / C）

### A 组：状态记忆优先（11 个）

| # | 模块 | 说明 |
|---|---|---|
| 1 | `module_config_parser` | 模组配置解析 |
| 2 | `world_foundation_slice` | 世界地基切片 |
| 3 | `time_flow` | 时间流管理 |
| 4 | `clue_chain` | 线索链管理 |
| 5 | `structured_extraction` | 结构化提取 |
| 6 | `player_imprint` | 玩家行为印记 |
| 7 | `npc_behavior` | NPC 行为决策 |
| 8 | `social_rapport` | 社交默契 |
| 9 | `world_update` | 世界更新 |
| 10 | `tag_settling` | 标签沉底 |
| 11 | `contact_log` | 接触记录 |

### B 组：状态 + 叙事指令（8 个）

| # | 模块 | 说明 |
|---|---|---|
| 12 | `check_trigger` | 检定触发 |
| 13 | `chaos_seed` | 混沌种子 |
| 14 | `undercurrent` | 暗流涌动 |
| 15 | `major_event` | 重大变故 |
| 16 | `threat_rhythm` | 威胁节奏 |
| 17 | `wild_reversal` | 野性反转 |
| 18 | `consistency_check` | 世界自洽性检测 |
| 19 | `persona_silhouette` | 人格剪影 |

### C 组：纯叙事 / 投影，不承担状态记忆（3 个）

| # | 模块 | 说明 |
|---|---|---|
| 20 | `theme_consistency` | 主题一致性 |
| 21 | `entity_whitelist` | 实体白名单 |
| 22 | `personality_mimicry` | 性格拟态 |

> C 组仍是核心树的一部分，但不作为「记住状态」的目标；只验证不破坏状态与 KP 自主。

## 三、封存模块（4 个，参考配置中保持关闭）

- `player_state_awareness`（玩家状态感知）
- `emotional_response`（情感回应）
- `absurdity_check`（离谱行为检定）
- `personality_mask`（性格假面）

这四个在 `config.MODULE_DEFAULTS` 中默认 `False`，参考配置**不打开**它们；它们不计入核心 22。

## 四、启动方式与配置矩阵

### 4.1 启动

- **默认配置**：`start.bat`（或 `python main.py`，不设开关 env）。
- **核心 22 参考配置**：`start_reference.bat`。它只设置五个 R5 feature 开关（以及 `PYTHONUTF8=1`），然后 `python main.py`；**不设置模块开关**，模块仍走 `config.MODULE_DEFAULTS`（22 开 / 4 关）。
- 启动器不新增、不改行为：`start_reference.bat` 已存在，本次只锁定其内容。

### 4.2 参考开关（R5 五个，写在 `start_reference.bat`）

| 环境变量 | `config.py` 缺省 | 参考配置 | 说明 |
|---|---|---|---|
| `FACT_WRITEBACK_ENABLED` | 1 | **1** | 事实写回 v0；启动器显式置 1，与缺省一致 |
| `FACT_COMMIT_ENABLED` | 1 | **1** | 事实单写入口；启动器显式置 1，与缺省一致 |
| `ADJUDICATION_ENABLED` | 0 | **1** | 冲突判定回流；本参考配置显式打开 |
| `SCENE_SCOPED_ENTITIES` | 0 | **1** | 在场实体按当前场景家族读时投影；本参考配置显式打开 |
| `LOC_INTENT_PIPELINE` | 0 | **1** | 意图驱动地点流水线；本参考配置显式打开 |

> 参考配置 = 这五个开关都显式设 1（可复现），默认配置 = 不设 env、按 `config.py` 缺省解析。

### 4.3 模块与其它 feature 开关矩阵

| 项 | 默认值 | 参考值 | 说明 |
|---|---|---|---|
| 核心 22 模块（A 11 + B 8 + C 3） | 开 | 开 | 不改 `config.MODULE_DEFAULTS` |
| 封存 4 模块 | 关 | 关 | 参考配置不打开 |
| `TOOL_TWO_PHASE_ENABLED` | 0 | 0 | 不翻；两阶段未全量 |
| `STATE_OWNER_ENFORCE` | 1 | 1 | P3 起默认硬校验；显式 0 可急停 |
| `STATE_OWNER_AUDIT` | 0 | 0 | 度量态，不开 |
| `NPC_BEHAVIOR_UNLOCK` | 1 | 1 | 默认解锁首触发；显式 0 可回退原顺序 |
| `KP_READONLY` | 0 | 0 | 参考配置不打开 |
| `UNSUPPORTED_ENTRY_REPAIR_ENABLED` | 0 | 0 | 参考配置不打开 |

### 4.4 打印当前启用模块 / 开关清单

在目标树根目录执行（只读，不写存档/日志）：

```powershell
python -B -c "import config; print('modules_on =', sorted(k for k,v in config.MODULE_DEFAULTS.items() if v)); print('modules_off =', sorted(k for k,v in config.MODULE_DEFAULTS.items() if not v)); print({k: getattr(config,k) for k in ('FACT_WRITEBACK_ENABLED','FACT_COMMIT_ENABLED','ADJUDICATION_ENABLED','SCENE_SCOPED_ENTITIES','LOC_INTENT_PIPELINE','TOOL_TWO_PHASE_ENABLED','STATE_OWNER_ENFORCE','STATE_OWNER_AUDIT','NPC_BEHAVIOR_UNLOCK','KP_READONLY','UNSUPPORTED_ENTRY_REPAIR_ENABLED')})"
```

> 输出应显示 22 个 `modules_on`、4 个 `modules_off`；开关值随当前环境变量解析。参考配置下应在设置 `start_reference.bat` 的五个 env 后执行。

## 五、验证口径

本阶段只验证「配置口径不被写坏」（契约测试 `tests/test_core22_reference.py`）。下列三条是后续阶段的**验收口径**，目前均未宣称完成：

1. **记住状态 / 读回**（阶段 2–3）：
   - 写一次状态 → 下一轮读回；
   - 保存 → 重新加载 → 读回；
   - 多次写入不丢、不重复；
   - 模块关闭后不留下依赖它的空壳状态；
   - 失败时不半写；
   - 跨模块共享状态的写者/读者一致，不产生幽灵状态，保存/读档后关系仍成立。
2. **存档恢复**：状态须随 `StateStore.snapshot()` 落档并可在重新加载后读回；模块实例字段与外部文件仓库不在快照内的边界按阶段 0 合同记录。
3. **不干扰 KP**（阶段 4）：
   - 固定 10 条玩家输入，分别跑默认配置与核心 22 参考配置；
   - 记录每轮隐藏指令数量/优先级/文本长度、系统上下文长度、是否新增强制工具调用；
   - 不允许程序替 KP 决定叙事结果，不允许同一事实重复注入，不允许互相矛盾的指令；
   - 注入数量和上下文长度须有上限；B 组每个新增开启模块都要有开/关样本；
   - 允许「提供事实/状态/候选提示」，不把“有注入”当成“状态有效”。

**阶段 1 契约测试当前锁定的项目**：`config.MODULE_DEFAULTS` 共 26 个；22 个核心默认开、4 个封存默认关；四个封存模块名精确；`start_reference.bat` 存在且含五个 R5 开关；默认 `TOOL_TWO_PHASE_ENABLED=0`。

## 六、未完成项（诚实边界）

- 阶段 2：单模块状态往返（A 组 11 个、B 组状态部分）未做。
- 阶段 3：跨模块共享状态验证未做（`structured_extraction ↔ entity/tag/npc_location`、`world_update ↔ player_imprint` 等）。
- 阶段 4：KP 叙事不干扰对照（默认 vs 核心 22 参考，10 条固定输入）未做。
- 阶段 5：50 轮 + 存档/恢复中段样本 + 状态报告未做；本次**不跑 50、不打包**。
- 阶段 0 合同列出的缺口（存档读回、禁用退化、`reads` 声明缺口、封存依赖等）大部分仍未补；本阶段只新增文档与契约测试。
- `pre_persist` 写环未继续迁移；`TOOL_TWO_PHASE_ENABLED` 保持默认 0。
- 不宣称 P0 / R3 / 开源正式门槛完成；参考配置不是产品默认。

## 七、回滚

- 删除本文件与 `tests/test_core22_reference.py`；如改了 `coc/npc_behavior.py` 注释则恢复，即回到阶段 1 之前（全量 180 个测试文件）。
- 停用参考配置：改用 `start.bat` 或清空五个 env 后重启，行为回到默认配置。
