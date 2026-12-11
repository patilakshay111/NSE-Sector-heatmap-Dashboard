# NSE AI Insights Dashboard

[![Live on Render](https://img.shields.io/badge/live-render-19E58C)](https://nse-sector-heatmap-dashboard.onrender.com/)
[![CI](https://github.com/patilakshay111/NSE-Sector-heatmap-Dashboard/actions/workflows/ci.yml/badge.svg)](https://github.com/patilakshay111/NSE-Sector-heatmap-Dashboard/actions/workflows/ci.yml)
[![License: CC BY-NC 4.0](https://img.shields.io/badge/License-CC%20BY--NC%204.0-lightgrey.svg)](LICENSE)

> **Live app:** https://nse-sector-heatmap-dashboard.onrender.com/
> Live NSE sector intelligence + order-flow terminal + paper-trading journal
> (virtual ₹15L — educational simulator, no real orders, ever).

Live NSE sector intelligence: streaming heatmap, AI-computed market regime,
momentum + breadth analytics, official NSE MCP enrichment, and an Ask-AI
analyst grounded in live market data.

## Start

```powershell
python run.py
```

Then open:

```text
http://127.0.0.1:8775
```

Copy `.env.example` to `.env` and add `GROQ_API_KEY` (free at
https://console.groq.com) to wake up Ask AI. Without keys the dashboard works
fully — only the chat shows offline.

## Environment

| Variable | Where | Purpose |
|---|---|---|
| `GROQ_API_KEY` / `GOOGLE_GENERATIVE_AI_API_KEY` | Both | Ask-Anubhav (Groq first, Gemini fallback) |
| `UPSTASH_REDIS_REST_URL` / `UPSTASH_REDIS_REST_TOKEN` | Both | Visits, snapshot cache, paper mirror |
| `UPSTOX_ACCESS_TOKEN` | Both | Real-time tape (analytics token) |
| `PAPER_REDIS_SYNC=1` | Render only | Paper book survives redeploys |
| `LOCK_SETTINGS=1` | Render only | Flow settings read-only on deployed |
| `HOST=0.0.0.0` | Render only | Reachable container port (never set `PORT` on Render) |
| `TREDYE_EMAIL` / `TREDYE_PASSWORD` / `TREDYE_COOKIE` | Optional | Tredye depth (residential IPs work without any of these) |

Never commit `.env` — CI fails the build if secrets touch the repo. Render
reads everything above from the service environment.

## Production checklist

- [ ] `PAPER_REDIS_SYNC=1` set on Render (journal survives redeploys)
- [ ] UptimeRobot pinging `/api/visits` every 5 min (keeps the free tier warm)
- [ ] Old/stale Render services deleted so the clean URL stays yours
- [ ] `LOCK_SETTINGS=1` on Render, unset locally

## What is inside

- `src/nse_heatmap_dashboard/app.py` — UI/API server, NSE polling client, NSE
  MCP client (stdlib JSON-RPC), insights engine, Ask-AI endpoint
  (Groq primary → Gemini fallback)
- `src/nse_heatmap_dashboard/static/` — dashboard shell (Overview, Flow,
  Heatmap, Sectors, Insights, Paper, Anubhav floating assistant)
- `src/nse_heatmap_dashboard/paper.py` — paper-trading engine (Flow-bias +
  level-trigger, intraday only). Stdlib only, no real orders, ever.
- `flow/` — vendored order-flow terminal (Node service, same repo, same
  container, same-origin proxy)
- NSE data is for informational/educational use (per NSE terms) — commentary
  is not investment advice.

## How it's deployed

Single Docker service on Render (Python 3.13-slim + Node 22 in one image,
`Dockerfile` + `start.sh`). One repo, one service, one URL:

- The Python backend serves the dashboard and reverse-proxies the flow
  terminal same-origin (`/app/*`, `/api/ob/*`, `/api/stock/*`, `/api/events`)
  — no second service, no CORS, phones work out of the box.
- Flow settings are read-only on deployed (`LOCK_SETTINGS=1`, server 403 +
  UI banner); local stays fully editable.
- NSE blocks datacenter IPs, so deployed data rides the NSE MCP
  (`https://mcp.nseindia.in/...`) plus the Redis snapshot cache; the flow
  terminal runs on the live Upstox tape (Tredye depth is IP-gated to
  residential networks, so deployed shows a 10-stock live window while the
  laptop classifies the full 218).
- Light by design for a 512 MB container: stdlib-only Python, no tick stores,
  capped API payloads, atomic JSON writes, Redis only for what must survive
  redeploys.

## Redis (Upstash REST) — what survives a redeploy

Container disks are ephemeral, so anything that must outlive a `git push`
lives in Upstash Redis:

| Key | What | Why Redis |
|---|---|---|
| `nse-insights:visits` | Visit counter (seeded 1000, +1 per browser session) | Survives restarts, UptimeRobot pings it every 5 min |
| `nse-insights:last-snapshot` | Last full market snapshot (7-day TTL) | Cold starts and off-hours boots show last-close data instantly |
| `nse-insights:paper` | Paper-trading book (gated by `PAPER_REDIS_SYNC=1`, set on Render only) | Multi-week journal must not reset on every deploy; local dev stays disk-only so the two books never fight |

Everything else (flow candles, engine DB, paper working file) is local disk —
fast, disposable, rebuilt from the live tape.

## Tech stack

- **Backend:** stdlib-only Python (`http.server`, `urllib`) — no web framework
- **Terminal:** vendored Node.js order-flow engine (WebSocket tape, 5-check
  confluence scoring, order-block zones)
- **Market data:** NSE public feeds + official NSE MCP servers, Upstox
  real-time tape (analytics token), Tredye order-flow depth
- **AI:** Ask-Anubhav grounded analyst (Groq primary → Gemini fallback),
  answers cite live numbers incl. the paper journal
- **State:** Upstash Redis REST for visits / snapshots / paper mirror
- **Hosting:** Render Docker (single service) · **Paper:** virtual ₹15L,
  1.5% risk/trade, Zerodha-style costs on every fill

## Preview

| Overview — regime, world markets, levels, flow | Flow — live order-flow terminal, 218 F&O stocks |
|---|---|
| ![Overview](docs/previews/overview.jpg) | ![Flow](docs/previews/flow.jpg) |
| Heatmap — flow tiles with pivots, zones, signals | Insights — breadth, performance map, AI briefings |
| ![Heatmap](docs/previews/heatmap.jpg) | ![Insights](docs/previews/insights.jpg) |

## API

- `GET /api/status` — full snapshot: sectors, stocks, insights, MCP, chat
- `POST /api/start|/api/stop|/api/refresh` — stream control
- `POST /api/ask` — `{question}` → grounded analyst answer with MCP lookups
- `GET /api/paper` — paper journal (equity, open, closed, daily, OB setups, veto stats)
- `POST /api/paper/config|/api/paper/reset` — risk settings, book reset

## License & contributing

Licensed under [CC BY-NC 4.0](LICENSE): credit the author, no commercial
use without permission. See [CONTRIBUTING.md](CONTRIBUTING.md) to help
(requires paper-journal evidence for strategy changes) and
[SECURITY.md](SECURITY.md) before reporting vulnerabilities.
