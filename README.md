# 深庭（Shenting）· TRPG 叙事引擎

> 让 AI 讲故事，让程序执行规则。

**一句话：深庭是一套本地运行的 TRPG 叙事引擎；COC 是当前参考世界背景。**
**AI 负责叙事；程序负责角色状态、骰子、HP/SAN、物品、地点和时间。**

**当前版本：0.4.0-alpha**（源码运行）

> **内容提示：** COC 恐怖题材，可能含恐怖 / 暴力 / 心理不适描写；本项目为虚构娱乐、非官方兼容实现。使用前请阅读 [CONTENT_WARNING.md](CONTENT_WARNING.md)。

## 截图

| 落地页 | KP 桌面 |
|---|---|
| ![落地页](docs/screenshots/landing.png) | ![KP 桌面](docs/screenshots/coc-home.png) |

**English README:** [README_EN.md](README_EN.md) · **10 分钟一键试玩:** [docs/DEMO.md](docs/DEMO.md)

## 快速开始（源码运行）

本包按源码运行：**不提供 pip 安装包**（没有 `pyproject.toml`，没有 wheel），依赖只用
`requirements.txt` 安装。

**Windows（推荐）**：双击或在命令行运行 `start.bat`（自动检查依赖并启动；读 `.env`，
有 Key 走真实 API，无 Key 自动进入离线 Mock）：

```bat
start.bat
```

**离线演练（Mock）手动启动**

CMD：

```bat
python -m pip install -r requirements.txt
set ENGINE_MOCK=1
python main.py
```

PowerShell：

```powershell
python -m pip install -r requirements.txt
$env:ENGINE_MOCK=1
python main.py
```

Linux / macOS：

```bash
python -m pip install -r requirements.txt
export ENGINE_MOCK=1
python main.py
```

打开 <http://127.0.0.1:8000/coc/> 是 KP 桌面。  
真实 API：复制 `.env.example` 为 `.env`，填入 `DEEPSEEK_API_KEY`。

全量测试（推荐；测试套件密闭入口）：

```bash
python -B tests/run_all.py
```

> `run_all` 按文件名顺序连续跑全部 `test_*.py`，只在启动时清一次 `logs/saves`，并给子进程
> 设置测试用 `PYTHONPATH=tests`（关闭测试进程的观测落盘）；结束时校验 `logs/saves/pyc=0`。
> 单独裸跑 `python -B tests/test_x.py` 不会自动加载 `tests/sitecustomize.py`，冒烟/引擎测试
> 仍可能写真 `logs/observability/*.json`；需要单跑时请用 `PYTHONPATH=tests python -B tests/test_x.py`。

## 5 分钟看架构

```bash
python examples/minimal_kernel/demo.py          # 四个通信动作 + 写入前拒绝
python tests/test_protocol_invariants.py        # 通信规则 / 单写 / 拒绝 / 撤销
start_reference.bat                             # 完整参考配置（不是默认）
```

给开发者看的细节：

