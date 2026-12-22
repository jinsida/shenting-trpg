"""
COC 侧 content 采样策略（自 llm_client 下放）
=============================================
- 只读旁路：真实流式响应结束后采样 content 段落盘 logs/content_samples.log，
  供真机统计 CoT 泄漏频率/轮型/形态
- 门（核心只管门，门后策略归实例）：
  config.CONTENT_SAMPLE_ENABLED（急停）× consent_store.server_content_review（授权门本体=核心观测层）
- 定位：经 engine.llm_client.get_sample_context() 取（核心纯管道）
归属：COC 实例策略
"""
import os

import config  # noqa: E402  # CONTENT_SAMPLE_* 族（config.py 实例侧）
from engine.consent_store import server_content_review as _consent_review_on  # noqa: E402  门本体=consent_store（核心观测层）
from engine.llm_client import get_sample_context  # noqa: E402  定位纯管道（核心）


def log_content_sample(segment: str) -> None:
    """content 采样（三行格式；只读旁路，任何异常静默吞掉）。"""
    try:
        if not config.CONTENT_SAMPLE_ENABLED:
            return
        # 授权门（content_review=false → 对话内容不进可审阅日志）：采样门=双与，
        # CONTENT_SAMPLE_ENABLED（既有急停开关）× content_review 授权（服务器级）。
        # 授权关 = 采样零写入（默认态：无授权文件 → 门恒关，旧行为仅在授权后恢复）。
        if not _consent_review_on():
            return
        text = str(segment or "")
        if not text.strip():
            return                      # 纯工具轮零 content：无样本价值，跳过
        low = text.lower()
        ctx = get_sample_context()
        hits = [p for p in config.CONTENT_SAMPLE_COT_PATTERNS if p in low]
        head = text[:int(config.CONTENT_SAMPLE_HEAD_CHARS)]
        head = head.replace("\r", " ").replace("\n", "⏎")   # 单行化，保三行格式
        log_path = config.CONTENT_SAMPLE_LOG_PATH
        _dir = os.path.dirname(log_path)
        if _dir and not os.path.isdir(_dir):
            os.makedirs(_dir, exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[content_sample] session={ctx['session']} "
                    f"round={ctx['round']} len={len(text)}\n")
            f.write(f"head={head}\n")
            f.write("cot_hit=" + ("true" if hits else "false")
                    + (f" hits={','.join(hits)}" if hits else "") + "\n")
    except Exception:
        pass                            # 诊断日志零阻塞
