"""NSE AI Insights Dashboard — live sector heatmap + NSE MCP data + Ask AI.

Backend: stdlib-only Python. Polls NSE for sector data, enriches via the
official free NSE MCP servers, computes insight analytics, and serves an
Ask-AI endpoint grounded in live market data (Groq primary, Gemini fallback).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib import error, parse, request

try:
    from nse_heatmap_dashboard.paper import PaperEngine, STATE_PATH as PAPER_DISK_PATH
except ImportError:  # pragma: no cover - direct script execution fallback
    from paper import PaperEngine, STATE_PATH as PAPER_DISK_PATH  # type: ignore[no-redef]

APP_VERSION = "1.0.0-ai"


def _load_dotenv() -> None:
    """Local dev convenience: load .env / .env.local (never committed)."""
    try:
        mod = os.path.dirname(os.path.abspath(__file__))
        folders = [mod, os.path.dirname(mod), os.path.dirname(os.path.dirname(mod))]
        for name in (".env", ".env.local"):
            for folder in folders:
                path = os.path.join(folder, name)
                if not os.path.exists(path):
                    continue
                with open(path, "r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
    except OSError:
        pass


_load_dotenv()

# ---------------------------------------------------------------- env helpers

def _env_flag(name: str, default: bool) -> bool:
    text = os.getenv(name, "").strip().lower()
    if not text:
        return default
    return text not in {"0", "false", "no", "off"}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


# ---------------------------------------------------------------- constants

NSE_HOME = "https://www.nseindia.com"
NSE_HEATMAP_URL = f"{NSE_HOME}/market-data/live-market-indices/heatmap"
NSE_ALL_INDICES_API = f"{NSE_HOME}/api/allIndices"
NSE_STOCK_INDICES_API = f"{NSE_HOME}/api/NextApi/apiClient/marketWatchApi?functionName=getIndicesData"
NSE_QUOTE_EQUITY_API = f"{NSE_HOME}/api/quote-equity"
NSE_MARKET_STATUS_API = f"{NSE_HOME}/api/marketStatus"
NSE_HOLIDAY_API = f"{NSE_HOME}/api/holiday-master?type=trading"

# Official free NSE MCP servers (no login, no key). Our Python backend is the
# MCP client (browsers can't call them directly — NSE CORS-blocks web pages).
MCP_CM_MARKET_URL = os.getenv("NSE_MCP_CM_URL", "https://mcp.nseindia.in/cmmkt/mcp").strip()
MCP_BHAVCOPY_URL = os.getenv("NSE_MCP_BHAVCOPY_URL", "https://mcp.nseindia.in/bhavcopy/cm/mcp").strip()
MCP_ENABLED = _env_flag("NSE_MCP_ENABLED", True)
MCP_TIMEOUT = _env_float("NSE_MCP_TIMEOUT", 25)
MCP_REFRESH_SECONDS = int(os.getenv("NSE_MCP_REFRESH_SECONDS", "180") or "180")

# Ask-AI providers (both free, keys via env — same pattern as QueryMe).
CHAT_PROVIDER = (os.getenv("CHAT_PROVIDER", "auto") or "auto").lower()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3-flash-preview")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GEMINI_API_KEY = os.getenv("GOOGLE_GENERATIVE_AI_API_KEY", "").strip()

POLL_SECONDS = 1
IDLE_POLL_SECONDS = 300
SECTOR_PICK_COUNT = 2
STOCKS_PER_SECTOR = 5
MARKET_OPEN_TIME = dt.time(9, 15)
MARKET_CLOSE_TIME = dt.time(15, 31)

# Global markets via Yahoo Finance chart API (no key). Refreshed every 5 min,
# independent of NSE hours — crypto/metals trade ~24h.
GLOBAL_SYMBOLS = ["^GSPC", "^NDX", "^DJI", "^FTSE", "^N225", "^HSI",
                  "GC=F", "SI=F", "BTC-USD", "USDINR=X", "CL=F"]
GLOBAL_LABELS = {"^GSPC": "S&P 500", "^NDX": "Nasdaq 100", "^DJI": "Dow Jones",
                 "^FTSE": "FTSE 100", "^N225": "Nikkei 225", "^HSI": "Hang Seng",
                 "GC=F": "Gold · XAU", "SI=F": "Silver · XAG", "BTC-USD": "Bitcoin",
                 "USDINR=X": "USD / INR", "CL=F": "Crude Oil"}
GLOBAL_CACHE_TTL = 300

# Order-flow terminal (tredye engine). Same host locally; point at the public
# Render URL in production. Snapshot cached 60s — light enough to poll often.
FLOW_TERMINAL_URL = os.getenv("FLOW_TERMINAL_URL", "http://127.0.0.1:4600").strip().rstrip("/")
FLOW_CACHE_TTL = 60


def fetch_flow_snapshot() -> dict[str, Any]:
    """Best-effort top setups from the tredye engine. Never raises."""
    if not FLOW_TERMINAL_URL:
        return {"available": False, "top": [], "counts": {}, "at": None}
    try:
        url = FLOW_TERMINAL_URL + "/api/ob/live/snapshot?sort=MAX_GAINS"
        req = request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {"available": False, "top": [], "counts": {}, "at": None}
    try:
        stocks = payload.get("stocks") or []
        scored = [s for s in stocks if isinstance(s, dict) and isinstance(s.get("c"), (int, float))]
        scored.sort(key=lambda s: abs(s["c"]), reverse=True)
        top = []
        for s in scored[:6]:
            # tredye fields: l = last traded price, cp = day change in Rs, o = open
            top.append({"symbol": s.get("s"), "name": s.get("n"), "sector": s.get("sec"),
                        "side": s.get("g"), "percentChange": round(s.get("c"), 2),
                        "last": s.get("l"), "change": s.get("cp"),
                        "buildup": s.get("bu"),
                        "flowAgree": f"{s.get('flowAgree')}/{s.get('flowTotal')}",
                        "strength": round(s.get("strengthScore") or 0, 1),
                        "setup": round(s.get("setupScore") or 0, 1)})
        counts = ((payload.get("meta") or {}).get("counts")) or {}
        return {"available": True, "top": top,
                "counts": {"bull": counts.get("bull"), "bear": counts.get("bear"), "all": counts.get("all")},
                "at": _now_label()}
    except Exception:
        return {"available": False, "top": [], "counts": {}, "at": None}


def fetch_global_markets() -> dict[str, Any]:
    """Best-effort world-market snapshot. Never raises."""
    items: list[dict[str, Any]] = []
    for sym in GLOBAL_SYMBOLS:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{parse.quote(sym)}?interval=1d&range=5d"
            req = request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            meta = ((payload.get("chart") or {}).get("result") or [{}])[0].get("meta") or {}
            price = _to_float(meta.get("regularMarketPrice"))
            prev = _to_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
            if price is None:
                continue
            day_pct = round((price - prev) / prev * 100, 2) if prev else None
            items.append({"symbol": sym, "label": GLOBAL_LABELS.get(sym, sym),
                          "price": _round_price(price), "dayPct": day_pct,
                          "currency": meta.get("currency") or ""})
        except Exception:
            continue
    if not items:
        return {"at": None, "items": [], "error": "unreachable"}
    return {"at": _now_label(), "items": items, "error": None}

SECTOR_KEYWORDS = {
    "AUTO", "BANK", "CAPITAL GOODS", "CEMENT", "CHEMICALS",
    "COMMERCIAL & TRANSPORT SERVICES", "CONSTRUCTION", "CONSUMER DURABLES",
    "CONSUMER SERVICES", "FINANCIAL SERVICES", "FMCG", "HEALTHCARE", "HOSPITALS",
    "HOUSING FINANCE", "INSURANCE", "IT", "MEDIA", "METAL", "MIDSML IT & TELECOM",
    "MIDSMALL FINANCIAL SERVICES", "MIDSMALL HEALTHCARE", "NBFC", "OIL & GAS",
    "PHARMA", "POWER", "PRIVATE BANK", "PSU BANK", "REALTY", "REITS & REALTY",
    "RETAIL", "TELECOMMUNICATION",
}

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATIC_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

ASK_SYSTEM_PROMPT = """You are Anubhav, the AI trading assistant inside the NSE AI Insights Dashboard. Answer questions about Indian equity sectors and stocks — grounded ONLY in the live data provided below. Be sharp, specific, data-led. Never invent prices, dates, or corporate actions. If the data doesn't cover something, say so.

