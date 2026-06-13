#!/usr/bin/env python3
"""budget_guard.py - a local spend cap for Claude Code / agent runs.

Reads Claude Code's OWN local usage logs (the session JSONL files under
~/.claude/projects/), prices the tokens, and tells you what you have spent
today. In `guard` mode it watches that number and, when you cross your ceiling,
runs your halt action so an overnight run cannot quietly bill you for a fortune.

It is NOT a proxy. It never sees, stores, or forwards your API key - it only
reads files Claude Code already writes to disk. That is the whole point: the
cheap proxies on GitHub intercept your traffic; this just watches the meter.

Plain Python 3, no dependencies. Edit the constants below and you are done.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import platform
import subprocess
import sys
import time
from datetime import datetime, timezone

# ---------------------------------------------------------------------------
# CONFIG - edit these two-ish things and you are set.
# ---------------------------------------------------------------------------
BUDGET_USD = 20.0            # daily ceiling. The number you do not want to wake up past.
WARN_AT = 0.80               # warn once you cross this fraction of the ceiling.
POLL_SECONDS = 60            # how often `guard` re-checks. 60 is plenty.

# Where Claude Code writes session logs. Default works on Windows/macOS/Linux.
CLAUDE_DIR = os.path.expanduser(os.environ.get("CLAUDE_PROJECTS_DIR", "~/.claude/projects"))

# What to do when the ceiling is hit. By default we DO NOT kill anything -
# we shout, write a marker, and (optionally) run ON_LIMIT_CMD. Killing a
# process by name is destructive and install-specific, so it is opt-in via
# --enforce + KILL_PATTERN. Safety first; you turn on the hard stop yourself.
ON_LIMIT_CMD = ""            # e.g. a shell command to run once at the ceiling (notify, pause a task).
KILL_PATTERN = "claude"      # with --enforce: process-name substring to terminate. Tune per install.
MARKER = os.path.expanduser("~/.claude/budget_guard.marker")

# Prices are USD per 1,000,000 tokens. cache_write defaults: 5m = 1.25x input,
# 1h = 2x input; cache_read = 0.1x input (standard Anthropic cache economics).
# VERIFY/UPDATE at https://platform.claude.com/docs/en/about-claude/models/overview
PRICING = {
    "claude-opus-4-8":   {"in": 5.0,  "out": 25.0},
    "claude-opus-4-7":   {"in": 5.0,  "out": 25.0},
    "claude-opus-4-6":   {"in": 5.0,  "out": 25.0},
    "claude-fable-5":    {"in": 10.0, "out": 50.0},
    "claude-sonnet-4-6": {"in": 3.0,  "out": 15.0},
    "claude-haiku-4-5":  {"in": 1.0,  "out": 5.0},
}
DEFAULT_PRICE = {"in": 5.0, "out": 25.0}  # unknown model -> price as Opus (do not under-count).


def price_for(model: str) -> dict:
    if not model:
        return DEFAULT_PRICE
    for key, p in PRICING.items():
        if model.startswith(key):
            return p
    return DEFAULT_PRICE


def cost_of(model: str, usage: dict) -> float:
    """USD for one assistant turn's usage block."""
    # Harness sentinels (e.g. "<synthetic>") are not real API calls - never bill them.
    if model and model.startswith("<"):
        return 0.0
    p = price_for(model)
    inp = usage.get("input_tokens", 0) or 0
    out = usage.get("output_tokens", 0) or 0
    cache_read = usage.get("cache_read_input_tokens", 0) or 0
    # Cache creation: use the 5m/1h split when Claude Code provides it, else
    # treat the total as 5m (the API default).
    cc = usage.get("cache_creation") or {}
    w5 = cc.get("ephemeral_5m_input_tokens")
    w1 = cc.get("ephemeral_1h_input_tokens")
    if w5 is None and w1 is None:
        w5 = usage.get("cache_creation_input_tokens", 0) or 0
        w1 = 0
    w5 = w5 or 0
    w1 = w1 or 0
    return (
        inp / 1e6 * p["in"]
        + out / 1e6 * p["out"]
        + cache_read / 1e6 * (p["in"] * 0.1)
        + w5 / 1e6 * (p["in"] * 1.25)
        + w1 / 1e6 * (p["in"] * 2.0)
    )


def start_of_today_utc() -> float:
    now = datetime.now()
    midnight_local = datetime(now.year, now.month, now.day)
    return midnight_local.timestamp()


