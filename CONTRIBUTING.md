# Contributing

## 先跑什么

**先跑守卫，再跑引擎/冒烟**：冒烟会真实写 `logs/observability/*.json`，非空 `logs/` 会让守卫红；这是产物，不是假红。

```bash
python -m pip install -r requirements.txt
python -B tests/test_no_private_artifacts.py
python -B tests/test_coc_smoke.py
python -B tests/test_state_store_isolation.py
python -B tests/test_state_store_transaction.py
python -B tests/test_llm_aclose.py
python -B tests/test_protocol_wall.py
python -B tests/test_protocol_invariants.py
python -B tests/test_reference_profile.py
python -B tests/test_reference_30.py
```

## 边界

- 本仓库只开 COC 线；伴侣实现/人格/记忆/UI 不在仓库内，不要提交。
- 模块与 AI 通信必须走 `ctx.ai`；新代码绕过协议墙会让 `test_protocol_wall.py` 红。
- 不要提交 `.env`、API key、access_keys、saves、logs、私有语料、评测 GT。
- 不确定的语义判断仍由 LLM；不要把提示词补丁当架构修复。

## 改动纪律

- 先写任务/影响面：改什么、为什么、谁读、跑哪些测试、怎么退。
- 只改申报文件；不要顺手改。
- 行为改动必须带测试；纯文档改动跑 smoke 即可。
- 提交信息写“为什么”，不只写“改了什么”。

## 协议例外

现有例外（`engine/`、`coc/assembly.py`、`coc/character_setup.py`、`coc/reviewer.py`、`coc/fact_checker.py` 及 19 处冻结基线）在 `docs/PROTOCOL.md §3.5`。新增例外必须同时改文档和测试，不允许静默放行。
