# NSE AI Insights Dashboard

**Live:** https://nse-sector-heatmap-dashboard.onrender.com/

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

## What is inside

- `src/nse_heatmap_dashboard/app.py` — UI/API server, NSE polling client, NSE
  MCP client (stdlib JSON-RPC), insights engine, Ask-AI endpoint
  (Groq primary → Gemini fallback)
- `src/nse_heatmap_dashboard/static/` — dashboard shell (Overview, Flow,
  Heatmap, Sectors, Insights, Anubhav floating assistant)
- NSE data is for informational/educational use (per NSE terms) — commentary
  is not investment advice.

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
