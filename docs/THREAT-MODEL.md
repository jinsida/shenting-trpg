# 威胁模型（0.x）

> 目的：说清“默认安全边界”和“公开部署必须自己补什么”，不把本地工具误当公网服务。

## 1. 资产

- API Key（`.env`，模型服务凭据）；
- `saves/` 存档、`logs/` 运行日志、`saves/review/` 审阅副本；
- `logs/content_samples.log`（仅在显式开启 + 授权时）；
- 本机文件系统（模组配置、提示词、工具）；
- 模型输出（可能含注入/越权内容）。

## 2. 信任边界

| 边界 | 默认 | 风险 |
|---|---|---|
| 浏览器 → API | 同源；仅本机 | 无鉴权；公网暴露=任何人可建局/调工具 |
| API → LLM | 你配置的模型服务 | 对话上下文出境；遵循服务方条款 |
| 模块 → 工具 | `ctx.ai.register_tool` + schema + 开关 | 提示注入可诱导工具调用；无用户隔离 |
| 模块 → 文件 | module_config 限 `scenarios/` | 其他端点/存档路径未做系统审计 |
| 仓库 → 发布 | 无 secrets/logs/saves | 误提交 `.env`/日志/审阅副本 |

## 3. 默认控制

- `SERVER_HOST=127.0.0.1`：默认只绑本机；
- 无内置访问码门：公开部署必须自备反向代理/认证/TLS/限流；
- `CONTENT_SAMPLE_ENABLED=0`：默认不写内容采样；
- `TEST_MOCK_CHECK=0`：测试后门默认关，且不在 `.env.example`；
- `module_config` 路径白名单 `scenarios/`；
- 工具注册有 schema/开关门禁；状态写经 StateStore；
- `.gitignore` 忽略 `.env`、`logs/`、`saves/`、`__pycache__`、`*.pyc`。

## 4. 未覆盖/部分覆盖

- **无鉴权/无用户隔离**：多用户公网部署未设计；
- **路径面只审了 module_config**：saves/session/导入端点未做系统渗透；
- **提示注入**：工具 schema 能限制形状，不能阻止恶意内容诱导；
- **依赖**：未锁版本，未跑 `pip-audit`；
- **日志**：可能含对话/路径；默认本地，不代表可公开；
- **模型服务**：数据出境与内容安全由服务方条款决定。

## 5. 公开部署检查

- [ ] 反向代理 + 认证 + TLS + 限流；
- [ ] `SERVER_HOST` 是否必须 `0.0.0.0`；否则保持 `127.0.0.1`；
- [ ] `.env` 权限收紧，密钥不入库；
- [ ] `CONTENT_SAMPLE_ENABLED=0`、`TEST_MOCK_CHECK=0`；
- [ ] `logs/`、`saves/`、`saves/review/` 不公开；
- [ ] 依赖锁版本 + `pip-audit`；
- [ ] 告知用户数据流向模型服务；
- [ ] 安全报告渠道可用（SECURITY.md）。

## 6. 不承诺

不承诺模型输出安全、内容合规、语义正确；只保证流程/状态校验路径。发现漏洞请走 `SECURITY.md`，不要公开可利用细节。
