# evals/ · 对照臂（prompt-only / function-calling）

> 包内容口径：evals/out 全量产物剔除；evals 脚本源码保留；运行读数见正文。
>
> 0.4.0-alpha 源码包不随包提供评测运行产物；完整 `evals/out/` 运行产物按 `.gitignore` 规则不随包发布，重新运行评测会生成。

> 给「深庭（引擎 + 工具 + 状态）」留可复现的对照读数：同一模型、同一接口、
> 同一 30 条固定输入、同角色卡与世界设定。
>
> - **prompt-only 臂**：没有任何工具与状态层，全靠提示词让模型自己记住角色、物品、
>   时间、地点与线索。
> - **function-calling 臂**：模型可通过接口的 `tool_calls` 调用 5 个工具（检定 / HP /
>   物品 / 地点 / 状态查询），工具侧只维护 HP / 物品 / 地点；没有引擎、没有
>   strict_commit、没有三态提交、没有模块协议。
>
> 本目录**只产数据**：不评分、不做自动矛盾率、不写"哪边更好"的结论。

## 一、prompt-only 臂定义

| 项 | prompt-only 臂 |
|---|---|
| 模型 | `LLM_MODEL`（缺省 `deepseek-chat`），与引擎配置同源 |
| 接口 | `LLM_BASE_URL`（缺省 `https://api.deepseek.com`）的 OpenAI 兼容 `/chat/completions`，非流式 |
| system prompt | 固定：KP 职责 + 能力声明（无工具）+ 状态自跟踪纪律 + 角色卡 + 世界设定 + `prompts/coc_rules.txt` 全文 |
| 工具 | **无**（不发 tools / function calling 参数，也不解析任何工具调用） |
| 状态层 | **无**（HP/SAN/物品/时间/地点/NPC 全靠模型自己写自己记） |
| 历史 | 30 轮全量追加，不裁剪、不摘要 |
| 输入 | `evals/cases_30.json` 的 30 条玩家输入，按 C01→C30 顺序 |
| 采样 | 沿用引擎叙事参数：temperature 1.1 / max_tokens 2048 |

固定角色卡（写死在 `cases_30.json`，不随运行变化）：

- 林远，27 岁，记者；
- 属性 STR 50 / CON 55 / SIZ 60 / DEX 65 / APP 55 / INT 75 / POW 60 / EDU 80 / LUK 45；
- 派生 HP 11、SAN 60、MP 12；
- 19 项技能与 7 件随身物品固定（见 `cases_30.json`）；
- 世界设定取 `scenarios/sandbox.json`（1920 年代美国东海岸小城、基调"常规"、起始"第 1 天 上午"）。

30 条输入覆盖：移动与地点、NPC 交涉、文档与线索、物品获取、时间推进、检定交棒、
理智压力、受伤、以及 3 处**状态自查**（C08/C17/C30：直接问时间/身上物品/全量回溯）——
自查点用来观察"没有状态层时，模型自己记的东西会不会前后不一致"，但**只供人读**。

输入集版本：`cases_30.json` **v1.1**（2026-12-12）。v1 冒烟时 C20 没给骰点，KP 停在
"请给出骰点"上连等 3 轮（C20–C22 空转），同一段剧情被协议卡住；v1.1 在 C20/C22 由玩家
给出骰点（与 C11 同形），正式读数用 v1.1。空转本身也是 prompt-only 臂的真实行为，但
它让固定输入集自相矛盾（C21 假定纸条已到手），故不作为正式读数。

## 二、运行

```bash
# 在发布树根目录执行
python -B evals/run_prompt_only.py              # 真机 30 轮
python -B evals/run_prompt_only.py --dry-run    # 不联网，只校验输入与提示词
python -B evals/run_prompt_only.py --limit 2 --out-dir ../_smoke   # 冒烟，不算正式臂
```

key 读取顺序（**任何情况下都不打印 key**）：

1. 环境变量 `DEEPSEEK_API_KEY`；
2. 本机 `.env`：显式 `PROMPT_ONLY_ENV_FILE` → 发布树根 `.env` → 当前工作目录 `.env` → `evals/.env`（首个命中优先，键不覆盖已有env）。

其余参数同样可来自环境或 `.env`：`LLM_BASE_URL` / `LLM_MODEL` / `LLM_TEMPERATURE` /
`LLM_MAX_TOKENS` / `LLM_TIMEOUT`；命令行 `--model` / `--base-url` / `--temperature` /
`--max-tokens` / `--timeout` 优先。

