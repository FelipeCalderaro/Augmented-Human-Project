"""The budget view (Settings → Budget): what the agent spends in tokens. Every model request is logged by the LLM
client itself (logs/agent-*.jsonl, "kind": "call"), whoever made it and on whichever runtime: the embedded
llama-server, LM Studio, or an external API. From those: totals, per day and hour, per source, channel, runtime and
model, KV-cache hits, speed; from the run records: latency and the heaviest runs; and what the same traffic would
cost on paid models, to judge whether a bigger hosted model is worth it.
"""
from __future__ import annotations

import json
import statistics
import time
from collections import Counter, defaultdict

from ah import config

# $ per million tokens (input, output, cache read). Anthropic first-party rates, 2026-10-06.
# ponytail: a fixed table; add other providers here when comparing them.
PRICES = {"Claude Haiku 5.5": (0.10, 0.50, 0.01), "Claude Sonnet 5.5": (2.0, 10.0, 0.20),
          "Claude Opus 5.5": (4.0, 20.0, 0.20), "Claude Fable 5.1": (10.0, 50.0, 0.25)}
CACHED_SHARE = 0.8  # a hosted model with prompt caching: system prompt, tools and history are a stable prefix
GPU_KW = 0.35  # an RTX 4090 generating: ~350 W. ponytail: a constant; read the GPU's power draw if it matters
RUNTIMES = {"llama": "embedded llama-server", "lmstudio": "LM Studio", "openrouter": "OpenRouter"}


def openrouter_spend(now: float | None = None) -> dict:
    """{"day", "month"}: dollars OpenRouter charged today and this calendar month, from the metered requests."""
    now = now or time.time()
    today, month = time.strftime("%Y-%m-%d", time.localtime(now)), time.strftime("%Y-%m", time.localtime(now))
    calls = records(time.localtime(now).tm_mday, now)[0]  # this month's days only
    paid = [(time.strftime("%Y-%m-%d", time.localtime(r["ts"])), r.get("cost_usd") or 0) for r in calls
            if r.get("backend") == "openrouter"]
    return {"day": round(sum(c for d, c in paid if d == today), 6),
            "month": round(sum(c for d, c in paid if d.startswith(month)), 6)}


