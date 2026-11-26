#!/usr/bin/env python3
"""
Quick connectivity check for the configured LLM provider(s).

Usage:
    python scripts/check_provider.py                 # active provider from .env
    python scripts/check_provider.py requesty cerit  # specific providers

Prints base URL, whether a key is present, /models status and a one-token chat
round-trip with token usage and cost. Never prints the key itself.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from autogenbook.providers import PROVIDERS, load_env_files, resolve_provider  # noqa: E402


def check(name: str) -> int:
    os.environ["AUTOGENBOOK_PROVIDER"] = name
    os.environ.setdefault("MCP_GATEWAY_ENABLE", "0")
    try:
        rp = resolve_provider()
    except RuntimeError as exc:
        print(f"[{name}] SKIP: {exc}")
        return 1
    key_set = bool(rp.api_key and rp.api_key != "local")
    print(f"[{name}] base_url={rp.base_url} model={rp.default_model} stream={rp.stream} key_set={key_set}")

    from openai import OpenAI

    client = OpenAI(api_key=rp.api_key, base_url=rp.base_url, timeout=90, max_retries=0)
    t0 = time.time()
    try:
        ids = sorted(m.id for m in client.models.list().data)
        print(f"[{name}] /models OK ({len(ids)} models, {time.time() - t0:.1f}s)")
        if len(ids) <= 20:
            print(f"[{name}]   {ids}")
    except Exception as exc:
        print(f"[{name}] /models ERR after {time.time() - t0:.1f}s: {exc.__class__.__name__}: {str(exc)[:160]}")

    from openrouter_llm import OpenRouterLLM

    llm = OpenRouterLLM()
    t0 = time.time()
    try:
        out, usage = llm.chat(
            [{"role": "user", "content": "Reply with exactly: pong"}],
            return_usage=True,
            allow_tools=False,
        )
        print(
            f"[{name}] chat OK ({time.time() - t0:.1f}s): {out!r} usage={usage} "
            f"cost={llm.get_last_cost_usd()} source={llm.last_cost_breakdown.get('source')}"
        )
        return 0
    except Exception as exc:
        print(f"[{name}] chat ERR after {time.time() - t0:.1f}s: {exc.__class__.__name__}: {str(exc)[:200]}")
        return 1


def main(argv: list[str]) -> int:
    load_env_files()
    names = argv or [os.environ.get("AUTOGENBOOK_PROVIDER", "requesty")]
    rc = 0
    for name in names:
        if name not in PROVIDERS:
            print(f"Unknown provider '{name}'. Known: {', '.join(sorted(PROVIDERS))}")
            rc = 1
            continue
        rc |= check(name)
    return rc


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