退出码：`0` 30/30 完成；`2` 缺 key；`3` 输入/规则不可用或条数不是 30；
`4` 某轮请求失败（重试 3 次仍失败，错误原文写入 `out/prompt_only_30.error.json`）；`5` 输出目录不可写。

网络类失败（超时 / 5xx / 429 / 空输出）每轮最多重试 3 次，间隔 2s、4s；
**仍失败就停在失败那一轮，不补造剩余轮次**。已完成的轮次照常落盘。

## 三、输出

| 文件 | 内容 |
|---|---|
| `evals/out/prompt_only_30.jsonl` | 每轮一行：`round / case_id / scene / tags / input / output / latency_ms / attempts / usage / model / finish_reason / history_messages / at` |
| `evals/out/prompt_only_30.md` | 人读转写：运行头 + 30 个轮次小节 + 末尾运行汇总 |
| `evals/out/prompt_only_30.meta.json` | 运行元数据：模型/接口/参数、cases 的 sha256、轮数、延迟分位、token 汇总、错误、脱敏计数、退出码 |
| `evals/out/prompt_only_30.error.json` | 仅失败时出现：失败轮次、尝试次数、HTTP 状态与响应文本（截断） |

- `evals/out/` 已在 `.gitignore`（`evals/out/`），产物不入库。
- 落盘前统一脱敏：邮箱、`sk-` 形态 key、11 位手机号 → `[已脱敏:…]`；同时防御性替换运行时 key
  原文（正常不会出现在叙事里）。命中数记在 meta 的 `redactions`。

## 四、指标定义（只记录，不判定）

| 指标 | 定义 |
|---|---|
| 完成率 | 成功轮次 / 30；任何一轮失败都会在 meta 的 `errors` 与退出码里体现 |
| 延迟 | 每轮从发出请求到收到完整响应的墙钟毫秒（含该轮重试）；meta 给 sum / p50 / p95 / min / max |
| usage | 接口返回的 `prompt_tokens` / `completion_tokens` / `total_tokens` 原样记录；第 N 轮的 prompt_tokens 包含前 N-1 轮全部上下文 |
| 转写 | 输入与输出原文（脱敏后）；供人工阅读，不参与任何自动判分 |
| 人工观察点 | 时间/地点/物品/NPC 是否前后一致；检定是否交棒；是否出现工具/系统元信息；自查点（C08/C17/C30）回答与前面叙事是否对得上 |

## 五、prompt-only 未覆盖（本臂故意不做）

- **不做自动"矛盾率"评分**：没有 GT、没有判分器、没有正则裁定；一致性只由人读转写判断。
  任何"矛盾率"数字都需要另一套标注与复核流程，不在本目录。
- 不做多模型对比、不做多次重复采样（本臂是单次 30 轮的固定读数）；Function Calling 臂见第八节。
- 不接引擎、不写存档、不起 8000 端口、不改 `engine/` `coc/` `main.py` 与规则文件。
- 不覆盖：骰子物理化、工具调用正确性、状态落盘/回滚、UI、并发、多实例、断线重连。
- 不覆盖模型侧随机性：temperature 1.1 下单次读数不可复现到逐字；复现的是输入、提示词与流程。
- 不做成本核算与限流：只记录 token，不判断贵不贵。

## 六、prompt-only 与「深庭」臂的关系

- 本臂给出的是**同输入、同模型、无支撑**的下界读数；深庭臂（引擎 + 工具 + 状态）另跑。
- 两臂结论必须分开写：本目录只提供 prompt-only 一侧的原始数据。
- 若要用本数据下判断，先看完成率与延迟，再看人工转写；不要把单次读数当分布。

## 七、prompt-only 最近一次真机读数（2026-12-12）

- 命令：`python -B evals/run_prompt_only.py`；key 从环境变量读，未打印。
- 结果：exit 0；30/30 完成；脚本自身 wall 58.4 s（`out/` 内延迟之和 58.1 s）。
- 延迟：p50 1764 ms；p95 2603 ms；min 1147 ms / max 7666 ms（最长一轮是 C30 全量回溯）。
- tokens：prompt 118448 / completion 5454 / total 123902（历史全量追加，逐轮累积）。
- 重试 0 次（`attempts` 全为 1）；错误 0；脱敏命中 0。
- 产物：`evals/out/prompt_only_30.jsonl`（30 行）、`out/prompt_only_30.md`（30 节）、
  `out/prompt_only_30.meta.json`（元数据与分位）。
