# 统一提取-路由架构（落档版）

状态：**落档；Phase 2 尚未开工**
审计：设计成立（有保留），无否决项
落档日期：2026-12

---

## 1. 定位

后台统一为一个提取-路由内核：

```text
Source → Extraction → EventProposal → Router → Validator
→ RoundChangeSet → Single Commit → Projection / Feedback
```

差异只在 Source 在上下文中的位置、权限、provenance；不按 location/time/HP 等业务域各建一套 LLM 流水线。业务域只提供：

- schema
- validator
- writer

## 2. Source 与 authority

| source_kind | 位置 | authority | 规则 |
|---|---|---|---|
| user_input | KP 之前 | proposal | 只提议 PC 与实体互动；不构成事实 |
| kp_output | KP 之后 | fact_proposal | 世界事件提案；仍须程序校验 |
| tool_result | 工具循环 | program_result | 程序回执；不进 LLM Extraction，直接进 RoundChangeSet |
| status_projection | 每轮投影 | read_only | 不提取、不写 |
| control | 隐藏指令 | read_only | 不提取、不写 |

authority 必须由来源类型决定，调用方不能抬高。`user_input` 永远不是 fact。

## 3. 用户输入范围

只抽 `pc.interaction`：

```text
type: pc.interaction
authority: proposal
payload:
  actor: pc
  target: 实体/引用
  operation: acquire|drop|place|use|move|modify|destroy|examine|attack|talk|other
  instrument, destination
  completion: attempted|outcome_claimed
  modality: asserted|hypothetical|negated|uncertain
quote / provenance / confidence
```

- “我砸碎它”不是事实，只是 attempt/outcome_claimed 提案；
- 未登记目标 → 拒绝获取；
- 没有 writer → pending 或拒绝，不写状态；
- 不能因玩家输入创建物品；
- 时间/世界事件从 `kp_output` 抽，不从 `user_input` 抽。

## 4. KP 输出范围

`kp_output` 为 `fact_proposal`；已接入：

- `location.trajectory`

目标扩展（Phase 4+）：

- `world.time`
- `world.entity` / 登记
- `world.hp`
- `world.npc` / 线索 / 内容
- `world.check`（触发请求）

所有事件都必须：

- 有 quote/provenance/modality；
- 可解析目标或明确 pending；
- 走唯一 writer；
- 不靠 hook 顺序裁决。

## 5. 轮级提交：RoundChangeSet

采用审计裁决 **方案 A**：扩展现有 `engine/tool_proposal.py` 的 `ProposalScope` / `commit_round` 作为唯一轮级事务内核，不另建事件级平行事务层。

需要补齐：

- **读己写视图（M2）**：committed snapshot + 本轮已受理提案叠加读；validator/冲突裁决只读该视图；随提交原子翻转；引用不能逃逸路由阶段。
- **合并键（M3）**：`(round, domain, target)`；双 Source 保留 attribution；写入只允许 fact_proposal 臂；user_input 不直接写位置。
- **生命周期（M4）**：accepted / rejected / pending 三态；no_writer 入 pending 并出现在轮投影；pending 带原因，writer 就位后按队列回放。
- 提交前零写入、原子失败恢复、同轮幂等、evidence/authority 校验；
- 提交后统一投影（事实清单/Blueprint/UI/历史）。

## 6. 迁移路径（严格顺序）

### Phase 2（下一代码节点）：事务内核

- 扩展 `tool_proposal` 为唯一轮级事务内核；
- 纯契约测试，不接业务 schema：
  - 多事件合并；
  - 冲突裁决；
  - 双 Source 合并键；
  - 读己写视图；
  - accepted/rejected/pending；
  - 原子失败恢复；
  - 同轮幂等；
  - 提交前零写入；
  - authority 抬升探针。
- 必须先通过，才进入 Phase 3/4。

### Phase 3：location 迁入提交内核

