# Usage report: final full-dataset run

Generated automatically by `code/main.py` on 2026-10-25 13:24 IST from the usage ledger of the run that wrote `output.csv` (518 requests). Provider: **Fireworks AI (serverless)**, OpenAI-compatible API.
Prices: USD per 1M tokens from the Fireworks serverless pricing page (read 2026-10-24).

Responses are cached on disk by a hash of (model, messages, schema). Cached calls keep the token counts of
the original call, so **tokens behind the output** include them; **tokens spent this run** count only fresh calls.

## Per model

| Provider / model | Used for | Calls (cached) | Input tokens | Output tokens | Total tokens | Est. cost (USD) |
|---|---|---|---|---|---|---|
| Fireworks / `deepseek-v4p1-flash` | visual_extraction | 15 (15) | 23,778 | 42,875 | 66,653 | $0.0586 |
| Fireworks / `glm-5p3` | agent_ownership | 203 (203) | 373,363 | 43,764 | 417,127 | $0.7153 |
| Fireworks / `glm-5p3-flash` | agent_ownership, intent, intent_batch, visual_extraction | 288 (288) | 535,884 | 143,185 | 679,069 | $0.1520 |
| **Overall** | | **506 (506)** | **933,025** | **229,824** | **1,162,849** | **$0.9258** |

## Overall

| Metric | Value |
|---|---|
| Requests in the run | 518 |
| Model calls | 506 (0 fresh, 506 served from cache) |
| Input / output tokens behind the output | 933,025 / 229,824 |
| Total tokens behind the output | 1,162,849 |
| Average tokens per request | 2,245 |
| Estimated total cost | $0.9258 |
| Estimated cost per request | $0.001787 |
| Tokens actually spent this run (fresh calls) | 0 ($0.0000) |
| Wall-clock time of the run | 1 s |

## Where the tokens go and why

- **Intent** is batched: unique request texts (templates repeat) go 25 per call. An item is re-asked alone
  only if the batch answer is missing or disagrees with the deterministic keyword screen. Batching cut intent
  tokens by about 70% versus one call per request, with 0/518 output rows changed (evaluation_report.md, exp. 19).
- **The investigator agent** dominates the cost. It runs only on requests whose deletion run is still
  ambiguous after the deterministic run fingerprint (53 across both request files, down from 180 before the
  fingerprint), as a cascade: glm-5p3-flash investigates every one; only cases it cannot settle with verified
  evidence escalate to glm-5p3 (this run: 10 + 2 verified). Before the fingerprint, escalation cost about $0.50
  per extra verified decision. We keep it because each accepted decision is code-verified against the
  evidence, so it is a correct link, not a guess. Tool results are truncated and calls are capped at 12 per
  case; each step is cached, so reruns cost nothing.
- **Visual extraction** reads the 11 screenshots and 4 PDFs once with two models (primary + second opinion)
  for the cross-model agreement guard against invented IDs. Most of its output tokens are the models' reasoning.
- **Everything else is deterministic code** (parsing, identity resolution, state at audit_at, policy, step
  planning, ordering, validation), so cost does not grow with evidence volume per request.