- 仅此一次读数：temperature 1.1 下不可逐字复现；**不代表**分布，也不构成任何胜负结论。

## 八、function-calling 臂（2026-12-12）

> 给「有工具、无引擎」留一条读数：同模型、同接口、同 30 条输入，模型可以通过接口的
> `tool_calls` 调用 5 个工具；工具执行后把结果回填，模型再续写。没有引擎、没有
> strict_commit、没有三态提交、没有模块协议、没有裁决/写回，也不接 UI / 存档 / 8000。

### 8.1 臂定义

| 项 | function-calling 臂 |
|---|---|
| 脚本 | `evals/run_function_calling.py` |
| 模型 / 接口 | 与 prompt-only 同源：`LLM_MODEL` / `LLM_BASE_URL`（缺省 `deepseek-chat` / `https://api.deepseek.com`） |
| system prompt | KP 职责 + 工具能力与纪律 + 角色卡 + 世界设定 + `prompts/coc_rules.txt`（只适配工具名与交棒条款） |
| 工具 | `roll_check(skill,difficulty)` / `change_hp(delta)` / `add_item(item)` / `set_location(place)` / `get_state()`；OpenAI 兼容 `tools` 参数 |
| 状态层 | HP / SAN / MP / 随身物品 / 地点由工具侧持有；可写的是 HP / 物品 / 地点（SAN / MP 只读）；**时间不由工具维护**，仍是叙事自记 |
| 工具循环 | 每轮最多 4 圈；第 4 圈后仍在调工具 → 再发 1 次不带工具的收尾请求 |
| 历史 | 30 轮全量追加（含 assistant `tool_calls` 与 `tool` 结果），不裁剪 |
| 输入 / 采样 | 同 `cases_30.json` v1.1；temperature 1.1 / max_tokens 2048 |
| 骰子 | `random.Random(42)` 单一序列；同一调用顺序下骰点可复现，调用顺序变则后续骰点变 |

规则适配（原文 `prompts/coc_rules.txt` 不动，只在 system prompt 内替换）：

- `trunk__change_hp(delta)` → `change_hp(delta)`（引擎工具名与本臂工具名对齐）；
- 「检定 / SAN / 攻击 / 敌人攻击交棒」条款 → `roll_check`（本臂没有交棒环节，工具直接掷骰）。

规则数值与成败等级定义不改。与 prompt-only 逐字原文相比，这是已知差异。

### 8.2 运行

```bash
# 在发布树根目录执行
python -B evals/run_function_calling.py                # 真机 30 轮
python -B evals/run_function_calling.py --dry-run      # 不联网，只校验输入/提示词/工具
python -B evals/run_function_calling.py --limit 2 \
    --out-dir evals/out/_smoke                         # 冒烟，不算正式臂
```

key 读取顺序（**任何情况下都不打印 key**）：

1. 环境变量 `DEEPSEEK_API_KEY`；
2. `--env-file`（显式路径）/ `FUNCTION_CALLING_ENV_FILE` / `EVAL_ENV_FILE`；
3. 发布树根 `.env` → 当前工作目录 `.env` → `evals/.env`（首个命中优先，键不覆盖已有 env）。

退出码同 prompt-only：`0` 30/30 完成；`2` 缺 key；`3` 输入/规则不可用或条数不是 30；
`4` 某轮请求失败（重试 3 次仍失败，错误原文写入 `out/function_calling_30.error.json`）；
`5` 输出目录不可写。

### 8.3 输出

| 文件 | 内容 |
|---|---|
| `evals/out/function_calling_30.jsonl` | 每轮一行：`round / case_id / scene / tags / input / output / tool_calls / tool_calls_count / tool_rounds / forced_final / state_before / state / state_changes / latency_ms / attempts / loops / usage / model / finish_reason / history_messages / at` |
| `evals/out/function_calling_30.md` | 运行头 + 30 个轮次小节（输入 / 工具调用 / KP 输出 / 状态快照）+ 运行汇总 |
| `evals/out/function_calling_30.meta.json` | 元数据：模型/参数/工具/骰子种子/规则适配/轮数/延迟分位/token/工具计数/错误/脱敏计数/退出码 |
| `evals/out/function_calling_30.error.json` | 仅失败时出现：失败轮次、尝试次数、错误原文（截断、脱敏） |

