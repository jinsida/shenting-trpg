# 一键试玩 · 10 分钟

> 不需要 API Key。**双击 `start_demo.bat`** 就能看到一场 Mock 跑团
> （开场 + 3 个玩家回合），并逐轮打印叙事、检定和角色状态。

## 1. 一键跑（Windows）

双击仓库根目录的：

```text
start_demo.bat
```

它做三件事：

1. `set ENGINE_MOCK=1` —— 固定离线 Mock，不读 API Key；
2. `python examples\quickstart_demo.py` —— 预建角色 + 载入短模组 + 跑 3 轮；
3. `pause` —— 看完再按键关闭窗口。

也可以在命令行里跑同一脚本：

```bat
python -B examples\quickstart_demo.py
```

前置条件：Python 3.10+，并已安装依赖：

```bat
python -m pip install -r requirements.txt
```

## 2. 你会看到什么

（以下为示例输出；骰值每局随机，成败档位会变。）

```text
模块：26
短模组：灯塔最后一夜（10–15 分钟试玩）
基调：诡异｜年代：1920年代，新英格兰海岸｜地点：灰港镇外海的旧灯塔

角色：林远（27，男，记者）
属性：STR=45 CON=50 SIZ=55 DEX=60 APP=55 INT=70 POW=50 EDU=75 LUK=50
技能：侦查 50、图书馆使用 50、心理学 50、聆听 50、说服 40
状态：HP 10/10｜SAN 50/99

── 第 1 轮 ──
玩家：我推开虚掩的门，仔细调查灯塔值班室。
检定：侦查（技能 50）｜d100 = 56 → 失败
叙事：
......
状态：HP 10/10｜SAN 50/99｜状态 健康
```

- 角色「林远」的属性与技能是**固定值**，不掷骰、不随机；
- 3 轮分别触发一次**技能/属性检定**（侦查、幸运、力量），骰值与成败等级由
  程序规则引擎结算，叙事由 Mock 后端给出；
- Mock 是为了“无 Key 也能跑通流程”，文本是罐头剧本，不代表真实模型质量；
- 引擎会顺带打印少量调试行（`[round_start]`、`[fact_sheet]`、`[poss_diag]`），
  属正常输出，不影响试玩。

## 3. 短模组：灯塔最后一夜

`scenarios/short_demo.json` 是随包短模组，定位是**第一次打开仓库的 10–15 分钟体验**，
不是完整模组：

| 项 | 内容 |
|---|---|
| 年代 | 1920 年代，新英格兰海岸 |
| 地点 | 灰港镇外海的旧灯塔 |
| 基调 | 诡异（`atmosphere_word`：潮声里的低语） |
| 引子 | 灯塔停用三年，守塔人失踪；今夜灯忽然自己亮了；一封迟到十一天的信把你引来 |
| 长度 | 10–15 分钟（视调查路线与掷骰） |
| 边界 | 只使用通用世界字段；线索密度由 KP 与玩家行动决定，不预设剧情 |

想完整玩这个短模组，用网页版（见下一节），在 KP 桌面里新建角色并选择该模组。

## 4. 想继续玩（网页 KP 桌面）

```bat
start.bat
```

然后打开 <http://127.0.0.1:8000/coc/>。有 `.env` 里的 `DEEPSEEK_API_KEY` 就走真实模型；
没有 Key 时自动进入离线 Mock。

网页版界面截图见：

- `docs/screenshots/landing.png`（落地页）
- `docs/screenshots/coc-home.png`（KP 桌面）

## 5. 验证

```bat
python -B tests/test_coc_smoke.py
```

预期输出 `结果：5/5 通过`（引擎装配 / 建局 / 事实清单 / 检定 / 单轮流程）。

## 6. 常见问题与边界

- **没有 API Key 能跑吗？** 能。`start_demo.bat` 固定 `ENGINE_MOCK=1`；
  `quickstart_demo.py` 也在进程内固定 Mock，不读取 Key。
- **试玩会写存档吗？** 演示用临时目录，退出即清理；引擎启动时可能在源码树
  建空的 `logs/`、`saves/`（已列入 `.gitignore`），可安全删除。
- **会占用 8000 端口吗？** 不会。CLI 演示不起 HTTP 服务。
- **能改角色/回合吗？** 可以，改 `examples/quickstart_demo.py` 顶部的
  `ATTRIBUTES` / `SKILL_ADDS` / `ROUNDS` 即可；不改引擎。
- **这不是完整模组**：短模组只有世界字段与引子；不提供预设剧情、结局或完整 NPC 名单。