- [架构导览](docs/ARCHITECTURE-TOUR.md)
- [模块与 AI 的通信规则](docs/PROTOCOL.md)
- [默认配置与完整参考配置](docs/REFERENCE_PROFILE.md)
- [RoundBlueprint / callback 审计合同](docs/ARCHITECTURE.md#七roundblueprint--callback-审计合同)
- [Narrative Coordinates（论文 v0.3）](docs/NARRATIVE-COORDINATES.md)

## 序：深庭能做什么

**深庭不是“一个更会写故事的 KP”，而是一套让 AI 叙事不乱改状态的 TRPG 叙事引擎。**
COC 是当前参考世界背景，不是核心定位。

一句话：**AI 可以建议发生了什么；角色状态、骰子、HP/SAN、物品、地点和时间由程序持有，
程序核对后再写入。核对不过，就拒绝或撤销这次写入。**

### 它解决什么问题

不是“消灭幻觉”，而是**不让幻觉直接写进角色状态**：

- 只靠提示词时，模型会把上一轮自己编的“信件 / 物品 / 地点”当成下一轮事实；
- 只靠函数调用时，工具结果不一定是最终结果：本机基线里，工具掷出 95/70 失败，叙事仍按玩家骰点 48 写成成功；
- 长程跑团里，HP/SAN、物品、地点、时间前后对不上，事后靠提示词补丁修不回来。

深庭把“讲故事”和“记状态”分开：AI 可以建议，但**程序决定接不接受**。

### 与同类比什么

同一模型、同一 120 条输入、同一会话连续跑；本机实测（运行方法见 `evals/README.md`）：

| 做法 | 谁记状态 | 谁判检定 | 中位延迟 / total tokens | 典型问题 |
|---|---|---|---|---|
| 纯提示词 | 模型自己的记忆 | 模型自己判 | 1.13s / 1.28M | 上一轮编的信，下一轮当事实 |
| 函数调用（Function Calling） | 工具，但没有唯一裁判 | 模型可以调工具 | 2.20s / 4.55M | 工具判失败，叙事仍写成成功 |
| 深庭 · 默认 | 程序 | 玩家掷骰，程序结算 | 2.78s / 1.50M | 语义判断仍由 AI，可能翻转 |
| 深庭 · 完整参考 | 程序 | 玩家掷骰，程序结算 | 3.94s / 1.83M | 同上，且更慢更贵 |

这不是“全面优于”的对比：

- 纯提示词最快、最便宜；
- 函数调用的工具形态更接近通用 Agent；
- 深庭在“状态由谁记、写入由谁批”上更硬，代价是**更多调用、更高消耗、更慢**；
- 它保证的是**流程和状态可靠**，不是**语义正确**。

市面上多数 AI KP 项目在比“内容、UI、模组、多人”；但很少有人以追求“已提交状态可追溯、不可静默篡改”的深度体验，深庭试图做到这一点。

> 以上数字来自 `evals/` 的四组同输入 120 轮对比；不是行业基准，也不构成“矛盾率”结论。

## 它怎么做到

- 角色状态只能由程序写入；自然语言不能直接改状态；
- 需要检定时，AI 把“技能 + 难度”交给玩家掷骰，程序按骰点结算；
- 写入前有核对：文本和状态对不上，只标记“文本与状态不一致”，不替玩家改叙事；
- 每项功能可以单独开关；默认配置和完整参考配置分开，不会一启动就全开。

## 托管黑盒事实通道（ASSI Fact Anchor API）

本仓库开源的是**尾插事实基线**（tail-fact baseline）：事实随本轮消息装配注入，由程序生成固定表，不由模型自由记忆。

另有一个独立的**托管黑盒事实锚定 API**，用于对比基线之外的增强事实通道。它只暴露服务入口和测试契约：

- API 文档：<http://47.242.165.58:8092/docs>
- 健康检查：<http://47.242.165.58:8092/health>
- 测试端点：`POST /v1/fact-anchor/test`，支持 `baseline` / `anchored` 两种模式

**该服务和它的内部构造方式不包含在本仓库中**：本包不提供前缀模板、触发条件、注入实现或内部评测数据。它用于验证“开源基线 vs 托管增强通道”的区别；具体边界见 [docs/HOSTED-FACT-CHANNEL.md](docs/HOSTED-FACT-CHANNEL.md)。

> 这是实验性测试服务，不是生产 SLA；不要把密钥、个人隐私或敏感数据放进请求。

## 它不保证什么

- 不保证 AI 讲的故事语义正确；“事实是否矛盾”“地点是否成立”仍由 AI 判断，可能翻转；
- 不保证 AI 不产生幻觉；它保证的是**幻觉不会被直接写进状态**；
- 不保证长程叙事一定更好；目前只有 120 轮本机读数，没有行业基准。

## 已知限制

- “只显示当前场景人物”默认关闭；默认显示全局 NPC 名单，完整参考配置才打开；
- 地点树有“人当地点 / 回廊成新根”等错位，尚未完全同步；
- 询问证据门为实验性能力：校验引用存在性，过滤后正文为空时走受控抽取回退；引用校验不等于语义证明，真实 30 条读数见 [KNOWN_ISSUES.md](KNOWN_ISSUES.md)；
- 通信规则仍有历史例外：19 处模块直接调 AI、`character_setup` 的 4 处直接把内容塞进上下文，尚未改完；
- Windows 优先；CI workflow（`.github/workflows/ci.yml`）已含 `windows-latest` 与 `ubuntu-latest`（Linux），Python 3.12/3.13；**已在 GitHub Actions 实跑通过**（2026-12-22，run `51103352923`）；macOS 不在 CI 内；
- 依赖没有锁版本；生产部署请自行锁定并跑 `pip-audit`；
- 截图与英文 README 已补；短试玩是 10–15 分钟演示，不是完整模组；暂无 GIF；
- 公开测试包括冒烟、通信规则、状态读写安全、整段写入、完整参考配置和 30 轮离线演练；完整内部测试链不随包发布。

## 伴侣线

伴侣（陪伴聊天）是独立产品。本包**只发布占位接口**：

- [`companion/INTERFACE.md`](companion/INTERFACE.md)
- `companion/` 只有占位文件；`/companion/` 返回 404；
- 不包含人格、记忆、节律、伴侣提示词或 `web_companion/`。

## 许可

- **COC 线开源**：代码与随包文档：**AGPL-3.0**，见 [`LICENSE`](LICENSE)；
- **伴侣线独立**：伴侣是独立产品，只给接口，不随本仓库发布；
- 「深庭」名称与标识不随代码许可；第三方组件与 COC 商标声明见 [`NOTICE`](NOTICE)、[`TRADEMARK.md`](TRADEMARK.md)；
- AGPL 保证修改与网络服务回馈，不限制个人使用；
- 本项目为非官方 COC 兼容实现，与 Chaosium Inc. 无从属关系。