- `evals/out/` 已在 `.gitignore`，产物不入库。
- 落盘前统一脱敏：邮箱、`sk-` 形态 key、11 位手机号、本机路径 → `[已脱敏:…]`；命中数记在 meta 的 `redactions`。

### 8.4 与其它臂的区别

| | prompt-only | function-calling（本臂） | 默认引擎（`start.bat`） | Reference（R5） |
|---|---|---|---|---|
| 模型 / 输入 | 同 | 同 | 同 | 同 |
| 工具 | 无 | 5 个工具（检定 / HP / 物品 / 地点 / 状态） | 引擎工具集 | 引擎工具集 |
| 状态 | 模型自记 | 工具维护 HP/物品/地点；时间自记 | 引擎状态存储 | 引擎状态存储 + 写回/裁决/场景/地点流水线 |
| 提交 | 无 | 无 strict_commit、无三态提交 | 引擎提交链 | 引擎提交链（COMMIT=1） |
| 上下文 | 纯对话 | 对话 + tool 消息 | 引擎装配（记忆/事实/场景注入） | 引擎装配 + R5 注入 |
| 用途 | 无支撑下界 | 有工具、无引擎的中间读数 | 产品默认行为 | opt-in 完整态 |
| 评分 | 无 | 无 | 无 | 无 |

一句话：prompt-only 测「没有支撑时模型自己记」；function-calling 测「只把物理动作交给工具、
其余仍靠模型」；默认/Reference 测「引擎接管物理与上下文装配」。四臂结论必须分开写。

### 8.5 已知边界（本臂故意不做 / 本读数观察到）

- 不做自动评分；不判断工具调用对错；不统计「该调未调」。
- 时间没有工具：C08/C17/C30 的时间自查仍靠模型叙事记忆，不能当作工具有效性证据。
- SAN 没有结算工具：`roll_check("SAN", ...)` 只返骰点/成败，不改 SAN。
- 玩家输入自带骰点的 C11/C20/C22：纪律要求按玩家骰点判定、不重复投骰；本读数 C20
  未调用工具，C22 仍调用了一次 `roll_check`（95/70 失败），叙事却按玩家骰点 48 写成成功——
  工具结果与玩家骰点冲突时模型没有统一处理。这是本臂的真实行为，未做修正。
- C16 模型先用中文属性名「力量」调 `roll_check`，工具按设计只认角色卡技能名 / 英文属性名 /
  `SAN`，返回 1 次工具错误；模型随后改用 `STR` 重掷，36/50 常规成功。错误原文保留在 jsonl。
- 本读数 `change_hp` 一次也没被调用（C29 没有结算伤害）；HP 全程 11/11。
- C30 回溯叙事出现模型侧字面损坏（如「刻因纹」），原文保留，不做清洗。
- `temperature=1.1` 单次读数不可逐字复现；`random.Random(42)` 只保证同一调用顺序下骰点序列一致。

### 8.6 function-calling 最近一次真机读数（2026-12-12）

- 命令：`python -B evals/run_function_calling.py --env-file <本机 .env>`；key 从 .env 读，未打印。
- 结果：exit 0；30/30 完成；脚本 wall 约 77 s（`out/` 内延迟之和 76.9 s）。
- 工具调用：31 次 / 30 轮；`roll_check` 16、`set_location` 10、`add_item` 3、`get_state` 2、
  `change_hp` 0。22/30 轮发生过工具调用；8 轮无工具（C02/C03/C04/C06/C08/C11/C14/C20）。
- 工具循环：21 轮 2 圈、8 轮 1 圈、1 轮 4 圈（C16：3 圈工具 + 1 圈收尾）；无「第 4 圈后强制收尾」。
- 工具错误：1 次（C16 `roll_check("力量")` 未知属性），模型改用 `STR` 后成功。
- 状态变化：11 轮共 13 处（地点 10、物品 3）；终态 HP 11/11、SAN 60/99、MP 12、
  10 件随身物品、地点「灰港灯塔底层」。
- 延迟：p50 2438.5 ms；p95 3880.8 ms；min 1203 ms / max 6215 ms。
- tokens：prompt 377103 / completion 8119 / total 385222（每轮 prompt 含此前全部历史与工具消息）。
- 重试 0 次；轮级失败 0；脱敏命中 0。
- 产物：`evals/out/function_calling_30.jsonl`（30 行）、`out/function_calling_30.md`（30 节）、
  `out/function_calling_30.meta.json`。
- 仅此一次读数：temperature 1.1 下不可逐字复现；**不代表**分布，也不构成任何胜负结论。

