"""Paths, model choices and run limits. Secrets come from the environment only."""
from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DATASET_DIR = REPO_ROOT / "dataset"
EVIDENCE_DIR = DATASET_DIR / "evidence"
CACHE_DIR = REPO_ROOT / ".cache"
OUTPUT_CSV = REPO_ROOT / "output.csv"

FIREWORKS_BASE_URL = "https://api.fireworks.ai/inference/v1"
MODEL_PREFIX = "accounts/fireworks/models/"

# Chosen by bake-off (code/evaluation/model_selection/bakeoff.py); see evaluation_report.md.
VISION_MODEL = "glm-5p3-flash"
VISION_SECOND_OPINION_MODEL = "deepseek-v4p1-flash"
INTENT_MODEL = "glm-5p3-flash"
# Ownership investigator, run as a cascade: every ambiguous case goes to the first tier; cases it cannot settle
# with verified evidence escalate to the next. Chosen by the agent bake-off (evaluation_report.md).
AGENT_TIERS: list[str] = os.environ.get("GHOST_AGENT_TIERS", "glm-5p3-flash,glm-5p3").split(",")

# Evidence captured after audit_at never decides a state and is never cited. This switch controls whether it may
# still *identify* records (retained records to re-check; which ambiguous account is the requester's). The public
# sample answers rely on it; set GHOST_POST_AUDIT_IDENTIFICATION=0 for the strict reading.
ALLOW_POST_AUDIT_IDENTIFICATION = os.environ.get("GHOST_POST_AUDIT_IDENTIFICATION", "1") == "1"

PROVIDER = "Fireworks AI (serverless)"
# USD per 1M tokens (input, output), docs.fireworks.ai/serverless/pricing, read 2026-10-24.
PRICING: dict[str, tuple[float, float]] = {
    "glm-5p3-flash": (0.15, 0.50),
    "glm-5p3": (1.40, 4.40),
    "deepseek-v4p1-flash": (0.30, 1.20),
    "kimi-k3": (3.00, 15.00),
}


def load_env_file(path: Path = REPO_ROOT / ".env") -> None:
    """Populate os.environ from a local .env without overriding real environment values."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def fireworks_api_key() -> str:
    load_env_file()
    key = os.environ.get("FIREWORKS_API_KEY", "")
    if not key:
        raise RuntimeError("FIREWORKS_API_KEY is not set (export it or add it to .env)")
    return key