- `pc.interaction move` 与 `kp_output location.trajectory` 合并进同一变更集；
- 只允许 fact_proposal 臂触发地点写；
- `location_verifier.apply_write` 作为唯一 writer，只由提交阶段调用；
- 删除直写/并行路径；
- 用 50 轮检查地点图、Transfer、PC 地点、投影。

### Phase 4：time schema

- 后台从 KP 输出抽 `world.time`；
- 程序校验/提交；
- 删除 `gen__advance_time` 工具和静态说明；
- 不接玩家输入时间事实。

### Phase 5：实体/登记/获取

- 新事实只来自 KP 输出/后台登记；
- `inventory.ensure_owned` 保持唯一 possessions 写面；
- 收口 M5：登记-获取回路、拒绝回执真实路径；
- f2 铜牌作为回归样本；
- 删除剩余 KP acquire/register 路径。

### Phase 6：HP / NPC / 线索 / 检定

- 逐类 schema/validator/writer；
- 检定：程序触发、玩家掷骰、程序结算；
- 删除对应工具/静态协议。

### Phase 7：静态层清理

- 静态仅留身份/文风/世界物理/判断尺度/OOC；
- 工具清单迁 schema/控制层；
- 检定纪律迁控制层；
- 只读 `query_state` 保留。

### Phase 8：验收/开关退役

- 八类运行时探针；
- 全量测试；
- 50 轮观察；
- 开关退役探针；
- 审计复验后发布。

## 7. 开关退役台账（M6）

| 开关 | 退役条件 | 所属 Phase |
|---|---|---|
| `TOOL_TWO_PHASE_ENABLED` | 轮级提交内核转正，显式 0 回退探针证明拒绝写 | Phase 2 |
| `LOC_INTENT_PIPELINE` | location 走 RoundChangeSet，无直写/并行路径 | Phase 3 |
| `LOCATION_SCENE_GRAPH_ENABLED` | location 提交迁移完成，规则臂仅候选 | Phase 3 |
| `LOCATION_VERIFIER_WRITE` | verifier 是提交阶段唯一 writer，不再靠开关互斥 | Phase 3 |
| `INTENT_SEMANTIC` | 用户输入统一路径稳定，旧字面回退退役 | Phase 5 |

在退役前，每个开关都是显式回退；不得与统一路径默认双跑。

## 8. 不变量

1. 玩家输入只产 proposal，不产事实；
2. 新事实只来自 KP 输出提案或既有世界初始化；
3. 玩家只能获取 KP 已描述且在当前状态的目标；
4. LLM 不写 state；
5. 每个状态只有一个唯一写面；
6. 轮级提交前，各模块不写 state；
7. 同一事件不能由两个写者处理；
8. 不靠钩子顺序裁决冲突；
9. 工具箱/提示词不能成为第二权威；
10. 没有替代路径前不删工具；没有验证前不宣称架构完成。

## 9. 审计必须项闭环状态

| 项 | 内容 | 状态 |
|---|---|---|
| M1 | 方案 A 写入设计 + Phase 2 契约先行 | 已落档；待 Phase 2 |
| M2 | 读己写视图 | 待 Phase 2 |
| M3 | 双 Source 合并键 | 待 Phase 2 |
| M4 | pending 生命周期 | 待 Phase 2 |
| M5 | 登记-获取回路 | 待 Phase 5 |
| M6 | 开关退役台账 | 已落档；待 Phase 8 探针 |

## 10. 证据缺口

审计登记：

- G1：随包缺《统一提取路由内核v0报告》；
- G2：申报 source/ 但源码未随包，只有源码路径/SHA；
- G3：202/202、46/46、54/54 在审计包时点无随包日志。

当前主代理已独立复跑全量：**202/202 PASSED=202 FAILED=0**。
下一轮审计/补件包应附当前 full-tests 日志、两支新测试日志与缺件报告；在补齐前不宣称证据链闭合。