Rules:
- Educational market commentary only — never a buy/sell recommendation, never personal financial advice.
- Prices in INR (₹) with Indian digit grouping. Percent moves with 2 decimals.
- VERIFIED QUOTE blocks are pre-computed and exact — copy those figures verbatim into your answer. Never do your own price or percentage arithmetic.
- Refer to stocks by ticker only (e.g. M&M). Never expand a ticker into a company name from memory.
- Compact for a narrow chat box: at most ONE blank line between blocks, tight "-" bullet lists, no filler openers.
- When citing a sector, give its % move + advance/decline breadth."""


# ---------------------------------------------------------------- small utils

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def _now_ist() -> dt.datetime:
    """Naive IST wall-clock — correct on any server timezone (Render runs UTC)."""
    return dt.datetime.now(IST).replace(tzinfo=None)


def _now_label() -> str:
    return _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")


def _to_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _first_float(*values: Any) -> float | None:
    for value in values:
        result = _to_float(value)
        if result is not None:
            return result
    return None


def _clean_index_symbol(symbol: str) -> str:
    return " ".join(str(symbol or "").replace("NIFTY", "NIFTY ").split())


def _is_sector_index(item: dict[str, Any]) -> bool:
    key = str(item.get("key") or item.get("indexType") or "").upper()
    symbol = _clean_index_symbol(str(item.get("indexSymbol") or item.get("index") or "")).upper()
    if key == "SECTORAL INDICES":
        return True
    return symbol in {"NIFTY BANK", "NIFTY FIN SERVICE"}


def _sector_row(item: dict[str, Any]) -> dict[str, Any]:
    percent = _to_float(item.get("percentChange") or item.get("perChange") or item.get("pChange"))
    change = _to_float(item.get("variation") or item.get("change"))
    last = _to_float(item.get("last") or item.get("lastPrice") or item.get("ltp"))
    previous = _to_float(item.get("previousClose") or item.get("previous"))
    advances = _to_float(item.get("advances"))
    declines = _to_float(item.get("declines"))
    unchanged = _to_float(item.get("unchanged"))
    total = (advances or 0) + (declines or 0) + (unchanged or 0)
    breadth = ((advances or 0) - (declines or 0)) / total if total else None
    return {
        "symbol": _clean_index_symbol(str(item.get("indexSymbol") or item.get("index") or "-")),
        "last": last,
        "change": change,
        "percentChange": percent,
        "previousClose": previous,
        "open": _to_float(item.get("open")),
        "high": _to_float(item.get("high")),
        "low": _to_float(item.get("low")),
        "advances": int(advances or 0),
        "declines": int(declines or 0),
        "unchanged": int(unchanged or 0),
        "breadth": breadth,
    }


def _quote_price_info(quote_payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(quote_payload, dict):
        return {}
    price_info = quote_payload.get("priceInfo")
    return price_info if isinstance(price_info, dict) else {}


def _stock_row(
    item: dict[str, Any],
    sector_symbol: str,
    direction: str,
    quote_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    price_info = _quote_price_info(quote_payload)
    high_low = price_info.get("intraDayHighLow") if isinstance(price_info.get("intraDayHighLow"), dict) else {}
    symbol = str(item.get("symbol") or item.get("identifier") or "-").strip()
    return {
        "sector": sector_symbol,
        "direction": direction,
        "symbol": symbol,
        "name": item.get("meta", {}).get("companyName") if isinstance(item.get("meta"), dict) else item.get("companyName") or "",
        "open": _first_float(price_info.get("open"), item.get("open")),
        "current": _first_float(price_info.get("lastPrice"), item.get("lastPrice"), item.get("ltp"), item.get("last")),
        "change": _first_float(price_info.get("change"), item.get("change"), item.get("netChange")),
        "percentChange": _first_float(price_info.get("pChange"), item.get("pChange"), item.get("perChange"), item.get("percentChange")),
        "previousClose": _first_float(price_info.get("previousClose"), item.get("previousClose")),
        "high": _first_float(high_low.get("max"), item.get("dayHigh"), item.get("high")),
        "low": _first_float(high_low.get("min"), item.get("dayLow"), item.get("low")),
        "volume": _first_float(item.get("totalTradedVolume"), item.get("volume")),
        "lastUpdateTime": item.get("lastUpdateTime") or item.get("lastUpdate") or "",
    }


def _round_price(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def _today_key() -> str:
    return time.strftime("%Y-%m-%d")


def _date_key(value: dt.date) -> str:
    return value.isoformat()


def _parse_nse_date(value: Any) -> dt.date | None:
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%d-%b-%Y", "%d-%b-%y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _valid_date_key(value: Any) -> str | None:
    text = str(value or "").strip()
    if len(text) != 10:
        return None
    try:
        time.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None
    return text


# ---------------------------------------------------------------- NSE scrape client (sector heatmap feed)

class NSEClient:
    def __init__(self) -> None:
        self._jar = {}
        self._lock = threading.Lock()

    def fetch_all_indices(self) -> dict[str, Any]:
        return self._fetch_with_cookie_retry(NSE_ALL_INDICES_API, NSE_HEATMAP_URL)

    def fetch_sector_stocks(self, index_symbol: str) -> dict[str, Any]:
        url = f"{NSE_STOCK_INDICES_API}&index={parse.quote(index_symbol)}"
        return self._fetch_with_cookie_retry(url, NSE_HEATMAP_URL)

    def fetch_quote_equity(self, symbol: str) -> dict[str, Any]:
        url = f"{NSE_QUOTE_EQUITY_API}?symbol={parse.quote(symbol)}"
        return self._fetch_with_cookie_retry(url, NSE_HEATMAP_URL)

    def fetch_market_status(self) -> dict[str, Any]:
        return self._fetch_with_cookie_retry(NSE_MARKET_STATUS_API, NSE_HEATMAP_URL)

    def fetch_trading_holidays(self) -> dict[str, Any]:
        return self._fetch_with_cookie_retry(NSE_HOLIDAY_API, NSE_HEATMAP_URL)

    def _fetch_with_cookie_retry(self, url: str, referer: str, attempts: int = 2) -> dict[str, Any]:
        """Bounded linear retry — never recursive (unbounded mutual recursion
        here once took down every fetch with 'maximum recursion depth exceeded')."""
        last_exc: Exception | None = None
        for attempt in range(max(1, attempts)):
            self._warm_cookies(force=attempt > 0)
            try:
                return self._get_json(url, referer=referer)
            except error.HTTPError as exc:
                last_exc = exc
                if exc.code not in (401, 403):
                    raise
        assert last_exc is not None
        raise last_exc

    def _warm_cookies(self, force: bool = False, warm_url: str = NSE_HEATMAP_URL) -> None:
        with self._lock:
            if self._jar and not force:
                return
            req = request.Request(warm_url, headers=self._headers(NSE_HOME))
            try:
                with request.urlopen(req, timeout=20) as resp:
                    cookie = resp.headers.get("Set-Cookie")
                    if cookie:
                        self._jar["cookie"] = cookie.split(";")[0]
            except Exception:
                pass

    def _get_json(self, url: str, referer: str = NSE_HEATMAP_URL) -> dict[str, Any]:
        headers = self._headers(referer)
        with self._lock:
            if self._jar.get("cookie"):
                headers["Cookie"] = self._jar["cookie"]
        req = request.Request(url, headers=headers)
        with request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))

    @staticmethod
    def _headers(referer: str) -> dict[str, str]:
        return {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": referer,
        }


# ---------------------------------------------------------------- NSE MCP client (official free servers, JSON-RPC)

class NSEMCPClient:
    """Minimal Streamable-HTTP MCP client (stdlib only).

    Speaks initialize → notifications/initialized → tools/list → tools/call
    against NSE's official servers. All failures degrade to None — the
    dashboard keeps working on the scrape feed alone.
    """

    def __init__(self, servers: dict[str, str]) -> None:
        self.servers = servers
        self.sessions: dict[str, str] = {}
        self.tools_cache: dict[str, list[dict[str, Any]]] = {}
        self.tools_loaded_at = 0.0
        self.quote_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.lock = threading.RLock()
        self.last_error: str | None = None
        self.available = False

    # -- low-level transport -------------------------------------------

    def _post(self, url: str, payload: dict[str, Any], session: str | None = None) -> tuple[dict[str, Any] | None, str | None]:
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if session:
            headers["Mcp-Session-Id"] = session
        req = request.Request(url, data=data, headers=headers, method="POST")
        try:
            with request.urlopen(req, timeout=MCP_TIMEOUT) as resp:
                new_session = resp.headers.get("Mcp-Session-Id") or session
                body = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001 - MCP is best-effort enrichment
            return None, session
        if not body.strip():
            return {}, new_session
        if body.lstrip().startswith("{"):
            try:
                return json.loads(body), new_session
            except json.JSONDecodeError:
                return None, new_session
        # SSE stream: collect data: lines, use the last JSON-RPC message
        last: dict[str, Any] | None = None
        for line in body.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                try:
                    last = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
        return last, new_session

    def _ensure_session(self, name: str, url: str) -> str | None:
        with self.lock:
            if name in self.sessions:
                return self.sessions[name]
        init = {
            "jsonrpc": "2.0",
            "id": "init-1",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "nse-ai-insights", "version": APP_VERSION},
            },
        }
        result, session = self._post(url, init)
        if result is None or "result" not in result:
            with self.lock:
                self.last_error = f"{name}: initialize failed"
            return None
        # Stateless servers omit Mcp-Session-Id — "" means ready without one.
        try:
            self._post(url, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, session)
        except Exception:
            pass
        with self.lock:
            self.sessions[name] = session or ""
            return self.sessions[name]

    # -- tools ----------------------------------------------------------

    def refresh_tools(self, force: bool = False) -> dict[str, list[dict[str, Any]]]:
        with self.lock:
            if not force and self.tools_cache and time.time() - self.tools_loaded_at < 24 * 3600:
                return self.tools_cache
        out: dict[str, list[dict[str, Any]]] = {}
        for name, url in self.servers.items():
            session = self._ensure_session(name, url)
            if session is None:
                continue
            result, _ = self._post(url, {"jsonrpc": "2.0", "id": "tools-1", "method": "tools/list", "params": {}}, session)
            tools = ((result or {}).get("result") or {}).get("tools") or []
            out[name] = tools if isinstance(tools, list) else []
        with self.lock:
            if out:
                self.tools_cache = out
                self.tools_loaded_at = time.time()
                self.available = True
                self.last_error = None
        return out if out else self.tools_cache

    def find_tool(self, server: str, *keywords: str) -> dict[str, Any] | None:
        tools = self.tools_cache.get(server, [])
        # pass 1: match tool names only (descriptions contain red herrings)
        for tool in tools:
            if all(k.lower() in str(tool.get("name", "")).lower() for k in keywords):
                return tool
        # pass 2: fall back to name + description
        for tool in tools:
            hay = f"{tool.get('name', '')} {tool.get('description', '')}".lower()
            if all(k.lower() in hay for k in keywords):
                return tool
        return None

    @staticmethod
    def _symbol_param(tool: dict[str, Any]) -> str:
        schema = tool.get("inputSchema") or {}
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        for key in list(required) + list(props.keys()):
            if "symbol" in str(key).lower():
                return str(key)
        if required:
            return str(required[0])
        if props:
            return str(next(iter(props.keys())))
        return "symbol"

    def call(self, server: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        url = self.servers.get(server)
        if not url:
            return None
        session = self._ensure_session(server, url)
        if session is None:
            return None
        payload = {"jsonrpc": "2.0", "id": f"call-{int(time.time() * 1000)}", "method": "tools/call",
                   "params": {"name": tool_name, "arguments": arguments}}
        result, _ = self._post(url, payload, session)
        if not result:
            return None
        content = ((result.get("result") or {}).get("content") or [])
        texts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
        if not texts:
            return None
        try:
            parsed = json.loads(texts[0])
        except json.JSONDecodeError:
            return {"text": texts[0]}
        return parsed if isinstance(parsed, dict) else {"text": texts[0]}

    # -- convenience wrappers (cached, best-effort) ---------------------

    def quote(self, symbol: str) -> dict[str, Any] | None:
        symbol = symbol.strip().upper()
        if not symbol:
            return None
        with self.lock:
            hit = self.quote_cache.get(symbol)
            if hit and time.time() - hit[0] < 60:
                return hit[1]
        tool = self.find_tool("cm", "quote") or self.find_tool("cm", "stock")
        if not tool:
            return None
        data = self.call("cm", str(tool.get("name")), {self._symbol_param(tool): symbol})
        if isinstance(data, dict) and not data.get("error"):
            with self.lock:
                self.quote_cache[symbol] = (time.time(), data)
            return data
        return None

    def gainers_losers(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        gain_tool = self.find_tool("cm", "gain")
        loss_tool = self.find_tool("cm", "los")
        if gain_tool:
            try:
                out["gainers"] = self.call("cm", str(gain_tool.get("name")), {})
            except Exception:
                pass
        if loss_tool and (not gain_tool or loss_tool.get("name") != gain_tool.get("name")):
            try:
                out["losers"] = self.call("cm", str(loss_tool.get("name")), {})
            except Exception:
                pass
        return out

    def breadth(self) -> dict[str, Any] | None:
        tool = self.find_tool("bhavcopy", "breadth") or self.find_tool("cm", "breadth")
        if not tool:
            return None
        server = "bhavcopy" if self.find_tool("bhavcopy", "breadth") else "cm"
        try:
            return self.call(server, str(tool.get("name")), {})
        except Exception:
            return None

    def history(self, symbol: str) -> dict[str, Any] | None:
        tool = (self.find_tool("bhavcopy", "stock_history") or self.find_tool("bhavcopy", "price_history")
                or self.find_tool("bhavcopy", "histor"))
        if not tool:
            return None
        args: dict[str, Any] = {self._symbol_param(tool): symbol.strip().upper()}
        props = ((tool.get("inputSchema") or {}).get("properties") or {})
        for pname, pspec in props.items():
            if pname in args or not isinstance(pspec, dict):
                continue
            blob = f"{pname} {pspec.get('description', '')}".lower()
            if "month" in blob:
                args[pname] = 3
            elif "date" in blob:
                args[pname] = "today"
        try:
            data = self.call("bhavcopy", str(tool.get("name")), args)
        except Exception:
            return None
        return data if isinstance(data, dict) and not data.get("error") else None

    def status(self) -> dict[str, Any]:
        with self.lock:
            counts = {name: len(tools) for name, tools in self.tools_cache.items()}
            return {
                "enabled": MCP_ENABLED,
                "available": self.available,
                "servers": list(self.servers.keys()),
                "toolCounts": counts,
                "totalTools": sum(counts.values()),
                "lastError": self.last_error,
            }


# ---------------------------------------------------------------- insights engine (pure analytics, no trading)

def _verdict(signal: int) -> tuple[str, str]:
    if signal >= 75:
        return ("STRONG MOMENTUM", "bull")
    if signal >= 55:
        return ("BUILDING", "bull")
    if signal >= 40:
        return ("NEUTRAL", "neutral")
    if signal >= 25:
        return ("WEAKENING", "bear")
    return ("UNDER PRESSURE", "bear")


def _signal_score(pct: float | None, breadth: float | None, max_abs: float) -> int:
    if pct is None:
        return 0
    move = min(abs(pct) / max_abs, 1.0) if max_abs > 0 else 0.0
    align = 1.0
    if breadth is not None:
        align = 0.6 + 0.4 * min(abs(breadth) * 2, 1.0)
        if (pct > 0) != (breadth > 0):
            align *= 0.5
    return max(1, min(100, int(round((35 + 65 * move) * align))))


def build_insights(sector_rows: list[dict[str, Any]]) -> dict[str, Any]:
    scored = [r for r in sector_rows if isinstance(r.get("percentChange"), (int, float))]
    if not scored:
        return {"regime": "UNKNOWN", "regimeConfidence": 0, "leaders": [], "laggards": [],
                "breadthPct": 0.0, "greenCount": 0, "redCount": 0, "feed": [], "sectors": []}
    max_abs = max(abs(r["percentChange"]) for r in scored) or 1.0
    up = [r for r in scored if r["percentChange"] > 0]
    down = [r for r in scored if r["percentChange"] < 0]
    adv = sum(r.get("advances", 0) for r in scored)
    dec = sum(r.get("declines", 0) for r in scored)
    breadth_pct = (adv - dec) / (adv + dec) if (adv + dec) else 0.0
    avg_move = sum(r["percentChange"] for r in scored) / len(scored)
    if avg_move > 0.25 and breadth_pct > 0.15:
        regime, conf = "RISK-ON", min(95, int(60 + avg_move * 40 + breadth_pct * 30))
    elif avg_move < -0.25 and breadth_pct < -0.15:
        regime, conf = "RISK-OFF", min(95, int(60 + abs(avg_move) * 40 + abs(breadth_pct) * 30))
    else:
        regime, conf = "MIXED", 55

    def slim(r: dict[str, Any]) -> dict[str, Any]:
        sig = _signal_score(r["percentChange"], r.get("breadth"), max_abs)
        verdict, tone = _verdict(sig)
        hi, lo, last = r.get("high"), r.get("low"), r.get("last")
        rng_pos = None
        if isinstance(hi, (int, float)) and isinstance(lo, (int, float)) and isinstance(last, (int, float)) and hi > lo:
            rng_pos = round((last - lo) / (hi - lo), 3)
        return {"symbol": r["symbol"], "percentChange": round(r["percentChange"], 2),
                "last": last, "open": r.get("open"), "high": hi, "low": lo,
                "rangePos": rng_pos,
                "advances": r.get("advances", 0), "declines": r.get("declines", 0),
                "signal": sig, "verdict": verdict, "tone": tone}

    leaders = [slim(r) for r in sorted(scored, key=lambda r: r["percentChange"], reverse=True)[:3]]
    laggards = [slim(r) for r in sorted(scored, key=lambda r: r["percentChange"])[:3]]
    sectors = [slim(r) for r in sorted(scored, key=lambda r: r["percentChange"], reverse=True)]

    feed: list[dict[str, str]] = []
    ts = _now_ist().strftime("%H:%M:%S")
    if leaders:
        l = leaders[0]
        feed.append({"time": ts, "tone": "bull",
                     "text": f"Momentum leader: {l['symbol']} {l['percentChange']:+.2f}% — {l['advances']} advances vs {l['declines']} declines."})
    if laggards:
        l = laggards[0]
        feed.append({"time": ts, "tone": "bear",
                     "text": f"Weakest pocket: {l['symbol']} {l['percentChange']:+.2f}% — {l['declines']} declines vs {l['advances']} advances."})
    feed.append({"time": ts, "tone": "bull" if breadth_pct > 0.1 else "bear" if breadth_pct < -0.1 else "neutral",
                 "text": f"Market breadth {breadth_pct:+.1%}: {len(up)} sectors advancing, {len(down)} declining."})
    feed.append({"time": ts, "tone": "bull" if regime == "RISK-ON" else "bear" if regime == "RISK-OFF" else "neutral",
                 "text": f"Regime reads {regime} (avg sector move {avg_move:+.2f}%)."})
    return {"regime": regime, "regimeConfidence": conf, "leaders": leaders, "laggards": laggards,
            "breadthPct": round(breadth_pct, 4), "greenCount": len(up), "redCount": len(down),
            "feed": feed, "sectors": sectors}


# ---------------------------------------------------------------- Ask-AI (Groq primary, Gemini fallback, REST only)

# Words that look like tickers but are ordinary English — never MCP-lookup these.
# (They once leaked into answers as "Based on live data for BUY, SELL".)
SYMBOL_STOPWORDS = {
    "BUY", "SELL", "HOLD", "THE", "AND", "FOR", "WHAT", "WHICH", "WITH", "FROM",
    "ABOUT", "SECTOR", "SECTORS", "MARKET", "MARKETS", "TODAY", "STRONG", "WEAK",
    "WEAKEST", "TOP", "BEST", "WORST", "MOMENTUM", "BREADTH", "REGIME", "MIXED",
    "STOCK", "STOCKS", "PRICE", "PRICES", "SHARE", "NEWS", "WHY", "HOW", "TELL",
    "SHOW", "GIVE", "ANY", "ARE", "HAS", "HAVE", "THIS", "THAT", "INTO", "OVER",
    "UNDER", "HIGH", "HIGHER", "LOW", "LOWER", "GAIN", "GAINERS", "LOSER",
    "LOSERS", "RISE", "FALL", "FALLING", "GOING", "OUTLOOK", "WEEK", "MONTH",
    "STRONGEST", "DAY", "LIVE", "LATEST", "GOOD", "PLEASE", "SHOULD",
}
# Hand-verified ticker → display name. Never let the model expand these itself.
KNOWN_NAMES = {"M&M": "Mahindra & Mahindra"}


def _extract_symbols(question: str) -> list[str]:
    found: list[str] = []
    upper = question.upper()
    if "M&M" in upper or "M AND M" in upper:
        found.append("M&M")
    for tok in __import__("re").findall(r"[A-Z]{3,12}", upper):
        if tok not in SYMBOL_STOPWORDS and tok not in found:
            found.append(tok)
    return found[:4]


def _verified_quote_block(symbol: str, quote: dict[str, Any]) -> str | None:
    st = quote.get("stock") if isinstance(quote, dict) else None
    if not isinstance(st, dict):
        return None
    ltp = _to_float(st.get("lastTradedPrice"))
    prev = _to_float(st.get("preClosePrice"))
    chg = _to_float(st.get("change"))
    pct = _to_float(st.get("perChange"))
    if ltp is None or prev is None:
        return None
    name = KNOWN_NAMES.get(symbol, symbol)
    if chg is None:
        chg = ltp - prev
    if pct is None and prev:
        pct = chg / prev * 100
    rng = ""
    hi, lo = _to_float(st.get("highPrice")), _to_float(st.get("lowPrice"))
    if hi is not None and lo is not None:
        rng = f" | day range \u20b9{lo:,.2f}-\u20b9{hi:,.2f}"
    vol = _to_float(st.get("volume"))
    vol_txt = f" | volume {vol:,.0f} shares" if vol else ""
    return (
        f"VERIFIED QUOTE - {name} ({symbol}): LTP \u20b9{ltp:,.2f} | prev close \u20b9{prev:,.2f} | "
        f"day change {'+' if chg >= 0 else ''}\u20b9{chg:,.2f} ({'+' if (pct or 0) >= 0 else ''}{pct:.2f}%){rng}{vol_txt}. "
        f"COPY THESE EXACTLY - never recompute, never rename the company."
    )

_BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"}


def _groq_chat(system: str, user: str, max_tokens: int = 700) -> str | None:
    if not GROQ_API_KEY:
        return None
    body = json.dumps({"model": GROQ_MODEL,
                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                       "temperature": 0.3, "max_tokens": max_tokens}).encode("utf-8")
    req = request.Request("https://api.groq.com/openai/v1/chat/completions", data=body,
                          headers={"Content-Type": "application/json", "Authorization": f"Bearer {GROQ_API_KEY}",
                                   **_BROWSER_UA},
                          method="POST")
    try:
        with request.urlopen(req, timeout=45) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return str(payload["choices"][0]["message"]["content"]).strip()
    except error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            detail = ""
        print(f"[ask-ai] Groq HTTP {exc.code}: {detail}", flush=True)
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"[ask-ai] Groq error: {type(exc).__name__}", flush=True)
        return None


def _gemini_chat(system: str, user: str, max_tokens: int = 700) -> str | None:
    if not GEMINI_API_KEY:
        return None
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    body = json.dumps({"system_instruction": {"parts": [{"text": system}]},
                       "contents": [{"role": "user", "parts": [{"text": user}]}],
                       "generationConfig": {"temperature": 0.3, "maxOutputTokens": max_tokens}}).encode("utf-8")
    req = request.Request(url, data=body, headers={"Content-Type": "application/json", **_BROWSER_UA}, method="POST")
    try:
        with request.urlopen(req, timeout=45) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        parts = payload["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    except error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            detail = ""
        print(f"[ask-ai] Gemini HTTP {exc.code}: {detail}", flush=True)
        return None
    except Exception as exc:  # noqa: BLE001
        print(f"[ask-ai] Gemini error: {type(exc).__name__}", flush=True)
        return None


def _llm(system: str, user: str, max_tokens: int = 700) -> tuple[str | None, str | None]:
    """Groq primary, Gemini fallback. Returns (answer, provider)."""
    groq_first = CHAT_PROVIDER != "gemini"
    if groq_first and GROQ_API_KEY:
        answer = _groq_chat(system, user, max_tokens)
        if answer:
            return answer, f"Groq/{GROQ_MODEL}"
        print(f"[ask-ai] Groq call failed (model={GROQ_MODEL})", flush=True)
    if (not groq_first or CHAT_PROVIDER == "auto") and GEMINI_API_KEY:
        answer = _gemini_chat(system, user, max_tokens)
        if answer:
            return answer, f"Gemini/{GEMINI_MODEL}"
        print(f"[ask-ai] Gemini call failed (model={GEMINI_MODEL})", flush=True)
    if CHAT_PROVIDER == "auto" and not groq_first and GROQ_API_KEY:
        answer = _groq_chat(system, user, max_tokens)
        if answer:
            return answer, f"Groq/{GROQ_MODEL}"
        print(f"[ask-ai] Groq fallback call failed (model={GROQ_MODEL})", flush=True)
    if not GROQ_API_KEY and not GEMINI_API_KEY:
        print("[ask-ai] no provider keys configured", flush=True)
    return None, None


def ask_ai(question: str, context: str) -> dict[str, Any]:
    question = (question or "").strip()[:1000]
    if not question:
        return {"ok": False, "error": "Empty question."}
    answer, provider = _llm(ASK_SYSTEM_PROMPT, f"{context}\n\nQuestion: {question}")
    if not answer:
        if not GROQ_API_KEY and not GEMINI_API_KEY:
            return {"ok": False, "error": "The AI analyst is taking a short break. Please try again in a bit."}
        return {"ok": False, "error": "The AI analyst is taking a short break. Please try again in a bit."}
    return {"ok": True, "answer": answer, "provider": provider}


BRIEF_SYSTEM = """You write the hourly market briefing for the NSE AI Insights Dashboard. Educational commentary only — never a buy/sell call, never personal advice. INR (₹) with Indian digit grouping, % moves to 2 decimals. Output EXACTLY this shape, compact, no blank lines between blocks:
HEADLINE: <one sharp line on the market right now>
- <bullet 1: strongest theme with a number>
- <bullet 2: weakest pocket with a number>
- <bullet 3: breadth/regime read with numbers>
Outlook: <one line on what to watch into the next hour>"""

BRIEF_HOURS = {10, 11, 12, 13, 14, 15}
BRIEF_FILE = os.path.join(ROOT, "data", "ai_briefings.json")
BRIEF_MAX = 20

# Visits counter (Upstash Redis REST, survives restarts/redeploys — same as portfolio).
VISITS_KEY = os.getenv("VISITS_KEY", "nse-insights:visits")
UPSTASH_URL = os.getenv("UPSTASH_REDIS_REST_URL", "").strip().rstrip("/")
UPSTASH_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN", "").strip()
_visits_lock = threading.Lock()


def _upstash(cmd: str) -> Any | None:
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return None
    try:
        req = request.Request(UPSTASH_URL + cmd,
                              headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"})
        with request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8")).get("result")
    except Exception:
        return None


def visits_read() -> int | None:
    with _visits_lock:
        v = _upstash(f"/get/{VISITS_KEY}")
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def visits_incr() -> int | None:
    with _visits_lock:
        v = _upstash(f"/incr/{VISITS_KEY}")
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


# Paper journal Redis mirror (survives Render redeploys; disk stays the fallback).
# Gated behind PAPER_REDIS_SYNC=1 so local dev (disk is durable there) never
# fights the deployed book for last-write-wins on the same key.
PAPER_STATE_KEY = os.getenv("PAPER_STATE_KEY", "nse-insights:paper")
PAPER_REDIS_SYNC = _env_flag("PAPER_REDIS_SYNC", False)


def _upstash_set(key: str, obj: Any) -> bool:
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return False
    try:
        data = json.dumps(obj).encode("utf-8")
        req = request.Request(UPSTASH_URL + f"/set/{key}", data=data,
                              headers={"Authorization": f"Bearer {UPSTASH_TOKEN}",
                                       "Content-Type": "application/json"})
        with request.urlopen(req, timeout=10) as resp:
            return bool(json.loads(resp.read().decode("utf-8")).get("result"))
    except Exception:
        return False


def _paper_redis_pull() -> bool:
    """Boot: adopt the Redis book if it is newer than the disk file."""
    try:
        raw = _upstash(f"/get/{PAPER_STATE_KEY}")
        payload = json.loads(raw) if isinstance(raw, str) else None
        st = (payload or {}).get("state")
        if not isinstance(st, dict) or not isinstance(st.get("config"), dict):
            return False
        remote_ts = float(payload.get("updated_at") or 0)
        local_ts = 0.0
        try:
            if os.path.exists(PAPER_DISK_PATH):
                with open(PAPER_DISK_PATH, "r", encoding="utf-8") as fh:
                    local_ts = float((json.load(fh) or {}).get("updated_at") or 0)
        except Exception:
            local_ts = 0.0
        if remote_ts <= local_ts:
            return False
        os.makedirs(os.path.dirname(PAPER_DISK_PATH), exist_ok=True)
        tmp = PAPER_DISK_PATH + ".tmp"
        stamped = dict(st)
        stamped["updated_at"] = remote_ts
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(stamped, fh)
        os.replace(tmp, PAPER_DISK_PATH)
        return True
    except Exception:
        return False


SNAPSHOT_KEY = os.getenv("SNAPSHOT_KEY", "nse-insights:last-snapshot")
SNAPSHOT_TTL = 7 * 24 * 3600
_snap_lock = threading.Lock()


def save_snapshot(payload: dict[str, Any]) -> None:
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return
    try:
        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            UPSTASH_URL + f"/set/{SNAPSHOT_KEY}",
            data=body,
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            method="POST",
        )
        with request.urlopen(req, timeout=15) as resp:
            resp.read()
        try:
            expire_req = request.Request(
                UPSTASH_URL + f"/expire/{SNAPSHOT_KEY}/{SNAPSHOT_TTL}",
                headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            )
            with request.urlopen(expire_req, timeout=10) as resp:
                resp.read()
        except Exception:
            pass
    except Exception:
        pass


def load_snapshot() -> dict[str, Any] | None:
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return None
    try:
        req = request.Request(
            UPSTASH_URL + f"/get/{SNAPSHOT_KEY}",
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
        )
        with request.urlopen(req, timeout=15) as resp:
            raw = json.loads(resp.read().decode("utf-8")).get("result")
        if not raw:
            return None
        data = json.loads(raw) if isinstance(raw, str) else raw
        return data if isinstance(data, dict) else None
    except Exception:
        return None
    if not UPSTASH_URL or not UPSTASH_TOKEN:
        return
    try:
        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            UPSTASH_URL + f"/set/{SNAPSHOT_KEY}",
            data=body,
            headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            method="POST",
        )
        with request.urlopen(req, timeout=15) as resp:
            resp.read()
        try:
            expire_req = request.Request(
                UPSTASH_URL + f"/expire/{SNAPSHOT_KEY}/{SNAPSHOT_TTL}",
                headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
            )
            with request.urlopen(expire_req, timeout=10) as resp:
                resp.read()
        except Exception:
            pass
    except Exception:
        pass


def _load_briefings() -> list[dict[str, Any]]:
    try:
        with open(BRIEF_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def _save_briefings(items: list[dict[str, Any]]) -> None:
    try:
        os.makedirs(os.path.dirname(BRIEF_FILE), exist_ok=True)
        with open(BRIEF_FILE, "w", encoding="utf-8") as fh:
            json.dump(items[-BRIEF_MAX:], fh)
    except OSError:
        pass


def build_briefing(question_context: str) -> dict[str, Any] | None:
    """One LLM call → one hourly briefing dict. ~6/day, far under free quotas."""
    if not (GROQ_API_KEY or GEMINI_API_KEY):
        return None
    answer, provider = _llm(BRIEF_SYSTEM, question_context, max_tokens=900)
    if not answer:
        return None
    return {"at": _now_label(), "provider": provider, "text": answer}


# ---------------------------------------------------------------- streamer (poll + insights + MCP enrichment)

class FeedState:
    def __init__(self) -> None:
        self.running = False
        self.started_at: str | None = None
        self.last_fetch_started_at: str | None = None
        self.last_success_at: str | None = None
        self.last_error: str | None = None
        self.source_url = NSE_HEATMAP_URL
        self.api_url = NSE_ALL_INDICES_API
        self.poll_seconds = POLL_SECONDS
        self.fetch_count = 0
        self.sector_rows: list[dict[str, Any]] = []
        self.sector_stock_groups: list[dict[str, Any]] = []
        self.insights: dict[str, Any] = {}
        self.vix: dict[str, Any] | None = None
        self.mcp_snapshot: dict[str, Any] = {}
        self.max_gainer: dict[str, Any] | None = None
        self.max_loser: dict[str, Any] | None = None
        self.market_status: dict[str, Any] = {}
        self.market_clock: dict[str, Any] = {}
        self.snapshot_time: str | None = None
        self.raw_count = 0
        self.series: dict[str, list[list[Any]]] = {}
        self.briefings: list[dict[str, Any]] = []
        self.last_briefing_key: str | None = None
        self.global_markets: dict[str, Any] = {"at": None, "items": [], "error": None}


class NSEStreamer:
    def __init__(self) -> None:
        self.client = NSEClient()
        self.mcp = NSEMCPClient({"cm": MCP_CM_MARKET_URL, "bhavcopy": MCP_BHAVCOPY_URL}) if MCP_ENABLED else None
        self.state = FeedState()
        self.lock = threading.RLock()
        self.holiday_cache: dict[int, dict[str, str]] = {}
        self.holiday_loaded_at = 0.0
        self.holiday_error: str | None = None
        self.market_status_cache: dict[str, Any] = {}
        self.market_status_loaded_at = 0.0
        self.market_status_error: str | None = None
        self.mcp_loaded_at = 0.0
        self.global_loaded_at = 0.0
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.last_series_at = 0.0
        self.state.briefings = _load_briefings()
        if self.state.briefings:
            self.state.last_briefing_key = self.state.briefings[-1].get("hour_key")
        self.state.flow: dict[str, Any] = {"available": False, "top": [], "counts": {}, "at": None}
        self.state.stale = False
        try:
            self.paper = None
            if PAPER_REDIS_SYNC:
                # Adopt the surviving Redis book before the engine loads disk.
                try:
                    _paper_redis_pull()
                except Exception:
                    pass
            self.paper = PaperEngine()
        except Exception:
            self.paper = None
        try:
            cached = load_snapshot()
        except Exception:
            cached = None
        if isinstance(cached, dict) and cached.get("sector_rows"):
            self.state.sector_rows = cached.get("sector_rows") or []
            self.state.sector_stock_groups = cached.get("sector_stock_groups") or []
            self.state.insights = cached.get("insights") or {}
            self.state.max_gainer = cached.get("max_gainer")
            self.state.max_loser = cached.get("max_loser")
            self.state.snapshot_time = cached.get("snapshot_time")
            self.state.raw_count = cached.get("raw_count") or 0
            self.state.market_status = cached.get("market_status") or {}
            self.state.stale = True
        self.flow_loaded_at = 0.0
        self.flow_failed_at = 0.0

    def start(self) -> bool:
        with self.lock:
            if self.thread and self.thread.is_alive():
                self.state.running = True
                return False
            self.stop_event.clear()
            self.state.running = True
            self.state.started_at = _now_label()
            self.thread = threading.Thread(target=self._run, name="nse-streamer", daemon=True)
            self.thread.start()
            return True

    def stop(self) -> bool:
        with self.lock:
            was_running = self.state.running
            self.state.running = False
            self.stop_event.set()
        return was_running

    def refresh_once(self) -> dict[str, Any]:
        self._fetch_and_store(force=True)
        return self.status()

    def _paper_summary(self) -> dict[str, Any]:
        try:
            if self.paper is not None:
                return self.paper.summary()
        except Exception:
            pass
        return {"equity": 0.0, "total_pnl": 0.0, "day_pnl": 0.0,
                "max_dd_pct": 0.0, "open_count": 0, "note": "paper engine offline"}

    def status(self) -> dict[str, Any]:
        with self.lock:
            clock = self.state.market_clock or {}
            streaming = "On" if self.state.running and clock.get("shouldStream", True) else "Scheduled" if self.state.running else "Off"
            return {
                "running": self.state.running,
                "streaming_label": streaming,
                "started_at": self.state.started_at,
                "last_fetch_started_at": self.state.last_fetch_started_at,
                "last_success_at": self.state.last_success_at,
                "last_error": self.state.last_error,
                "source_url": self.state.source_url,
                "api_url": self.state.api_url,
                "poll_seconds": self.state.poll_seconds,
                "fetch_count": self.state.fetch_count,
                "sector_rows": self.state.sector_rows,
                "sector_stock_groups": self.state.sector_stock_groups,
                "insights": self.state.insights,
                "vix": self.state.vix,
                "mcp_snapshot": self.state.mcp_snapshot,
                "mcp": self.mcp.status() if self.mcp else {"enabled": False},
                "max_gainer": self.state.max_gainer,
                "max_loser": self.state.max_loser,
                "market_status": self.state.market_status,
                "market_clock": self.state.market_clock,
                "snapshot_time": self.state.snapshot_time,
                "raw_count": self.state.raw_count,
                "series": self.state.series,
                "briefings": self.state.briefings,
                "flow": self.state.flow,
                "stale": bool(self.state.stale),
                "paper": self._paper_summary(),
                "global": self.state.global_markets,
                "chat": {"online": bool(GROQ_API_KEY or GEMINI_API_KEY),
                         "provider": ("Groq" if GROQ_API_KEY else "Gemini") if (GROQ_API_KEY or GEMINI_API_KEY) else None},
            }

    def ask(self, question: str) -> dict[str, Any]:
        with self.lock:
            insights = dict(self.state.insights or {})
            sectors = list(self.state.sector_rows or [])
            mcp_snapshot = dict(self.state.mcp_snapshot or {})
            clock = dict(self.state.market_clock or {})
        lines = [f"Market clock: {clock.get('reason', '?')} (checked {clock.get('checkedAt', '?')})."]
        ins = insights
        if ins:
            lines.append(f"Regime: {ins.get('regime')} (confidence {ins.get('regimeConfidence')}%). "
                         f"Breadth {float(ins.get('breadthPct', 0)):+.1%}, "
                         f"{ins.get('greenCount', 0)} green / {ins.get('redCount', 0)} red sectors.")
            for lead in (ins.get("leaders") or [])[:5]:
                lines.append(f"Sector {lead['symbol']}: {lead['percentChange']:+.2f}% (adv {lead['advances']}/dec {lead['declines']}, signal {lead['signal']}/100).")
        if mcp_snapshot.get("breadth"):
            lines.append(f"NSE MCP breadth feed: {json.dumps(mcp_snapshot['breadth'])[:600]}")
        if mcp_snapshot.get("gainers_losers"):
            lines.append(f"NSE MCP movers feed: {json.dumps(mcp_snapshot['gainers_losers'])[:600]}")
        # paper-trading journal: Anubhav answers from live paper state too
        try:
            pb = self.paper.digest_for_ai() if self.paper is not None else None
        except Exception:
            pb = None
        if pb:
            lines.append(
                f"Paper book (virtual Rs {pb['equity']:,.0f}; total {pb['total_pnl']:+,.0f}, "
                f"today {pb['day_pnl']:+,.0f}, maxDD {pb['max_dd_pct']:.1f}%, "
                f"win {pb['win_rate_pct']:.0f}% over {pb['closed_count']} closed). {pb['note']}")
            for o in (pb.get("open") or [])[:5]:
                lines.append(
                    f"Paper open: {o['dir']} {o['qty']} {o['sym']} @ {o['entry']:.2f} "
                    f"(last {o['last'] if o['last'] is not None else '—'}, unreal {o['pnl']:+,.0f}, flow {o['agree']}).")
            for t in (pb.get("recent_closed") or [])[-5:]:
                lines.append(f"Paper closed: {t['dir']} {t['sym']} via {t['exit']}, {t['pnl']:+,.0f}.")
        # symbol-aware enrichment: detect likely tickers, pull live MCP quotes
        symbols = _extract_symbols(question)
        mcp_notes: list[str] = []
        if self.mcp and symbols:
            self.mcp.refresh_tools()
            for sym in symbols:
                block = None
                try:
                    q = self.mcp.quote(sym)
                    if q:
                        block = _verified_quote_block(sym, q)
                except Exception:
                    q = None
                if block:
                    mcp_notes.append(block)
                else:
                    continue
                try:
                    h = self.mcp.history(sym)
                except Exception:
                    h = None
                if h:
                    mcp_notes.append(f"MCP 3-month history for {sym}: {json.dumps(h)[:500]}")
        if mcp_notes:
            lines.append("Live NSE MCP lookups:\n" + "\n".join(mcp_notes))
        context = "Live dashboard snapshot (NSE scrape + NSE MCP + analytics):\n" + "\n".join(lines)
        result = ask_ai(question, context)
        result["mcp_symbols"] = symbols[:4]
        result["mcp_available"] = bool(self.mcp and self.mcp.available)
        return result

    def _briefing_context(self) -> str:
        with self.lock:
            insights = dict(self.state.insights or {})
            mcp = dict(self.state.mcp_snapshot or {})
        lines = ["Hourly briefing context (live NSE scrape + analytics):"]
        if insights:
            lines.append(f"Regime: {insights.get('regime')} (confidence {insights.get('regimeConfidence')}%). "
                         f"Breadth {float(insights.get('breadthPct', 0)):+.1%}, "
                         f"{insights.get('greenCount', 0)} green / {insights.get('redCount', 0)} red sectors.")
            for lead in (insights.get("leaders") or [])[:4]:
                lines.append(f"Sector {lead['symbol']}: {lead['percentChange']:+.2f}% (adv {lead['advances']}/dec {lead['declines']}, signal {lead['signal']}/100).")
            for lag in (insights.get("laggards") or [])[:2]:
                lines.append(f"Weak: {lag['symbol']}: {lag['percentChange']:+.2f}% (adv {lag['advances']}/dec {lag['declines']}).")
        if mcp.get("breadth"):
            lines.append(f"NSE MCP breadth: {json.dumps(mcp['breadth'])[:400]}")
        with self.lock:
            flow = dict(self.state.flow or {})
        if flow.get("top"):
            lines.append("Live order-flow setups (tredye engine, 218 F&O stocks):")
            for s in flow["top"][:6]:
                chg = s.get("change")
                chg_txt = f" ({'+' if (chg or 0) >= 0 else ''}\u20b9{chg:,.2f})" if isinstance(chg, (int, float)) else ""
                lines.append(f"- {s['symbol']} {s['side']} {s['percentChange']:+.2f}% @ \u20b9{s['last']}{chg_txt} [{s['buildup']}, flow {s['flowAgree']}, setup {s['setup']}/100]")
        return "\n".join(lines)

    def _maybe_briefing(self) -> None:
        if not (GROQ_API_KEY or GEMINI_API_KEY):
            return
        now = _now_ist()
        if now.hour not in BRIEF_HOURS:
            return
        key = f"{now.date().isoformat()} {now.hour:02d}"
        with self.lock:
            if self.state.last_briefing_key == key:
                return
            self.state.last_briefing_key = key
        ctx = self._briefing_context()
        threading.Thread(target=self._generate_briefing, args=(ctx, key), daemon=True).start()

    def _generate_briefing(self, ctx: str, key: str) -> None:
        try:
            b = build_briefing(ctx)
        except Exception:
            return
        if not b:
            return
        b["hour_key"] = key
        with self.lock:
            self.state.briefings.append(b)
            self.state.briefings = self.state.briefings[-BRIEF_MAX:]
            briefings = list(self.state.briefings)
        _save_briefings(briefings)

    def brief_now(self) -> dict[str, Any]:
        if not (GROQ_API_KEY or GEMINI_API_KEY):
            return {"ok": False, "error": "Briefings are taking a short break. Please try again in a bit."}
        ctx = self._briefing_context()
        try:
            b = build_briefing(ctx)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"Briefing failed: {exc}"}
        if not b:
            return {"ok": False, "error": "Couldn't generate that briefing. Please try again."}
        now = _now_ist()
        b["hour_key"] = f"{now.date().isoformat()} {now.hour:02d} manual"
        with self.lock:
            self.state.briefings.append(b)
            self.state.briefings = self.state.briefings[-BRIEF_MAX:]
            self.state.last_briefing_key = b["hour_key"]
            briefings = list(self.state.briefings)
        _save_briefings(briefings)
        return {"ok": True, "briefing": b, "briefings": briefings}

    # -- poll loop ------------------------------------------------------

    def _run(self) -> None:
        while not self.stop_event.is_set():
            self._refresh_globals()
            clock = self._market_clock()
            self._set_market_clock(clock)
            if clock["shouldStream"]:
                self._fetch_and_store(market_clock=clock)
                wait_seconds = POLL_SECONDS
            else:
                wait_seconds = max(POLL_SECONDS, min(IDLE_POLL_SECONDS, int(clock.get("secondsToNextOpen") or IDLE_POLL_SECONDS)))
            self.stop_event.wait(wait_seconds)

    def _fetch_and_store(self, market_clock: dict[str, Any] | None = None, force: bool = False) -> None:
        market_clock = market_clock or self._market_clock(force=force)
        if not force and not market_clock.get("shouldStream", False):
            self._set_market_clock(market_clock)
            return
        with self.lock:
            self.state.last_fetch_started_at = _now_label()
            self.state.market_clock = market_clock
        try:
            payload = self.client.fetch_all_indices()
            parsed = self._parse_payload(payload)
            stock_groups = self._fetch_sector_stock_groups(parsed["sector_rows"])
            insights = build_insights(parsed["sector_rows"])
            with self.lock:
                self.state.last_error = None
                self.state.last_success_at = _now_label()
                self.state.fetch_count += 1
                self.state.sector_rows = parsed["sector_rows"]
                self.state.sector_stock_groups = stock_groups
                self.state.insights = insights
                self.state.vix = parsed.get("vix")
                self.state.max_gainer = parsed["max_gainer"]
                self.state.max_loser = parsed["max_loser"]
                self.state.market_status = self.market_status_cache or parsed["market_status"]
                self.state.market_clock = market_clock
                self.state.snapshot_time = parsed["snapshot_time"]
                self.state.raw_count = parsed["raw_count"]
                self.state.stale = False
                if time.time() - self.last_series_at >= 60:
                    self.last_series_at = time.time()
                    for r in parsed["sector_rows"]:
                        pct = r.get("percentChange")
                        if not isinstance(pct, (int, float)):
                            continue
                        pts = self.state.series.setdefault(r["symbol"], [])
                        pts.append([int(self.last_series_at), round(pct, 3)])
                        if len(pts) > 200:
                            del pts[:-200]
            try:
                save_snapshot({
                    "sector_rows": parsed["sector_rows"],
                    "sector_stock_groups": stock_groups,
                    "insights": insights,
                    "max_gainer": parsed["max_gainer"],
                    "max_loser": parsed["max_loser"],
                    "snapshot_time": parsed["snapshot_time"],
                    "raw_count": parsed["raw_count"],
                    "market_status": self.market_status_cache or parsed["market_status"],
                })
            except Exception:
                pass
            self._maybe_briefing()
        except error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", "replace")[:150] if hasattr(exc, "read") else ""
            except Exception:
                detail = ""
            reason = getattr(exc, "reason", "") or ""
            with self.lock:
                self.state.last_error = f"HTTP {getattr(exc, 'code', '?')}: {detail or reason}"
                self.state.market_clock = market_clock
        except Exception as exc:  # noqa: BLE001 - surface the feed problem to the UI
            with self.lock:
                self.state.last_error = str(exc)
                self.state.market_clock = market_clock
        try:
            self._refresh_mcp_snapshot(force=force)
        except Exception:
            pass

    def _refresh_globals(self) -> None:
        now = time.time()
        with self.lock:
            if now - self.global_loaded_at < GLOBAL_CACHE_TTL and self.state.global_markets.get("items"):
                pass
            else:
                data = fetch_global_markets()
                if data.get("items"):
                    self.state.global_markets = data
                    self.global_loaded_at = now
                elif not self.state.global_markets.get("items"):
                    self.state.global_markets = data
            stale_flow = now - self.flow_loaded_at >= FLOW_CACHE_TTL
            cool_fail = now - self.flow_failed_at >= 30 if hasattr(self, "flow_failed_at") else True
            if (stale_flow or not self.state.flow.get("top")) and cool_fail:
                fetch_it = True
            else:
                fetch_it = False
        if fetch_it:
            flow = fetch_flow_snapshot()
            with self.lock:
                if flow.get("available"):
                    self.state.flow = flow
                    self.flow_loaded_at = now
                else:
                    self.flow_failed_at = now
                    if not self.state.flow.get("top"):
                        self.state.flow = flow
        # Paper engine steps on its own ~45s throttle (own snapshot fetch, tiny).
        # Never raises into the poll loop.
        try:
            if self.paper is not None:
                self.paper.maybe_step()
                if PAPER_REDIS_SYNC and self.paper.consume_redis_dirty():
                    try:
                        _upstash_set(PAPER_STATE_KEY, self.paper.export_state())
                    except Exception:
                        pass
        except Exception:
            pass

    def _refresh_mcp_snapshot(self, force: bool = False) -> None:
        if not self.mcp:
            return
        now = time.time()
        with self.lock:
            stale = now - self.mcp_loaded_at > MCP_REFRESH_SECONDS
            if not stale and not force and self.state.mcp_snapshot:
                return
        try:
            self.mcp.refresh_tools()
            snapshot = {"at": _now_label(), "breadth": self.mcp.breadth(), "gainers_losers": self.mcp.gainers_losers()}
        except Exception:
            return
        with self.lock:
            self.state.mcp_snapshot = snapshot
            self.mcp_loaded_at = now

    def _set_market_clock(self, clock: dict[str, Any]) -> None:
        with self.lock:
            self.state.market_clock = clock
            self.state.market_status = self.market_status_cache

    def _market_clock(self, force: bool = False) -> dict[str, Any]:
        today = _now_ist().date()
        now = _now_ist()
        self._refresh_market_reference(today)
        holidays = self.holiday_cache.get(today.year, {})
        holiday_name = holidays.get(_date_key(today), "")
        is_weekend = today.weekday() >= 5
        is_holiday = bool(holiday_name)
        in_hours = MARKET_OPEN_TIME <= now.time() <= MARKET_CLOSE_TIME
        should_stream = not is_weekend and not is_holiday and in_hours
        if is_weekend:
            reason = "Weekend"
        elif is_holiday:
            reason = f"Trading holiday: {holiday_name}"
        elif now.time() < MARKET_OPEN_TIME:
            reason = "Before market open"
        elif now.time() > MARKET_CLOSE_TIME:
            reason = "After market close"
        else:
            reason = "Market hours"
        if force and not should_stream:
            reason = f"Manual refresh; {reason}"
        next_open = self._next_trading_start(now)
        return {
            "checkedAt": _now_label(),
            "today": _date_key(today),
            "shouldStream": should_stream,
            "manualRefresh": force,
            "reason": reason,
            "isWeekend": is_weekend,
            "isHoliday": is_holiday,
            "holidayName": holiday_name,
            "marketOpenTime": MARKET_OPEN_TIME.strftime("%H:%M"),
            "marketCloseTime": MARKET_CLOSE_TIME.strftime("%H:%M"),
            "nextOpenAt": next_open.strftime("%Y-%m-%d %H:%M:%S"),
            "secondsToNextOpen": max(0, int((next_open - now).total_seconds())),
            "holidaySourceOk": not self.holiday_error,
            "holidayError": self.holiday_error,
            "marketStatusSourceOk": not self.market_status_error,
            "marketStatusError": self.market_status_error,
            "nextHoliday": self._next_holiday(today),
        }

    def _refresh_market_reference(self, today: dt.date) -> None:
        now = time.time()
        if today.year not in self.holiday_cache or now - self.holiday_loaded_at > 12 * 60 * 60:
            try:
                self.holiday_cache[today.year] = self._parse_holidays(self.client.fetch_trading_holidays())
                self.holiday_loaded_at = now
                self.holiday_error = None
            except Exception as exc:  # noqa: BLE001 - fallback to weekend/time gate and surface in status
                self.holiday_error = str(exc)
                self.holiday_loaded_at = now
                self.holiday_cache.setdefault(today.year, {})
        if now - self.market_status_loaded_at > 5 * 60:
            try:
                self.market_status_cache = self.client.fetch_market_status()
                self.market_status_loaded_at = now
                self.market_status_error = None
            except Exception as exc:  # noqa: BLE001 - informational only
                self.market_status_error = str(exc)
                self.market_status_loaded_at = now

    @staticmethod
    def _parse_holidays(payload: dict[str, Any]) -> dict[str, str]:
        holidays: dict[str, str] = {}
        containers = payload.values() if isinstance(payload, dict) else []
        for container in containers:
            if not isinstance(container, list):
                continue
            for item in container:
                if not isinstance(item, dict):
                    continue
                holiday_date = _parse_nse_date(item.get("tradingDate") or item.get("date") or item.get("holidayDate"))
                if not holiday_date:
                    continue
                description = str(item.get("description") or item.get("name") or item.get("occasion") or "Trading holiday")
                holidays[_date_key(holiday_date)] = description
        return holidays

    def _next_trading_start(self, now: dt.datetime) -> dt.datetime:
        candidate = dt.datetime.combine(now.date(), MARKET_OPEN_TIME)
        if now.time() >= MARKET_OPEN_TIME:
            candidate += dt.timedelta(days=1)
        while True:
            holidays = self.holiday_cache.get(candidate.year, {})
            if candidate.weekday() < 5 and _date_key(candidate.date()) not in holidays:
                return candidate
            candidate += dt.timedelta(days=1)

    def _next_holiday(self, today: dt.date) -> dict[str, str] | None:
        rows = []
        for year_rows in self.holiday_cache.values():
            for date_key, description in year_rows.items():
                holiday_date = _parse_nse_date(date_key)
                if holiday_date and holiday_date >= today:
                    rows.append((holiday_date, description))
        if not rows:
            return None
        holiday_date, description = min(rows, key=lambda item: item[0])
        return {"date": _date_key(holiday_date), "description": description}

    def _fetch_sector_stock_groups(self, sector_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        gain_sectors = sector_rows[:SECTOR_PICK_COUNT]
        loss_sectors = sorted(sector_rows, key=lambda row: row["percentChange"])[:SECTOR_PICK_COUNT]
        selections: list[tuple[dict[str, Any], str]] = []
        seen: set[tuple[str, str]] = set()
        for direction, selected_sectors in (("gain", gain_sectors), ("loss", loss_sectors)):
            for sector in selected_sectors:
                key = (sector["symbol"], direction)
                if key not in seen:
                    seen.add(key)
                    selections.append((sector, direction))
        return [self._fetch_sector_stock_group(sector, direction) for sector, direction in selections]

    def _fetch_sector_stock_group(self, sector: dict[str, Any], direction: str) -> dict[str, Any]:
        sector_symbol = sector["symbol"]
        group: dict[str, Any] = {"sector": sector_symbol, "sectorPercentChange": sector.get("percentChange"),
                                "direction": direction, "stocks": [], "error": None}
        try:
            payload = self.client.fetch_sector_stocks(sector_symbol)
            stocks = self._parse_sector_stocks(payload, sector_symbol, direction)
            enriched = []
            for stock in stocks[:STOCKS_PER_SECTOR]:
                if stock.get("current") is not None:
                    stock.pop("_raw", None)
                    enriched.append(stock)
                    continue
                try:
                    quote = self.client.fetch_quote_equity(stock["symbol"])
                    enriched.append(_stock_row(stock["_raw"], sector_symbol, direction, quote))
                except Exception as exc:  # noqa: BLE001 - a missing quote should not hide the sector table
                    stock.pop("_raw", None)
                    stock["quoteError"] = str(exc)
                    enriched.append(stock)
            group["stocks"] = enriched
        except Exception as exc:  # noqa: BLE001 - surface per-sector fetch failures in the UI
            group["error"] = str(exc)
        return group

    @staticmethod
    def _parse_sector_stocks(payload: dict[str, Any], sector_symbol: str, direction: str) -> list[dict[str, Any]]:
        container = payload.get("data") or []
        rows = container.get("data") if isinstance(container, dict) else container
        rows = rows or []
        stocks: list[dict[str, Any]] = []
        sector_upper = sector_symbol.upper()
        for item in rows:
            if not isinstance(item, dict):
                continue
            symbol = str(item.get("symbol") or "").strip()
            if item.get("priority") == 1 or not symbol or symbol.upper() == sector_upper or symbol.upper().startswith("NIFTY "):
                continue
            stock = _stock_row(item, sector_symbol, direction)
            stock["_raw"] = item
            if stock["percentChange"] is not None:
                stocks.append(stock)
        stocks.sort(key=lambda row: row["percentChange"], reverse=direction == "gain")
        return stocks

    @staticmethod
    def _parse_payload(payload: dict[str, Any]) -> dict[str, Any]:
        rows = payload.get("data") or []
        sector_rows = [_sector_row(item) for item in rows if isinstance(item, dict) and _is_sector_index(item)]
        sector_rows = [row for row in sector_rows if row["percentChange"] is not None]
        sector_rows.sort(key=lambda row: row["percentChange"], reverse=True)
        vix = None
        for item in rows:
            if not isinstance(item, dict):
                continue
            if _clean_index_symbol(str(item.get("indexSymbol") or item.get("index") or "")).upper() == "INDIA VIX":
                vix = {"symbol": "INDIA VIX",
                       "last": _to_float(item.get("last") or item.get("lastPrice") or item.get("ltp")),
                       "change": _to_float(item.get("variation") or item.get("change")),
                       "percentChange": _to_float(item.get("percentChange") or item.get("perChange") or item.get("pChange"))}
                break
        max_gainer = sector_rows[0] if sector_rows else None
        max_loser = sector_rows[-1] if sector_rows else None
        market_status = payload.get("marketStatus") or payload.get("marketState") or {}
        snapshot_time = (
            payload.get("timestamp")
            or payload.get("time")
            or next((item.get("lastUpdateTime") for item in rows if isinstance(item, dict) and item.get("lastUpdateTime")), None)
        )
        return {"sector_rows": sector_rows, "vix": vix, "max_gainer": max_gainer, "max_loser": max_loser,
                "market_status": market_status, "snapshot_time": snapshot_time, "raw_count": len(rows)}


streamer = NSEStreamer()


class DashboardHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class AppHandler(BaseHTTPRequestHandler):
    server_version = "NSEAIInsights/1.0"

    def log_message(self, format: str, *args):  # noqa: A002
        return

    def do_GET(self):  # noqa: N802
        proxied = self._is_flow_path()
        if proxied is not None:
            self._proxy_flow(proxied)
            return
        if self.path == "/" or self.path.startswith("/?"):
            self._serve_static("index.html", "text/html; charset=utf-8")
        elif self.path.startswith("/static/"):
            name = self.path.replace("/static/", "", 1).split("?", 1)[0]
            if name.endswith(".css"):
                content_type = "text/css; charset=utf-8"
            elif name.endswith(".png"):
                content_type = "image/png"
            elif name.endswith(".svg"):
                content_type = "image/svg+xml"
            else:
                content_type = "application/javascript; charset=utf-8"
            self._serve_static(name, content_type)
        elif self.path == "/api/status":
            self._json(streamer.status())
        elif self.path == "/api/visits":
            self._json({"count": visits_read()})
        elif self.path == "/api/paper":
            try:
                self._json({"ok": True, "paper": streamer.paper.api_view()})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)[:200]}, status=500)
        else:
            self._not_found()

    def do_POST(self):  # noqa: N802
        proxied = self._is_flow_path()
        if proxied is not None:
            self._proxy_flow(proxied)
            return
        if self.path == "/api/start":
            started = streamer.start()
            self._json({"ok": True, "started": started, "status": streamer.status()})
        elif self.path == "/api/stop":
            stopped = streamer.stop()
            self._json({"ok": True, "stopped": stopped, "status": streamer.status()})
        elif self.path == "/api/refresh":
            self._json({"ok": True, "status": streamer.refresh_once()})
        elif self.path == "/api/ask":
            payload = self._read_json()
            self._json(streamer.ask(str(payload.get("question") or "")))
        elif self.path == "/api/brief":
            self._json(streamer.brief_now())
        elif self.path == "/api/visit":
            self._json({"count": visits_incr()})
        elif self.path == "/api/paper/config":
            payload = self._read_json()
            try:
                cfg = streamer.paper.update_config(payload)
                self._json({"ok": True, "config": cfg})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)[:200]}, status=500)
        elif self.path == "/api/paper/reset":
            try:
                self._json({"ok": True, "paper": streamer.paper.reset()})
            except Exception as exc:
                self._json({"ok": False, "error": str(exc)[:200]}, status=500)
        else:
            self._not_found()

    def _serve_static(self, name: str, content_type: str) -> None:
        base = os.path.realpath(STATIC_ROOT)
        target = os.path.realpath(os.path.join(STATIC_ROOT, name))
        if not target.startswith(base) or not os.path.exists(target):
            self._not_found()
            return
        with open(target, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _json(self, data: Any, status: int = 200) -> None:
        encoded = json.dumps(data, default=str).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, socket.timeout):
            return

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        try:
            payload = self.rfile.read(length)
            data = json.loads(payload.decode("utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _not_found(self) -> None:
        self._json({"error": "not found"}, 404)

    # -- embedded flow terminal (same container, same-origin) -----------------
    # The Node terminal listens on 127.0.0.1:4600 *inside* the container
    # (local dev: your own machine). Only its own namespaces are forwarded —
    # our routes (/api/status, /static/app.js, …) never collide with these.
    FLOW_PROXY_PREFIXES = (
        "/app/", "/settings", "/api/events", "/api/state", "/api/ob/",
        "/api/stock/", "/api/poll", "/api/edge-report", "/api/upstox/",
        "/static/ob/", "/static/orderblock", "/static/settings", "/vendor/",
        "/market-hours.js",
    )

    def _is_flow_path(self) -> str | None:
        path = (self.path or "").split("?", 1)[0]
        for prefix in self.FLOW_PROXY_PREFIXES:
            if path == prefix.rstrip("/") or path.startswith(prefix):
                return self.path
        return None

    def _flow_offline_page(self) -> None:
        html = ("<!doctype html><html><head><meta charset='utf-8'>"
                "<style>body{background:#050807;color:#e8eef4;font-family:system-ui,sans-serif;"
                "display:grid;place-items:center;min-height:90vh;margin:0;text-align:center}"
                ".n{font-size:15px;color:#8b93a7;letter-spacing:.14em;text-transform:uppercase}"
                ".t{font-size:26px;margin:10px 0 6px;color:#e8b76a}.s{font-size:14px;color:#8b93a7;max-width:420px;line-height:1.6}</style></head><body>"
                "<div><div class='n'>Order Flow Terminal</div><div class='t'>Feed terminal is offline</div>"
                "<div class='s'>The live engine isn't reachable. Start the flow terminal "
                "(same folder: <span style='font-family:monospace'>npm start</span> in "
                "<span style='font-family:monospace'>flow/</span>) and reload.</div>"
                "</div></body></html>").encode("utf-8")
        try:
            self.send_response(502)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, socket.timeout):
            pass

    def _proxy_flow(self, subpath: str) -> None:
        target = FLOW_TERMINAL_URL.rstrip("/") + subpath
        length = 0
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else None
        fwd_headers = {}
        for key in ("Cookie", "Content-Type", "Accept", "Accept-Language"):
            value = self.headers.get(key)
            if value:
                fwd_headers[key] = value
        fwd_headers["X-Forwarded-For"] = (self.client_address[0] if self.client_address else "?")
        fwd_headers["X-Forwarded-Proto"] = "http"
        try:
            req = request.Request(target, data=body, headers=fwd_headers, method=self.command)
            upstream = request.urlopen(req, timeout=120)
        except error.HTTPError as exc:
            try:
                detail = exc.read()
            except Exception:
                detail = b""
            try:
                self.send_response(exc.code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(detail or b'{"error":"upstream error"}')
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, socket.timeout):
                pass
            return
        except Exception:
            self._flow_offline_page()
            return
        try:
            self.send_response(upstream.status)
            content_type = upstream.headers.get("Content-Type", "application/octet-stream")
            self.send_header("Content-Type", content_type)
            try:
                for cookie in upstream.headers.get_all("Set-Cookie") or []:
                    self.send_header("Set-Cookie", cookie)
            except Exception:
                pass
            self.end_headers()
            while True:
                chunk = upstream.read(32768)
                if not chunk:
                    break
                self.wfile.write(chunk)
                try:
                    self.wfile.flush()
                except Exception:
                    break
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, socket.timeout):
            return


def main() -> None:
    # HOST/PORT from env so always-on hosts (Railway/Render) can bind correctly.
    # Local default stays http://127.0.0.1:8775. When PORT is explicitly set
    # (containers, Render), default to 0.0.0.0 so the port is reachable —
    # binding localhost there makes the service invisible ("no open ports").
    if os.getenv("HOST"):
        host = os.getenv("HOST", "127.0.0.1")
    else:
        host = "0.0.0.0" if os.getenv("PORT") else "127.0.0.1"
    try:
        port = int(os.getenv("PORT", "8775") or "8775")
    except ValueError:
        port = 8775
    streamer.start()
    # One full snapshot at boot so cold starts (incl. off-hours restarts)
    # show last-close data immediately instead of waiting for market open.
    threading.Thread(target=streamer.refresh_once, name="nse-initial-snapshot", daemon=True).start()
    server = DashboardHTTPServer((host, port), AppHandler)
    url = f"http://{host}:{port}"
    print(f"NSE AI Insights Dashboard: {url}")
    print(f"Source: {NSE_HEATMAP_URL} + NSE MCP")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCtrl+C received. Shutting down...")
    finally:
        streamer.stop()
        server.server_close()
        print("NSE AI Insights Dashboard stopped.")