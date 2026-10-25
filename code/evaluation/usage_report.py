"""Render code/evaluation/usage_report.md from the usage ledger of the run that produced output.csv.

Every model call is in the ledger. A call served from the on-disk cache keeps the tokens of the original
call, so the report shows both the tokens behind the output and the tokens actually spent in this run.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

from ghost_audit.config import CACHE_DIR, PRICING, PROVIDER

REPORT = Path(__file__).resolve().parent / "usage_report.md"


def _cost(model: str, tin: int, tout: int) -> float | None:
    if model not in PRICING:
        return None
    pin, pout = PRICING[model]
    return (tin * pin + tout * pout) / 1_000_000


def render(n_requests: int, ledger_path: Path = CACHE_DIR / "usage_ledger.json", wall_seconds: float | None = None) -> str:
    records = json.loads(ledger_path.read_text(encoding="utf-8"))
    per_model: dict[str, dict] = defaultdict(lambda: {"calls": 0, "cached": 0, "in": 0, "out": 0, "fresh_in": 0,
                                                      "fresh_out": 0, "purposes": set()})
    for r in records:
        m = per_model[r["model"]]
        m["calls"] += 1
        m["cached"] += r["cached"]
        m["in"] += r["input_tokens"]
        m["out"] += r["output_tokens"]
        if not r["cached"]:
            m["fresh_in"] += r["input_tokens"]
            m["fresh_out"] += r["output_tokens"]
        m["purposes"].add(r["purpose"])

    lines = [
        "# Usage report: final full-dataset run",
        "",
        f"Generated automatically by `code/main.py` on {time.strftime('%Y-%m-%d %H:%M %Z')} from the usage ledger of "
        f"the run that wrote `output.csv` ({n_requests} requests). Provider: **{PROVIDER}**, OpenAI-compatible API.",
        "Prices: USD per 1M tokens from the Fireworks serverless pricing page (read 2026-10-24).",
        "",
        "Responses are cached on disk by a hash of (model, messages, schema). Cached calls keep the token counts of",
        "the original call, so **tokens behind the output** include them; **tokens spent this run** count only fresh calls.",
        "",
        "## Per model",
        "",
        "| Provider / model | Used for | Calls (cached) | Input tokens | Output tokens | Total tokens | Est. cost (USD) |",
        "|---|---|---|---|---|---|---|",
    ]
    tot = {"calls": 0, "cached": 0, "in": 0, "out": 0, "cost": 0.0, "fresh_in": 0, "fresh_out": 0, "fresh_cost": 0.0}
    for model, m in sorted(per_model.items()):
        c = _cost(model, m["in"], m["out"]) or 0.0
        fc = _cost(model, m["fresh_in"], m["fresh_out"]) or 0.0
        lines.append(f"| Fireworks / `{model}` | {', '.join(sorted(m['purposes']))} | {m['calls']} ({m['cached']}) | "
                     f"{m['in']:,} | {m['out']:,} | {m['in'] + m['out']:,} | ${c:.4f} |")
        for k in ("calls", "cached", "in", "out", "fresh_in", "fresh_out"):
            tot[k] += m[k]
        tot["cost"] += c
        tot["fresh_cost"] += fc
    total_tokens = tot["in"] + tot["out"]
    lines += [
        f"| **Overall** | | **{tot['calls']} ({tot['cached']})** | **{tot['in']:,}** | **{tot['out']:,}** | "
        f"**{total_tokens:,}** | **${tot['cost']:.4f}** |",
        "",
        "## Overall",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Requests in the run | {n_requests} |",
        f"| Model calls | {tot['calls']} ({tot['calls'] - tot['cached']} fresh, {tot['cached']} served from cache) |",
        f"| Input / output tokens behind the output | {tot['in']:,} / {tot['out']:,} |",
        f"| Total tokens behind the output | {total_tokens:,} |",
        f"| Average tokens per request | {total_tokens / n_requests:,.0f} |",
        f"| Estimated total cost | ${tot['cost']:.4f} |",
        f"| Estimated cost per request | ${tot['cost'] / n_requests:.6f} |",
        f"| Tokens actually spent this run (fresh calls) | {tot['fresh_in'] + tot['fresh_out']:,} (${tot['fresh_cost']:.4f}) |",
    ]
    if wall_seconds is not None:
        lines.append(f"| Wall-clock time of the run | {wall_seconds:.0f} s |")
    lines += [
        "",
        "## Where the tokens go and why",
        "",
        "- **Intent** is batched: unique request texts (templates repeat) go 25 per call. An item is re-asked alone",
        "  only if the batch answer is missing or disagrees with the deterministic keyword screen. Batching cut intent",
        "  tokens by about 70% versus one call per request, with 0/518 output rows changed (evaluation_report.md, exp. 19).",
        "- **The investigator agent** dominates the cost. It runs only on requests whose deletion run is still",
        "  ambiguous after the deterministic run fingerprint (53 across both request files, down from 180 before the",
        "  fingerprint), as a cascade: glm-5p3-flash investigates every one; only cases it cannot settle with verified",
        "  evidence escalate to glm-5p3 (this run: 10 + 2 verified). Before the fingerprint, escalation cost about $0.50",
        "  per extra verified decision. We keep it because each accepted decision is code-verified against the",
        "  evidence, so it is a correct link, not a guess. Tool results are truncated and calls are capped at 12 per",
        "  case; each step is cached, so reruns cost nothing.",
        "- **Visual extraction** reads the 11 screenshots and 4 PDFs once with two models (primary + second opinion)",
        "  for the cross-model agreement guard against invented IDs. Most of its output tokens are the models' reasoning.",
        "- **Everything else is deterministic code** (parsing, identity resolution, state at audit_at, policy, step",
        "  planning, ordering, validation), so cost does not grow with evidence volume per request.",
    ]
    return "\n".join(lines) + "\n"


def write(n_requests: int, wall_seconds: float | None = None) -> Path:
    REPORT.write_text(render(n_requests, wall_seconds=wall_seconds), encoding="utf-8")
    return REPORT