def spend_since(since_epoch: float) -> tuple[float, dict]:
    """Sum USD across all session JSONLs for turns at/after since_epoch.

    Returns (total_usd, per_model_usd)."""
    total = 0.0
    by_model: dict[str, float] = {}
    pattern = os.path.join(CLAUDE_DIR, "**", "*.jsonl")
    for path in glob.glob(pattern, recursive=True):
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if '"usage"' not in line:
                        continue
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    if o.get("type") != "assistant":
                        continue
                    ts = o.get("timestamp")
                    if ts:
                        try:
                            t = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
                        except Exception:
                            t = None
                        if t is not None and t < since_epoch:
                            continue
                    msg = o.get("message") or {}
                    usage = msg.get("usage")
                    if not usage:
                        continue
                    model = msg.get("model", "")
                    c = cost_of(model, usage)
                    total += c
                    by_model[model] = by_model.get(model, 0.0) + c
        except OSError:
            continue
    return total, by_model


def write_marker(text: str) -> None:
    try:
        os.makedirs(os.path.dirname(MARKER), exist_ok=True)
        with open(MARKER, "w", encoding="utf-8") as fh:
            fh.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " " + text + "\n")
    except OSError:
        pass


def kill_matching(pattern: str) -> str:
    """Terminate processes whose name matches `pattern`. Best-effort, opt-in."""
    try:
        if platform.system() == "Windows":
            subprocess.run(["taskkill", "/F", "/IM", pattern + ".exe"],
                           capture_output=True, check=False)
            return f"taskkill /IM {pattern}.exe issued"
        subprocess.run(["pkill", "-f", pattern], capture_output=True, check=False)
        return f"pkill -f {pattern} issued"
    except Exception as e:  # noqa: BLE001
        return f"kill failed: {e}"


def fmt(total: float, by_model: dict) -> str:
    lines = [f"  spend: ${total:.2f} / ${BUDGET_USD:.2f} ceiling ({total / BUDGET_USD * 100:.0f}%)"]
    for m, c in sorted(by_model.items(), key=lambda kv: -kv[1]):
        lines.append(f"    {m or 'unknown'}: ${c:.2f}")
    return "\n".join(lines)


def cmd_report(window: str) -> None:
    since = start_of_today_utc() if window == "today" else 0.0
    total, by_model = spend_since(since)
    label = "today" if window == "today" else "all-time"
    print(f"Claude Code spend ({label}):")
    print(fmt(total, by_model))


def cmd_guard(window: str, enforce: bool, once: bool) -> None:
    since = start_of_today_utc() if window == "today" else 0.0
    warned = False
    print(f"budget_guard watching: ceiling ${BUDGET_USD:.2f}, poll {POLL_SECONDS}s, "
          f"enforce={'ON' if enforce else 'OFF (warn-only)'}")
    while True:
        total, by_model = spend_since(since)
        if total >= BUDGET_USD:
            print(f"\n*** BUDGET HIT: ${total:.2f} >= ${BUDGET_USD:.2f} ***")
            print(fmt(total, by_model))
            write_marker(f"CEILING hit at ${total:.2f}/{BUDGET_USD}")
            if ON_LIMIT_CMD:
                subprocess.run(ON_LIMIT_CMD, shell=True, check=False)
            if enforce:
                print("  enforcing: " + kill_matching(KILL_PATTERN))
            else:
                print("  warn-only mode: not killing. Re-run with --enforce to hard-stop.")
            return
        if not warned and total >= WARN_AT * BUDGET_USD:
            warned = True
            print(f"\n[warn] ${total:.2f} is past {WARN_AT * 100:.0f}% of your ${BUDGET_USD:.2f} ceiling.")
            write_marker(f"WARN at ${total:.2f}/{BUDGET_USD}")
        if once:
            print(fmt(total, by_model))
            return
        time.sleep(POLL_SECONDS)


def main() -> None:
    ap = argparse.ArgumentParser(description="Local spend cap for Claude Code / agent runs.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="print spend and exit")
    r.add_argument("--window", choices=["today", "all"], default="today")
    g = sub.add_parser("guard", help="watch spend; act at the ceiling")
    g.add_argument("--window", choices=["today", "all"], default="today")
    g.add_argument("--enforce", action="store_true", help="actually terminate the run at the ceiling")
    g.add_argument("--once", action="store_true", help="check once and exit (for cron/marker use)")
    args = ap.parse_args()
    if args.cmd == "report":
        cmd_report(args.window)
    elif args.cmd == "guard":
        cmd_guard(args.window, args.enforce, args.once)


if __name__ == "__main__":
    main()
