# claude-code-budget-guard

A tiny, local spend meter and kill-switch for Claude Code (and any agent that writes session logs). **No proxy. Your API key never leaves your machine.** Plain Python 3, zero dependencies.

## Why

Claude Code doesn't write a cost field to its session logs, so you can't actually see what a run cost until the invoice shows up. When I summed my own logs for one heavy day, it came to **~$1,655 in API-equivalent cost - and 93% of it was cache** (cache-reads were ~97% of the token volume). Fresh input + output was under 7%.

Most "Claude Code is expensive" advice is about *reducing* tokens. None of it tells you what you're actually spending, or stops a runaway overnight run. That's what this does.

## What it does

- **`report`** - today's (or all-time) spend, broken down per model, computed from Claude Code's own `~/.claude/projects/**/*.jsonl` logs.
- **`guard`** - watches that number live; warns at 80% of your ceiling, and with `--enforce` hard-stops the run when you cross it.

It is **not a proxy.** It never sees, stores, or forwards your API key - it only reads files Claude Code already writes to disk. That is the whole point: the cheap proxies on GitHub intercept your traffic; this just watches the meter.

## Quick start

```bash
python budget_guard.py report                 # what have I spent today?
python budget_guard.py report --window all     # ...all time
python budget_guard.py guard                    # watch; warn at 80%
python budget_guard.py guard --enforce          # watch; hard-stop at the ceiling
```

Edit one constant at the top (`BUDGET_USD`) and you're done.

## A note on the dollar figure

It's *API-equivalent* spend. If you run Claude Code on an API key, it's your actual bill. If you're on a Max/Pro plan, it's what that usage would have cost on the API - still the right number for "was this run worth it?"

## Pricing

The `PRICING` dict holds per-million-token rates (cache read = 0.1x input, 5-minute write = 1.25x, 1-hour write = 2x - standard Anthropic cache economics). Verify/update it against current model pricing; unknown models are priced as Opus so you never under-count.

## Part of a larger kit

This is one tool from the **[Claude Ops Pack](https://claude-ops-pack.vercel.app)** - six small, auditable tools that make a Claude Code workspace safe to run unattended: this spend cap, a proof-of-success watchdog, a session-memory wrap, snapshot backups, and log rotation. The pack is $29, MIT, 10-minute install.

This file, though, is free. Take it, read it, ship it.

## License

MIT.
