# Shenting · TRPG Narrative Engine

> AI tells the story. The program enforces the rules.

**Shenting is a local-first TRPG narrative engine. COC is the current reference world.**

**AI handles narration. The program owns character state, dice, HP/SAN, items, places, and time.**

**Version 0.4.0-alpha** · source-run · AGPL-3.0

> **Content note:** cosmic horror, violence, and psychological discomfort. Fictional,
> unofficial, not affiliated with Chaosium. See [CONTENT_WARNING.md](CONTENT_WARNING.md).

## Screenshots

| Landing | KP desktop |
|---|---|
| ![Landing](docs/screenshots/landing.png) | ![KP desktop](docs/screenshots/coc-home.png) |

**中文 README:** [README.md](README.md) · **10-minute demo:** [docs/DEMO.md](docs/DEMO.md)

## Quick start

This repository runs from source. There is no pip package.

**Windows (recommended):**

```bat
start.bat
```

**Offline demo (no API key):**

```powershell
python -m pip install -r requirements.txt
$env:ENGINE_MOCK=1
python main.py
```

Open <http://127.0.0.1:8000/coc/>.

**Real model:** copy `.env.example` to `.env`, set `DEEPSEEK_API_KEY`, and run `python main.py`.

## Tests

Run the open-source guard **before** smoke/engine: smoke writes real
`logs/observability/*.json`, and a non-empty `logs/` is a real artifact, not a false alarm.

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

## What it is

- A playable COC world: character creation, skill/SAN checks, HP/SAN, items, places, time, saves, KP desktop;
- A state layer: AI proposes; the program validates, accepts, rejects, or undoes a write;
- A protocol/example layer: `docs/PROTOCOL.md`, a 296-line minimal kernel, executable invariants;
- 26 independently switchable modules; the companion line is a separate product.

## What it solves

Not "no hallucinations". It prevents hallucinations from being written into state:

- prompt-only: the model treats last turn's invented letter as this turn's fact;
- function calling: a tool can fail while the narration still says success;
- long campaigns: HP/SAN/items/places/time drift, and prompt patches cannot repair it.

## Comparison (same model, same 120 inputs, one continuous session)

| Approach | Who owns state | Who resolves checks | p50 latency / total tokens | Typical failure |
|---|---|---|---|---|
| Prompt-only | model memory | model itself | 1.13s / 1.28M | invented letter becomes fact |
| Function calling | tools, no single arbiter | model may call tools | 2.20s / 4.55M | tool fails, narration says success |
| Shenting default | program | player rolls, program resolves | 2.78s / 1.50M | semantic judgment still by AI |
| Shenting full reference | program | player rolls, program resolves | 3.94s / 1.83M | same, slower and costlier |

This is not "better everywhere": prompt-only is fastest and cheapest; function calling
is closer to a general agent. Shenting is harder on **who owns state and who approves a
write**, at the cost of more calls, more tokens, and higher latency. It guarantees
process/state reliability, not semantic truth.

## Hosted black-box fact channel (ASSI Fact Anchor API)

This repository open-sources the **tail-fact baseline**: the program builds a fixed fact sheet and injects it as part of each turn's message assembly.

A separate **hosted black-box fact-anchor API** is available for comparison with an enhanced fact channel. Only the service entry point and test contract are public:

- API docs: <http://47.242.165.58:8092/docs>
- Health: <http://47.242.165.58:8092/health>
- Endpoint: `POST /v1/fact-anchor/test` with `baseline` / `anchored` modes

**The hosted service and its internal construction are not included in this repository.** The repository does not provide its prefix template, trigger conditions, injection implementation, or internal evaluation data. See [docs/HOSTED-FACT-CHANNEL.md](docs/HOSTED-FACT-CHANNEL.md).

> Experimental test service, no production SLA. Do not send keys, private data, or sensitive content.

## Boundaries

- It does **not** guarantee semantic correctness; the AI still judges facts and places;
- It does **not** guarantee zero hallucinations; it guarantees they are not written into state;
- 19 direct AI calls and 4 `character_setup` injections are still historical exceptions;
- only one COC world is implemented; a second ruleset is future work;
- no multiplayer, worldbook, semantic memory, Docker image, or GIF yet;
- query evidence gating is experimental: it checks citation existence and falls back to controlled extraction when filtering leaves no text, but does not prove semantic truth; see [KNOWN_ISSUES.md](KNOWN_ISSUES.md) for the 30-query readout;
- dependencies are not locked; run `pip-audit` before production.

## License

- COC line: AGPL-3.0, see [LICENSE](LICENSE).
- Companion line: independent product, interface only, not in this repository.
- "Shenting" name/marks are not licensed with the code.
- Unofficial COC-compatible implementation; no affiliation with Chaosium Inc.