def records(days: int, now: float | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    """(metered requests, runs, tool calls) from the last `days` days. A day logged before the client metered every
    request falls back to its run records (which missed summaries, tuning, prefill and all but a run's last step)."""
    now = now or time.time()
    metered, runs, tools = [], [], []
    for d in range(days):
        f = config.ROOT / "logs" / f"agent-{time.strftime('%Y-%m-%d', time.localtime(now - d * 86400))}.jsonl"
        if not f.exists():
            continue
        calls, legacy = [], []
        for line in f.read_text("utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if "tool" in r:
                tools.append(r)
            elif r.get("kind") == "call":
                calls.append(r)
            elif "channel" in r and "ms" in r:
                legacy.append({**r, "source": f"line:{r['channel']}" if r.get("kind") == "line" else r["channel"]})
                if r.get("kind") != "line":
                    runs.append(r)
        metered += calls or legacy
    return metered, runs, tools


def category(source: str) -> str:
    if source.startswith("line:"):
        return "one-line calls (initiative, summaries, greetings)"
    if source in ("voice", "discord_voice"):
        return "voice"
    if source == "background":
        return "background (jobs, research, rituals)"
    if source in ("upkeep", "reflect", "tuning"):
        return "upkeep (summaries, reflection, self-tuning)"
    if source == "prefill":
        return "prefill (warming the cache while you speak)"
    return "conversations"


def _sum(rs: list[dict]) -> dict:
    tin = sum(r.get("prompt_tokens") or 0 for r in rs)
    tout = sum(r.get("output_tokens") or 0 for r in rs)
    gen = sum(r.get("gen_ms") or r.get("ms") or 0 for r in rs) / 1000
    return {"input": tin, "output": tout, "cached": sum(r.get("cached_tokens") or 0 for r in rs),
            "requests": sum(r.get("requests") or 1 for r in rs),
            "lines": sum(r.get("source", "").startswith("line:") for r in rs), "gen_s": round(gen),
            "tok_s": round(tout / gen, 1) if gen else 0,
            "cost_usd": round(sum(r.get("cost_usd") or 0 for r in rs), 4),  # what OpenRouter actually charged
            "estimated_pct": round(100 * sum(bool(r.get("estimated")) for r in rs) / len(rs)) if rs else 0}


def cost(tin: int, tout: int, price: tuple[float, float, float], cached: bool) -> float:
    pin, pout, pcache = price
    fresh = tin * (1 - CACHED_SHARE) if cached else tin
    return (fresh * pin + (tin - fresh) * pcache + tout * pout) / 1e6


def summary(days: int = 30, now: float | None = None) -> dict:
    now = now or time.time()
    calls, runs, tools = records(days, now)
    day = lambda r: time.strftime("%Y-%m-%d", time.localtime(r["ts"]))  # noqa: E731
    by = lambda key: {k: _sum(v) for k, v in sorted(_group(calls, key).items())}  # noqa: E731
    daily = [{"day": d, **_sum(rs)} for d, rs in sorted(_group(calls, day).items())]
    hours = [0] * 24
    for r in calls:
        hours[time.localtime(r["ts"]).tm_hour] += (r.get("prompt_tokens") or 0) + (r.get("output_tokens") or 0)
    ms = sorted(r["ms"] for r in runs)
    tot = {**_sum(calls), "runs": len(runs)}
    active_days = max(1, sum(1 for d in daily if d["input"]))  # days with token counts (older logs have none)
    per_day = {"input": tot["input"] / active_days, "output": tot["output"] / active_days}
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    return {
        "days": days, "active_days": len(daily), "totals": tot,
        "today": _sum([r for r in calls if day(r) == today]),
        "week": _sum([r for r in calls if r["ts"] > now - 7 * 86400]),
        "per_request": {"input": round(tot["input"] / tot["requests"]) if tot["requests"] else 0,
                        "output": round(tot["output"] / tot["requests"]) if tot["requests"] else 0,
                        "steps_per_run": round(sum(r.get("requests") or 1 for r in runs) / len(runs), 2) if runs else 0},
        "cache_hit_pct": round(100 * tot["cached"] / tot["input"]) if tot["input"] else 0,
        "latency_ms": {"p50": ms[len(ms) // 2] if ms else 0, "p95": ms[int(len(ms) * .95)] if ms else 0,
                       "mean": round(statistics.mean(ms)) if ms else 0},
        "daily": daily, "hours": hours,
        "by_channel": by(lambda r: r["source"]),
        "by_source": by(lambda r: category(r["source"])),
        "by_runtime": by(lambda r: RUNTIMES.get(r.get("backend", ""), r.get("backend") or "not recorded (older logs)")),
        "by_model": by(lambda r: r.get("model") or "not recorded (older logs)"),
        "top_runs": sorted(({k: r.get(k) for k in ("ts", "session", "channel", "prompt_tokens", "output_tokens",
                                                     "requests", "ms", "model")} for r in runs),
                           key=lambda r: -((r["prompt_tokens"] or 0) + (r["output_tokens"] or 0)))[:12],
        "tools": [{"tool": t, "calls": n, "failed": sum(1 for x in tools if x["tool"] == t and not x.get("ok"))}
                  for t, n in Counter(x["tool"] for x in tools).most_common(15)],
        "local": {"gen_hours": round(tot["gen_s"] / 3600, 2), "kwh": round(tot["gen_s"] / 3600 * GPU_KW, 2)},
        "paid": [{"model": m, "period": round(cost(tot["input"], tot["output"], p, False), 4),
                  "period_cached": round(cost(tot["input"], tot["output"], p, True), 4),
                  "month": round(30 * cost(per_day["input"], per_day["output"], p, False), 4),
                  "month_cached": round(30 * cost(per_day["input"], per_day["output"], p, True), 4),
                  "price": {"input": p[0], "output": p[1], "cache_read": p[2]}} for m, p in PRICES.items()],
        "cached_share": CACHED_SHARE, "prices_as_of": "2026-10-06",
    }


def _group(rs: list[dict], key) -> dict[str, list[dict]]:
    out = defaultdict(list)
    for r in rs:
        out[key(r)].append(r)
    return out
