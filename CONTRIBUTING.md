# Contributing to NSE AI Insights Dashboard

Contributions are welcome — bug fixes, strategy research, docs, and
lightweight performance work. This repo is intentionally small
(stdlib-only Python, one vendored Node terminal), so please keep it that way.

## Ground rules

1. **Educational only.** Nothing here may place real trades. Any PR that
   adds order execution, broker order APIs, or auto-trading is out of scope
   and will be declined. Paper simulation only.
2. **Light footprint.** The deployed container has 512 MB RAM. No new
   runtimes, no heavy dependencies, no tick stores. Python side stays
   stdlib-only; check `requirements.txt` before adding anything.
3. **No secrets, ever.** `.env` is gitignored and CI fails on committed
   secrets. Use `.env.example` for new variables (leave values blank).
4. **License.** By contributing you agree your work is released under the
   repo's CC BY-NC 4.0 license (credit + non-commercial).

## Workflow

```powershell
# 1. Fork, branch from main
git checkout -b feat/my-change

# 2. Run locally (needs no keys for the dashboard itself)
python run.py            # NSE dashboard  -> http://127.0.0.1:8775
cd flow; npm start       # flow terminal  -> http://127.0.0.1:4600

# 3. Verify before pushing
python -m py_compile src/nse_heatmap_dashboard/*.py
```

- Keep PRs focused (one change, one description, test evidence).
- Strategy changes (paper engine, filters) must include backtest/paper
  journal evidence — expectancy numbers, not opinions.
- UI changes: check both dark and light themes plus a phone-width viewport.

## What helps most right now

- Paper-journal analysis (veto studies, session-timing stats)
- Docs and screenshots for new pages
- Cold-start and low-RAM profiling on the Render path
- NSE MCP enrichment ideas (free, keyless data only)
