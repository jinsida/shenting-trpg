# Privacy

## 数据放在哪

- 存档：本机 `saves/`（按实例可配置）。
- 日志：本机 `logs/`（默认不提交；`.gitignore` 已忽略）。
- 审阅副本：启用内容审阅时，可能写入 `saves/review/`。
- 没有内置遥测；不会主动把存档/日志上传到本项目服务器。

## 内容采样

`CONTENT_SAMPLE_ENABLED` **默认 0**。  
只有显式设为 `1`，且通过数据使用授权（`consent_store.server_content_review`）时，才会把采样段落写入 `logs/content_samples.log`。

## 模型服务

真实 API 模式下，对话上下文会发送给你配置的模型服务（示例为 DeepSeek/OpenAI 兼容接口）。其数据处理遵循该服务方条款，本项目不控制。

## 删除

删除本机 `saves/`、`logs/`、`saves/review/` 即可移除本地数据；本项目不保留云端副本。

## 对外部署

公开部署前请自行配置鉴权、TLS、限流，并告知用户数据流向；本包不内置访问门。
