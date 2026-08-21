from __future__ import annotations

from dataclasses import dataclass, field
import datetime as dt
from http import cookiejar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import ssl
import threading
import time
from typing import Any
from urllib import error, parse, request
import webbrowser


ROOT = Path(__file__).resolve().parents[2]
STATIC_ROOT = Path(__file__).resolve().parent / "static"
DATA_ROOT = ROOT / "data"
RUN_ROOT = ROOT / ".run"
PAPER_STATE_PATH = DATA_ROOT / "paper_trading_state.json"
UPSTOX_INSTRUMENT_CACHE_PATH = DATA_ROOT / "upstox_instrument_cache.json"
UPSTOX_TOKEN_FILE = Path(os.getenv("UPSTOX_TOKEN_FILE", str(RUN_ROOT / "upstox-token.json")))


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


def _clean_symbol_set(values: Any) -> set[str]:
    if isinstance(values, str):
        raw_values = values.replace(";", ",").split(",")
    elif isinstance(values, (list, tuple, set)):
        raw_values = values
    else:
        raw_values = []
    return {
        str(value or "").strip().upper()
        for value in raw_values
        if str(value or "").strip()
    }

NSE_HOME = "https://www.nseindia.com"
NSE_HEATMAP_URL = f"{NSE_HOME}/market-data/live-market-indices/heatmap"
NSE_LIVE_EQUITY_URL = f"{NSE_HOME}/market-data/live-equity-market?symbol=NIFTY%2050"
NSE_ALL_INDICES_API = f"{NSE_HOME}/api/allIndices"
NSE_STOCK_INDICES_API = f"{NSE_HOME}/api/NextApi/apiClient/marketWatchApi?functionName=getIndicesData"
NSE_QUOTE_EQUITY_API = f"{NSE_HOME}/api/quote-equity"
NSE_MARKET_STATUS_API = f"{NSE_HOME}/api/marketStatus"
NSE_HOLIDAY_API = f"{NSE_HOME}/api/holiday-master?type=trading"
POLL_SECONDS = 1
IDLE_POLL_SECONDS = 300
SECTOR_PICK_COUNT = 2
STOCKS_PER_SECTOR = 5
PAPER_INITIAL_CAPITAL = 1_000_000.0
PAPER_TRADE_ALLOCATION = 50_000.0
PAPER_COMBINED_TRADE_ALLOCATION = _env_float("PAPER_COMBINED_TRADE_ALLOCATION", PAPER_TRADE_ALLOCATION)
COMBINED_CONFIRM_WINDOW_SECONDS = _env_float("PAPER_COMBINED_CONFIRM_WINDOW_SECONDS", 5.0)
THESIS_VWAP_KEY = "vwap"
THESIS_FIB_KEY = "fib"
THESIS_COMBINED_KEY = "combined"
THESIS_VWAP = "VWAP M5 Retest"
THESIS_FIB = "Fib Retracement Confirm"
THESIS_COMBINED = "Combined"
THESIS_DEFAULTS = {
    THESIS_VWAP_KEY: {
        "label": THESIS_VWAP,
        "enabled": _env_flag("PAPER_THESIS_VWAP_ENABLED", True),
        "allocation": PAPER_TRADE_ALLOCATION,
    },
    THESIS_FIB_KEY: {
        "label": THESIS_FIB,
        "enabled": _env_flag("PAPER_THESIS_FIB_ENABLED", True),
        "allocation": PAPER_TRADE_ALLOCATION,
    },
    THESIS_COMBINED_KEY: {
        "label": THESIS_COMBINED,
        "enabled": _env_flag("PAPER_THESIS_COMBINED_ENABLED", False),
        "allocation": PAPER_COMBINED_TRADE_ALLOCATION,
    },
}
PAPER_BANNED_SYMBOLS = {"SAREGAMA", "COFORGE"} | _clean_symbol_set(os.getenv("PAPER_BANNED_SYMBOLS", ""))
M5_SECONDS = 300
VWAP_RETEST_TOLERANCE = 0.003
PAPER_START_HOUR = 9
PAPER_START_MINUTE = 20
PAPER_ENTRY_CUTOFF_HOUR = 15
PAPER_ENTRY_CUTOFF_MINUTE = 0
PAPER_MIN_RR = float(os.getenv("PAPER_MIN_RR", "2") or "2")
DAILY_STOCK_SL_LIMIT = int(os.getenv("DAILY_STOCK_SL_LIMIT", "3") or "3")
MARKET_OPEN_TIME = dt.time(9, 15)
MARKET_CLOSE_TIME = dt.time(15, 31)
UPSTOX_API_BASE_URL = os.getenv("UPSTOX_API_BASE_URL", "https://api.upstox.com/v2").strip().rstrip("/")
UPSTOX_INSTRUMENT_OVERRIDES = os.getenv("UPSTOX_INSTRUMENT_OVERRIDES", "").strip()
UPSTOX_MARKET_FEED_MODE = os.getenv("UPSTOX_MARKET_FEED_MODE", "ltpc").strip().lower()
UPSTOX_RECONNECT_SECONDS = int(os.getenv("UPSTOX_RECONNECT_SECONDS", "30") or "30")
UPSTOX_TOKEN_PREFERENCE = os.getenv("UPSTOX_TOKEN_PREFERENCE", "analytics").strip().lower()
UPSTOX_WEBSOCKET_ENABLED = os.getenv("UPSTOX_WEBSOCKET_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}

SECTOR_KEYWORDS = {
    "AUTO",
    "BANK",
    "CAPITAL GOODS",
    "CEMENT",
    "CHEMICALS",
    "COMMERCIAL & TRANSPORT SERVICES",
    "CONSTRUCTION",
    "CONSUMER DURABLES",
    "CONSUMER SERVICES",
    "FINANCIAL SERVICES",
    "FMCG",
    "HEALTHCARE",
    "HOSPITALS",
    "HOUSING FINANCE",
    "INSURANCE",
    "IT",
    "MEDIA",
    "METAL",
    "MIDSML IT & TELECOM",
    "MIDSMALL FINANCIAL SERVICES",
    "MIDSMALL HEALTHCARE",
    "NBFC",
    "OIL & GAS",
    "PHARMA",
    "POWER",
    "PRIVATE BANK",
    "PSU BANK",
    "REALTY",
    "REITS & REALTY",
    "RETAIL",
    "TELECOMMUNICATION",
}


def _now_label() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S %Z")


def _upstox_token_file_value(*keys: str) -> str:
    try:
        payload = json.loads(UPSTOX_TOKEN_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(payload, dict):
        return ""
    for key in keys:
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return ""


UPSTOX_ACCESS_TOKEN = (
    os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
    or os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip()
    or (
        _upstox_token_file_value("analytics_token", "access_token")
        if UPSTOX_TOKEN_PREFERENCE == "analytics"
        else _upstox_token_file_value("access_token", "analytics_token")
    )
)


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).replace(",", "").replace("%", "").strip()
    if not text or text.lower() in {"-", "none", "nan"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _first_float(*values: Any) -> float | None:
    for value in values:
        number = _to_float(value)
        if number is not None:
            return number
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
        "rawKey": item.get("key") or item.get("indexType") or "",
    }


def _quote_price_info(quote_payload: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(quote_payload, dict):
        return {}
    price_info = quote_payload.get("priceInfo")
    return price_info if isinstance(price_info, dict) else {}


def _derived_vwap(item: dict[str, Any]) -> float | None:
    traded_value = _to_float(item.get("totalTradedValue") or item.get("tradedValue"))
    volume = _to_float(item.get("totalTradedVolume") or item.get("volume"))
    if not traded_value or not volume:
        return None
    vwap = traded_value / volume
    return vwap if 0 < vwap < 1_000_000 else None


def _stock_row(
    item: dict[str, Any],
    sector_symbol: str,
    direction: str,
    quote_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    price_info = _quote_price_info(quote_payload)
    high_low = price_info.get("intraDayHighLow") if isinstance(price_info.get("intraDayHighLow"), dict) else {}
    symbol = str(item.get("symbol") or item.get("identifier") or "-").strip()
    last_price = _first_float(price_info.get("lastPrice"), item.get("lastPrice"), item.get("ltp"), item.get("last"))
    change = _first_float(price_info.get("change"), item.get("change"), item.get("netChange"))
    percent_change = _first_float(price_info.get("pChange"), item.get("pChange"), item.get("perChange"), item.get("percentChange"))
    return {
        "sector": sector_symbol,
        "direction": direction,
        "symbol": symbol,
        "name": item.get("meta", {}).get("companyName") if isinstance(item.get("meta"), dict) else item.get("companyName") or "",
        "open": _first_float(price_info.get("open"), item.get("open")),
        "current": last_price,
        "vwap": _first_float(price_info.get("vwap"), item.get("vwap"), item.get("averagePrice"), _derived_vwap(item)),
        "change": change,
        "percentChange": percent_change,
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


def _trade_date_key(trade: dict[str, Any], *fields: str) -> str | None:
    for field in fields:
        text = str(trade.get(field) or "").strip()
        if len(text) >= 10:
            day = _valid_date_key(text[:10])
            if day:
                return day
    return None


def _risk_reward(side: str, entry: float, stop_loss: float, target: float) -> float | None:
    if side == "BUY":
        risk = entry - stop_loss
        reward = target - entry
    else:
        risk = stop_loss - entry
        reward = entry - target
    if risk <= 0 or reward <= 0:
        return None
    return reward / risk


def _trade_r_multiple(side: str, entry: float, stop_loss: float, price: float) -> float | None:
    if side == "BUY":
        risk_per_share = entry - stop_loss
        pnl_per_share = price - entry
    else:
        risk_per_share = stop_loss - entry
        pnl_per_share = entry - price
    if risk_per_share <= 0:
        return None
    return pnl_per_share / risk_per_share


def _trade_pnl(side: str, entry: float, price: float, quantity: int) -> float:
    if side == "BUY":
        return (price - entry) * quantity
    return (entry - price) * quantity


class PaperTradingEngine:
    def __init__(self) -> None:
        self.initial_capital = PAPER_INITIAL_CAPITAL
        self.trade_allocation = PAPER_TRADE_ALLOCATION
        self.thesis_config = self._default_thesis_config()
        self.banned_symbols = set(PAPER_BANNED_SYMBOLS)
        self.realized_pnl = 0.0
        self.candles: dict[str, list[dict[str, Any]]] = {}
        self.active_trades: dict[str, dict[str, Any]] = {}
        self.closed_trades: list[dict[str, Any]] = []
        self.fib_watch: dict[str, dict[str, Any]] = {}
        self.signal_history: dict[str, dict[str, Any]] = {}
        self.intraday_state_date = _today_key()
        self.next_trade_id = 1
        self.last_ideas: list[dict[str, Any]] = []
        self.last_saved_at: str | None = None
        self.persistence_error: str | None = None
        self.market_open = True
        self._load()

    def update(self, stock_groups: list[dict[str, Any]], market_open: bool = True) -> dict[str, Any]:
        self._reset_intraday_state_if_needed()
        self.market_open = market_open
        stocks = self._selected_stocks(stock_groups)
        now = time.time()
        session_open = market_open and self._session_is_open(now)
        if not session_open:
            self.last_ideas = []
            self._persist()
            return self.snapshot()
        for stock in stocks:
            self._update_candle(stock, now)
        self._mark_active_trades(stocks)
        ideas = self._build_ideas(stocks, now)
        self._activate_ready_ideas(ideas, now)
        self._mark_active_trades(stocks)
        self.last_ideas = ideas
        self._persist()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        active = list(self.active_trades.values())
        active_allocated = sum(trade["allocation"] for trade in active)
        unrealized_pnl = sum(trade.get("unrealizedPnl") or 0 for trade in active)
        equity = self.initial_capital + self.realized_pnl + unrealized_pnl
        closed_count = len(self.closed_trades)
        winning_trades = [trade for trade in self.closed_trades if (_to_float(trade.get("realizedPnl")) or 0) > 0]
        losing_trades = [trade for trade in self.closed_trades if (_to_float(trade.get("realizedPnl")) or 0) < 0]
        gross_profit = sum(_to_float(trade.get("realizedPnl")) or 0 for trade in winning_trades)
        gross_loss = abs(sum(_to_float(trade.get("realizedPnl")) or 0 for trade in losing_trades))
        profit_factor = gross_profit / gross_loss if gross_loss else None
        return {
            "initialCapital": self.initial_capital,
            "allocationPerTrade": self.trade_allocation,
            "combinedAllocationPerTrade": self._thesis_allocation(THESIS_COMBINED),
            "thesisConfig": self.thesis_config,
            "bannedSymbols": sorted(self.banned_symbols),
            "availableCapital": self.initial_capital + self.realized_pnl - active_allocated,
            "allocatedCapital": active_allocated,
            "realizedPnl": self.realized_pnl,
            "unrealizedPnl": unrealized_pnl,
            "equity": equity,
            "activeCount": len(active),
            "closedCount": closed_count,
            "totalTrades": len(active) + closed_count,
            "winningTrades": len(winning_trades),
            "losingTrades": len(losing_trades),
            "winRate": (len(winning_trades) / closed_count) * 100 if closed_count else None,
            "profitFactor": profit_factor,
            "profitFactorLabel": f"{profit_factor:.2f}" if profit_factor is not None else "No losses" if gross_profit > 0 else "-",
            "dailyReport": self.daily_report(active=active),
            "tradeFilters": {
                "minRrExclusive": PAPER_MIN_RR,
                "dailyStockSlLimit": DAILY_STOCK_SL_LIMIT,
                "combinedConfirmWindowSeconds": COMBINED_CONFIRM_WINDOW_SECONDS,
                "bannedSymbols": sorted(self.banned_symbols),
                "entryCutoff": f"{PAPER_ENTRY_CUTOFF_HOUR:02d}:{PAPER_ENTRY_CUTOFF_MINUTE:02d}",
            },
            "ideaCount": len(self.last_ideas),
            "sessionOpen": self.market_open and self._session_is_open(),
            "sessionStart": f"{PAPER_START_HOUR:02d}:{PAPER_START_MINUTE:02d}",
            "entryCutoff": f"{PAPER_ENTRY_CUTOFF_HOUR:02d}:{PAPER_ENTRY_CUTOFF_MINUTE:02d}",
            "entriesAllowed": self._entries_allowed(),
            "sessionStatus": self._session_status(),
            "lastSavedAt": self.last_saved_at,
            "persistencePath": str(PAPER_STATE_PATH),
            "persistenceError": self.persistence_error,
            "ideas": self.last_ideas,
            "openTrades": active,
            "activeTrades": active,
            "closedTrades": self.closed_trades[-12:],
            "allTrades": self._all_trades_newest_first(active),
        }

    def _all_trades_newest_first(self, active: list[dict[str, Any]]) -> list[dict[str, Any]]:
        trades = [*active, *self.closed_trades]
        return sorted(
            trades,
            key=lambda trade: str(trade.get("entryTime") or trade.get("openedAt") or ""),
            reverse=True,
        )

    def daily_report(self, date_key: str | None = None, active: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        all_dates = str(date_key or "").strip().lower() == "all"
        day_key = _valid_date_key(date_key) or _today_key()
        active_trades = list(self.active_trades.values()) if active is None else active
        if all_dates:
            closed_today = list(self.closed_trades)
            active_for_day = active_trades
        else:
            closed_today = [
                trade for trade in self.closed_trades
                if _trade_date_key(trade, "exitTime", "closedAt") == day_key
            ]
            active_for_day = active_trades if day_key == _today_key() else [
                trade for trade in active_trades
                if _trade_date_key(trade, "entryTime", "openedAt") == day_key
            ]
        closed_stats = self._closed_stats(closed_today)
        open_pnl = sum(_to_float(trade.get("unrealizedPnl")) or 0 for trade in active_for_day)
        realized_pnl = closed_stats["pnl"]
        return {
            "date": "All" if all_dates else day_key,
            "isAll": all_dates,
            "today": _today_key(),
            "realizedPnl": _round_price(realized_pnl),
            "unrealizedPnl": _round_price(open_pnl),
            "totalPnl": _round_price(realized_pnl + open_pnl),
            "closedTrades": len(closed_today),
            "openTrades": len(active_for_day),
            "totalTrades": len(closed_today) + len(active_for_day),
            "slTrades": self._all_sl_count() if all_dates else self._daily_sl_count(day_key),
            "dailyStockSlLimit": DAILY_STOCK_SL_LIMIT,
            "winningTrades": closed_stats["wins"],
            "losingTrades": closed_stats["losses"],
            "winRate": closed_stats["winRate"],
            "profitFactor": closed_stats["profitFactor"],
            "profitFactorLabel": closed_stats["profitFactorLabel"],
            "availableDates": self._available_report_dates(active_trades),
            "stockRows": self._group_report_rows(closed_today, active_for_day, "symbol"),
            "thesisRows": self._group_report_rows(closed_today, active_for_day, "thesis"),
            "exitRows": self._exit_report_rows(closed_today),
        }

    def _available_report_dates(self, active: list[dict[str, Any]]) -> list[str]:
        dates = {_today_key()}
        for trade in self.closed_trades:
            day = _trade_date_key(trade, "exitTime", "closedAt", "entryTime", "openedAt")
            if day:
                dates.add(day)
        for trade in active:
            day = _trade_date_key(trade, "entryTime", "openedAt")
            if day:
                dates.add(day)
        return sorted(dates)

    @staticmethod
    def _closed_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
        pnls = [_to_float(trade.get("realizedPnl")) or 0 for trade in trades]
        wins = len([pnl for pnl in pnls if pnl > 0])
        losses = len([pnl for pnl in pnls if pnl < 0])
        gross_profit = sum(pnl for pnl in pnls if pnl > 0)
        gross_loss = abs(sum(pnl for pnl in pnls if pnl < 0))
        profit_factor = gross_profit / gross_loss if gross_loss else None
        return {
            "pnl": sum(pnls),
            "wins": wins,
            "losses": losses,
            "winRate": (wins / len(trades)) * 100 if trades else None,
            "profitFactor": profit_factor,
            "profitFactorLabel": f"{profit_factor:.2f}" if profit_factor is not None else "No losses" if gross_profit > 0 else "-",
        }

    def _group_report_rows(
        self,
        closed_trades: list[dict[str, Any]],
        active_trades: list[dict[str, Any]],
        group_key: str,
    ) -> list[dict[str, Any]]:
        groups: dict[str, dict[str, Any]] = {}
        for trade in closed_trades:
            label = str(trade.get(group_key) or "-")
            row = groups.setdefault(label, {"name": label, "closed": [], "open": []})
            row["closed"].append(trade)
        for trade in active_trades:
            label = str(trade.get(group_key) or "-")
            row = groups.setdefault(label, {"name": label, "closed": [], "open": []})
            row["open"].append(trade)

        rows = []
        for label, group in groups.items():
            stats = self._closed_stats(group["closed"])
            open_pnl = sum(_to_float(trade.get("unrealizedPnl")) or 0 for trade in group["open"])
            rows.append({
                "name": label,
                "realizedPnl": _round_price(stats["pnl"]),
                "unrealizedPnl": _round_price(open_pnl),
                "totalPnl": _round_price(stats["pnl"] + open_pnl),
                "closedTrades": len(group["closed"]),
                "openTrades": len(group["open"]),
                "totalTrades": len(group["closed"]) + len(group["open"]),
                "winningTrades": stats["wins"],
                "losingTrades": stats["losses"],
                "winRate": stats["winRate"],
                "profitFactorLabel": stats["profitFactorLabel"],
            })
        rows.sort(key=lambda row: row["totalPnl"] or 0, reverse=True)
        return rows

    def _exit_report_rows(self, closed_trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for trade in closed_trades:
            reason = str(trade.get("exitReason") or "UNKNOWN")
            grouped.setdefault(reason, []).append(trade)
        rows = []
        for reason, trades in grouped.items():
            stats = self._closed_stats(trades)
            rows.append({
                "name": reason,
                "realizedPnl": _round_price(stats["pnl"]),
                "closedTrades": len(trades),
                "winningTrades": stats["wins"],
                "losingTrades": stats["losses"],
                "winRate": stats["winRate"],
                "profitFactorLabel": stats["profitFactorLabel"],
            })
        rows.sort(key=lambda row: row["realizedPnl"] or 0, reverse=True)
        return rows

    def _daily_sl_count(self, day_key: str | None = None) -> int:
        day = _valid_date_key(day_key) or _today_key()
        return len([
            trade for trade in self.closed_trades
            if _trade_date_key(trade, "exitTime", "closedAt") == day
            and str(trade.get("exitReason") or trade.get("status") or "").upper() == "SL"
        ])

    def _all_sl_count(self) -> int:
        return len([
            trade for trade in self.closed_trades
            if str(trade.get("exitReason") or trade.get("status") or "").upper() == "SL"
        ])

    def _daily_stock_sl_count(self, symbol: str, day_key: str | None = None) -> int:
        day = _valid_date_key(day_key) or _today_key()
        clean_symbol = str(symbol or "").strip().upper()
        if not clean_symbol:
            return 0
        return len([
            trade for trade in self.closed_trades
            if str(trade.get("symbol") or "").strip().upper() == clean_symbol
            and _trade_date_key(trade, "exitTime", "closedAt") == day
            and str(trade.get("exitReason") or trade.get("status") or "").upper() == "SL"
        ])

    @staticmethod
    def _default_thesis_config() -> dict[str, dict[str, Any]]:
        return {
            key: {
                "label": str(config["label"]),
                "enabled": bool(config["enabled"]),
                "allocation": float(config["allocation"]),
            }
            for key, config in THESIS_DEFAULTS.items()
        }

    def _normalize_thesis_config(self, payload: Any) -> dict[str, dict[str, Any]]:
        # Saved paper-trading state is historical trade data. Runtime thesis
        # switches and allocation sizes are controlled by constants/env above.
        return self._default_thesis_config()

    @staticmethod
    def _thesis_key(thesis: str) -> str:
        if thesis == THESIS_VWAP:
            return THESIS_VWAP_KEY
        if thesis == THESIS_FIB:
            return THESIS_FIB_KEY
        if thesis == THESIS_COMBINED:
            return THESIS_COMBINED_KEY
        return str(thesis or "").strip().lower()

    def _thesis_enabled(self, thesis: str) -> bool:
        return bool(self.thesis_config.get(self._thesis_key(thesis), {}).get("enabled"))

    def _thesis_allocation(self, thesis: str) -> float:
        allocation = _to_float(self.thesis_config.get(self._thesis_key(thesis), {}).get("allocation"))
        return allocation if allocation and allocation > 0 else self.trade_allocation

    def _load(self) -> None:
        if not PAPER_STATE_PATH.exists():
            return
        try:
            payload = json.loads(PAPER_STATE_PATH.read_text(encoding="utf-8"))
            self.initial_capital = _to_float(payload.get("initialCapital")) or PAPER_INITIAL_CAPITAL
            self.trade_allocation = _to_float(payload.get("allocationPerTrade")) or PAPER_TRADE_ALLOCATION
            self.thesis_config = self._normalize_thesis_config(payload.get("thesisConfig"))
            self.banned_symbols = set(PAPER_BANNED_SYMBOLS) | _clean_symbol_set(payload.get("bannedSymbols"))
            self.realized_pnl = _to_float(payload.get("realizedPnl")) or 0.0
            self.candles = payload.get("candles") if isinstance(payload.get("candles"), dict) else {}
            self.fib_watch = payload.get("fibWatch") if isinstance(payload.get("fibWatch"), dict) else {}
            self.signal_history = payload.get("signalHistory") if isinstance(payload.get("signalHistory"), dict) else {}
            self.intraday_state_date = _valid_date_key(payload.get("intradayStateDate")) or _today_key()
            self._prune_intraday_state()
            open_trades = payload.get("openTrades") or payload.get("activeTrades")
            self.active_trades = open_trades if isinstance(open_trades, dict) else {}
            self.closed_trades = payload.get("closedTrades") if isinstance(payload.get("closedTrades"), list) else []
            self._normalize_loaded_trades()
            saved_ideas = payload.get("ideas") if isinstance(payload.get("ideas"), list) else []
            self.last_ideas = [
                idea for idea in saved_ideas
                if self._thesis_enabled(str(idea.get("thesis") or ""))
            ]
            self.next_trade_id = int(payload.get("nextTradeId") or self._next_trade_id_from_history())
            self.last_saved_at = payload.get("lastSavedAt") or payload.get("savedAt")
            self.persistence_error = None
        except Exception as exc:  # noqa: BLE001 - keep dashboard usable and surface persistence trouble
            self.persistence_error = f"Could not load paper trading state: {exc}"

    def _persist(self) -> None:
        payload = {
            "schemaVersion": 1,
            "savedAt": _now_label(),
            "initialCapital": self.initial_capital,
            "allocationPerTrade": self.trade_allocation,
            "combinedAllocationPerTrade": self._thesis_allocation(THESIS_COMBINED),
            "thesisConfig": self.thesis_config,
            "bannedSymbols": sorted(self.banned_symbols),
            "realizedPnl": self.realized_pnl,
            "nextTradeId": self.next_trade_id,
            "intradayStateDate": self.intraday_state_date,
            "candles": self.candles,
            "fibWatch": self.fib_watch,
            "signalHistory": self.signal_history,
            "openTrades": self.active_trades,
            "activeTrades": self.active_trades,
            "closedTrades": self.closed_trades,
            "ideas": self.last_ideas,
        }
        try:
            DATA_ROOT.mkdir(parents=True, exist_ok=True)
            temp_path = PAPER_STATE_PATH.with_suffix(".tmp")
            temp_path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
            temp_path.replace(PAPER_STATE_PATH)
            self.last_saved_at = payload["savedAt"]
            self.persistence_error = None
        except Exception as exc:  # noqa: BLE001 - surface persistence trouble to the UI
            self.persistence_error = f"Could not save paper trading state: {exc}"

    def _reset_intraday_state_if_needed(self) -> None:
        today = _today_key()
        if self.intraday_state_date == today:
            self._prune_intraday_state()
            return
        self.candles = {}
        self.fib_watch = {}
        self.signal_history = {}
        self.last_ideas = []
        self.intraday_state_date = today

    def _prune_intraday_state(self) -> None:
        today = _today_key()
        self.intraday_state_date = today
        self.fib_watch = {
            key: watch
            for key, watch in self.fib_watch.items()
            if self._fib_watch_is_today(watch, today)
        }
        self.signal_history = {
            key: signal
            for key, signal in self.signal_history.items()
            if self._signal_is_today(signal, today)
        }
        self.candles = {
            symbol: today_candles
            for symbol, candles in self.candles.items()
            if isinstance(candles, list)
            for today_candles in [[candle for candle in candles if self._candle_is_today(candle, today)]]
            if today_candles
        }

    @staticmethod
    def _fib_watch_is_today(watch: dict[str, Any], today: str) -> bool:
        if not isinstance(watch, dict):
            return False
        watch_date = _valid_date_key(watch.get("date"))
        if watch_date:
            return watch_date == today
        seen_at = str(watch.get("seenAt") or "")
        return len(seen_at) >= 10 and seen_at[:10] == today

    @staticmethod
    def _signal_is_today(signal: dict[str, Any], today: str) -> bool:
        if not isinstance(signal, dict):
            return False
        signal_date = _valid_date_key(signal.get("date"))
        if signal_date:
            return signal_date == today
        confirmed_at = _to_float(signal.get("confirmedAt"))
        if confirmed_at is None:
            return False
        return time.strftime("%Y-%m-%d", time.localtime(confirmed_at)) == today

    @staticmethod
    def _candle_is_today(candle: dict[str, Any], today: str) -> bool:
        if not isinstance(candle, dict):
            return False
        bucket = _to_float(candle.get("bucket"))
        if bucket is None:
            return False
        return time.strftime("%Y-%m-%d", time.localtime(bucket)) == today

    def _next_trade_id_from_history(self) -> int:
        max_id = 0
        trades = [*self.active_trades.values(), *self.closed_trades]
        for trade in trades:
            text = str(trade.get("id") or "")
            if text.startswith("PT") and text[2:].isdigit():
                max_id = max(max_id, int(text[2:]))
        return max_id + 1

    def _normalize_loaded_trades(self) -> None:
        for trade in self.active_trades.values():
            trade["entryTime"] = trade.get("entryTime") or trade.get("openedAt") or "-"
            trade["openedAt"] = trade["entryTime"]
            trade["quantity"] = int(_to_float(trade.get("quantity")) or 0)
        for trade in self.closed_trades:
            trade["entryTime"] = trade.get("entryTime") or trade.get("openedAt") or "-"
            trade["openedAt"] = trade["entryTime"]
            trade["exitTime"] = trade.get("exitTime") or trade.get("closedAt") or "-"
            trade["closedAt"] = trade["exitTime"]
            trade["quantity"] = int(_to_float(trade.get("quantity")) or 0)

    @staticmethod
    def _session_is_open(now: float | None = None) -> bool:
        local_time = time.localtime(now or time.time())
        if local_time.tm_hour > PAPER_START_HOUR:
            return True
        return local_time.tm_hour == PAPER_START_HOUR and local_time.tm_min >= PAPER_START_MINUTE

    @staticmethod
    def _entries_allowed(now: float | None = None) -> bool:
        local_time = time.localtime(now or time.time())
        if local_time.tm_hour < PAPER_ENTRY_CUTOFF_HOUR:
            return True
        return local_time.tm_hour == PAPER_ENTRY_CUTOFF_HOUR and local_time.tm_min < PAPER_ENTRY_CUTOFF_MINUTE

    def _session_status(self) -> str:
        if not self.market_open:
            return "Market closed; paper entries paused"
        if self._session_is_open() and not self._entries_allowed():
            return f"Managing active trades; new entries stopped after {PAPER_ENTRY_CUTOFF_HOUR:02d}:{PAPER_ENTRY_CUTOFF_MINUTE:02d}"
        if self._session_is_open():
            return "Paper engine active"
        return f"Waiting until {PAPER_START_HOUR:02d}:{PAPER_START_MINUTE:02d} to start paper trading"

    def _selected_stocks(self, stock_groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
        stocks = []
        for group in stock_groups:
            for stock in group.get("stocks") or []:
                merged = {**stock, "sector": group.get("sector") or stock.get("sector"), "direction": group.get("direction") or stock.get("direction")}
                symbol = str(merged.get("symbol") or "").strip().upper()
                if symbol and symbol not in self.banned_symbols and _to_float(merged.get("current")) is not None:
                    stocks.append(merged)
        return stocks

    def _update_candle(self, stock: dict[str, Any], now: float) -> None:
        symbol = stock["symbol"]
        price = _to_float(stock.get("current"))
        if price is None:
            return
        bucket = int(now // M5_SECONDS) * M5_SECONDS
        candles = self.candles.setdefault(symbol, [])
        if not candles or candles[-1]["bucket"] != bucket:
            candles.append(
                {
                    "bucket": bucket,
                    "startedAt": time.strftime("%H:%M:%S", time.localtime(bucket)),
                    "open": price,
                    "high": price,
                    "low": price,
                    "close": price,
                    "ticks": 1,
                }
            )
            del candles[:-12]
            return
        candle = candles[-1]
        candle["high"] = max(candle["high"], price)
        candle["low"] = min(candle["low"], price)
        candle["close"] = price
        candle["ticks"] += 1

    def _latest_candle(self, symbol: str) -> dict[str, Any] | None:
        candles = self.candles.get(symbol) or []
        return candles[-1] if candles else None

    def _build_ideas(self, stocks: list[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
        signal_time = now or time.time()
        ideas = []
        for stock in stocks:
            side = "BUY" if stock.get("direction") == "gain" else "SHORT"
            vwap_idea = self._vwap_idea(stock, side)
            fib_idea = self._fib_idea(stock, side)
            for idea in (vwap_idea, fib_idea):
                if idea:
                    self._sync_signal_history(idea, signal_time)
                    ideas.append(idea)
            combined_idea = (
                self._combined_idea(stock, side, vwap_idea, fib_idea, signal_time)
                if self._thesis_enabled(THESIS_COMBINED)
                else None
            )
            if combined_idea:
                ideas.append(combined_idea)
        return [idea for idea in ideas if idea]

    def _vwap_idea(self, stock: dict[str, Any], side: str) -> dict[str, Any] | None:
        price = _to_float(stock.get("current"))
        vwap = _to_float(stock.get("vwap"))
        day_high = _to_float(stock.get("high"))
        day_low = _to_float(stock.get("low"))
        candle = self._latest_candle(stock["symbol"])
        if price is None or vwap is None or day_high is None or day_low is None or not candle:
            return None
        retest = abs(price - vwap) / vwap <= VWAP_RETEST_TOLERANCE
        confirm = self._candle_confirms(candle, side)
        entry, stop_loss, target = self._levels(side, price, day_low, day_high, candle)
        return self._idea(
            stock,
            side,
            THESIS_VWAP,
            "Price retraces to VWAP, then a 5-minute confirmation candle triggers the trade.",
            entry,
            stop_loss,
            target,
            retest and confirm,
            "Ready: VWAP retest with M5 confirmation"
            if retest and confirm
            else "Waiting for VWAP retest"
            if not retest
            else f"Waiting for M5 {'bullish' if side == 'BUY' else 'bearish'} candle",
            candle,
        )

    def _fib_idea(self, stock: dict[str, Any], side: str) -> dict[str, Any] | None:
        price = _to_float(stock.get("current"))
        day_high = _to_float(stock.get("high"))
        day_low = _to_float(stock.get("low"))
        candle = self._latest_candle(stock["symbol"])
        if price is None or day_high is None or day_low is None or day_high <= day_low or not candle:
            return None
        zone_low, zone_high = self._fib_zone(side, day_low, day_high)
        in_zone = zone_low <= price <= zone_high
        key = f"{stock['symbol']}|{side}|FIB"
        watch = self.fib_watch.get(key)
        if watch and not self._fib_watch_is_today(watch, _today_key()):
            self.fib_watch.pop(key, None)
            watch = None
        if in_zone and not watch:
            watch = {"seenAt": _now_label(), "date": _today_key(), "zoneLow": zone_low, "zoneHigh": zone_high}
            self.fib_watch[key] = watch
        if not in_zone and watch and self._price_invalidates_fib(side, price, day_low, day_high):
            self.fib_watch.pop(key, None)
            watch = None
        confirm = bool(watch) and self._candle_confirms(candle, side)
        entry, stop_loss, target = self._levels(side, price, day_low, day_high, candle)
        status = "Ready: Fib zone held and next M5 candle confirmed" if confirm else f"Waiting for 38.2-61.8% retracement ({_round_price(zone_low)}-{_round_price(zone_high)})"
        if watch and not confirm:
            status = f"Fib zone touched at {watch['seenAt']}; waiting for next M5 confirmation"
        return self._idea(
            stock,
            side,
            THESIS_FIB,
            "Price enters the 38.2-61.8% intraday retracement zone, then the next 5-minute candle confirms.",
            entry,
            stop_loss,
            target,
            confirm,
            status,
            candle,
            {"zoneLow": zone_low, "zoneHigh": zone_high},
        )

    @staticmethod
    def _signal_key(symbol: str, side: str, thesis: str) -> str:
        return f"{str(symbol or '').strip().upper()}|{side}|{thesis}"

    def _sync_signal_history(self, idea: dict[str, Any], now: float) -> None:
        key = self._signal_key(idea["symbol"], idea["side"], idea["thesis"])
        signal = self.signal_history.get(key)
        if idea.get("signalTradeReady"):
            if not signal or not signal.get("active"):
                self.signal_history[key] = {
                    "confirmedAt": now,
                    "confirmedAtLabel": _now_label(),
                    "date": _today_key(),
                    "active": True,
                }
            else:
                signal["lastSeenAt"] = now
                signal["active"] = True
            return
        if signal:
            signal["active"] = False
            signal["lastSeenAt"] = now

    def _combined_signal_match(self, symbol: str, side: str, now: float) -> dict[str, Any] | None:
        vwap = self.signal_history.get(self._signal_key(symbol, side, THESIS_VWAP)) or {}
        fib = self.signal_history.get(self._signal_key(symbol, side, THESIS_FIB)) or {}
        vwap_at = _to_float(vwap.get("confirmedAt"))
        fib_at = _to_float(fib.get("confirmedAt"))
        if vwap_at is None or fib_at is None:
            return None
        diff = abs(vwap_at - fib_at)
        latest = max(vwap_at, fib_at)
        if diff > COMBINED_CONFIRM_WINDOW_SECONDS or now - latest > COMBINED_CONFIRM_WINDOW_SECONDS:
            return None
        return {
            "vwapConfirmedAt": vwap.get("confirmedAtLabel") or time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(vwap_at)),
            "fibConfirmedAt": fib.get("confirmedAtLabel") or time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(fib_at)),
            "diffSeconds": round(diff, 2),
        }

    def _combined_idea(
        self,
        stock: dict[str, Any],
        side: str,
        vwap_idea: dict[str, Any] | None,
        fib_idea: dict[str, Any] | None,
        now: float,
    ) -> dict[str, Any] | None:
        price = _to_float(stock.get("current"))
        day_high = _to_float(stock.get("high"))
        day_low = _to_float(stock.get("low"))
        candle = self._latest_candle(stock["symbol"])
        if price is None or day_high is None or day_low is None or day_high <= day_low or not candle:
            return None
        match = self._combined_signal_match(stock["symbol"], side, now)
        entry, stop_loss, target = self._levels(side, price, day_low, day_high, candle)
        status = f"Waiting for VWAP and Fib confirmations within {COMBINED_CONFIRM_WINDOW_SECONDS:g} seconds"
        if match:
            status = (
                "Ready: VWAP and Fib confirmed within "
                f"{COMBINED_CONFIRM_WINDOW_SECONDS:g}s"
            )
        elif vwap_idea and vwap_idea.get("signalTradeReady"):
            status = f"VWAP confirmed; waiting for Fib within {COMBINED_CONFIRM_WINDOW_SECONDS:g} seconds"
        elif fib_idea and fib_idea.get("signalTradeReady"):
            status = f"Fib confirmed; waiting for VWAP within {COMBINED_CONFIRM_WINDOW_SECONDS:g} seconds"
        return self._idea(
            stock,
            side,
            THESIS_COMBINED,
            "Trade only when VWAP retest and Fib retracement confirmations occur within the configured window.",
            entry,
            stop_loss,
            target,
            bool(match),
            status,
            candle,
            {
                "combinedWindowSeconds": COMBINED_CONFIRM_WINDOW_SECONDS,
                "vwapConfirmedAt": match.get("vwapConfirmedAt") if match else None,
                "fibConfirmedAt": match.get("fibConfirmedAt") if match else None,
                "confirmDiffSeconds": match.get("diffSeconds") if match else None,
            },
            allocation=self._thesis_allocation(THESIS_COMBINED),
        )

    def _idea(
        self,
        stock: dict[str, Any],
        side: str,
        thesis: str,
        thesisDetail: str,
        entry: float,
        stop_loss: float,
        target: float,
        ready: bool,
        status: str,
        candle: dict[str, Any],
        extra: dict[str, Any] | None = None,
        allocation: float | None = None,
    ) -> dict[str, Any]:
        trade_allocation = allocation if allocation and allocation > 0 else self._thesis_allocation(thesis)
        quantity = max(1, int(trade_allocation // entry)) if entry > 0 else 0
        rr = _risk_reward(side, entry, stop_loss, target)
        loss_if_sl = abs(_trade_pnl(side, entry, stop_loss, quantity))
        profit_if_tp = max(0.0, _trade_pnl(side, entry, target, quantity))
        active_key = self._trade_key(stock["symbol"], thesis)
        thesis_enabled = self._thesis_enabled(thesis)
        rr_ok = rr is not None and rr > PAPER_MIN_RR
        stock_sl_count = self._daily_stock_sl_count(stock["symbol"])
        stock_sl_blocked = stock_sl_count >= DAILY_STOCK_SL_LIMIT
        if active_key in self.active_trades:
            idea_status = "Already active"
        elif ready and not thesis_enabled:
            idea_status = "Signal ready; thesis disabled"
        elif stock_sl_blocked:
            idea_status = f"Blocked: {stock_sl_count} SL hit today for {stock['symbol']}"
        elif not rr_ok:
            idea_status = f"Blocked: RR must be > {PAPER_MIN_RR:g}"
        else:
            idea_status = status
        idea = {
            "symbol": stock["symbol"],
            "sector": stock.get("sector") or "-",
            "side": side,
            "thesis": thesis,
            "thesisDetail": thesisDetail,
            "entry": _round_price(entry),
            "stopLoss": _round_price(stop_loss),
            "target": _round_price(target),
            "currentPrice": _round_price(entry),
            "rr": round(rr, 2) if rr is not None else None,
            "lossIfSl": _round_price(loss_if_sl),
            "profitIfTp": _round_price(profit_if_tp),
            "allocation": trade_allocation,
            "quantity": quantity,
            "confirmed": bool(ready),
            "thesisEnabled": thesis_enabled,
            "signalTradeReady": bool(ready and rr_ok and not stock_sl_blocked and quantity > 0),
            "ready": bool(ready and thesis_enabled and rr_ok and not stock_sl_blocked and quantity > 0 and active_key not in self.active_trades),
            "status": idea_status,
            "minRr": PAPER_MIN_RR,
            "rrAllowed": rr_ok,
            "dailyStockSlCount": stock_sl_count,
            "dailyStockSlLimit": DAILY_STOCK_SL_LIMIT,
            "m5": {
                "open": _round_price(candle["open"]),
                "high": _round_price(candle["high"]),
                "low": _round_price(candle["low"]),
                "close": _round_price(candle["close"]),
                "ticks": candle["ticks"],
                "startedAt": candle["startedAt"],
            },
        }
        if extra:
            idea.update({key: _round_price(value) if isinstance(value, float) else value for key, value in extra.items()})
        return idea

    @staticmethod
    def _candle_confirms(candle: dict[str, Any], side: str) -> bool:
        if candle.get("ticks", 0) < 2:
            return False
        if side == "BUY":
            return candle["close"] > candle["open"]
        return candle["close"] < candle["open"]

    @staticmethod
    def _levels(side: str, price: float, day_low: float, day_high: float, candle: dict[str, Any]) -> tuple[float, float, float]:
        buffer = max(price * 0.001, 0.05)
        if side == "BUY":
            return price, candle["low"] - buffer, day_high
        return price, candle["high"] + buffer, day_low

    @staticmethod
    def _fib_zone(side: str, day_low: float, day_high: float) -> tuple[float, float]:
        span = day_high - day_low
        if side == "BUY":
            lower = day_high - (span * 0.618)
            upper = day_high - (span * 0.382)
        else:
            lower = day_low + (span * 0.382)
            upper = day_low + (span * 0.618)
        return min(lower, upper), max(lower, upper)

    @staticmethod
    def _price_invalidates_fib(side: str, price: float, day_low: float, day_high: float) -> bool:
        return price < day_low if side == "BUY" else price > day_high

    def _activate_ready_ideas(self, ideas: list[dict[str, Any]], now: float | None = None) -> None:
        for idea in ideas:
            if not idea.get("ready"):
                continue
            if not self._entries_allowed(now):
                idea["ready"] = False
                idea["status"] = f"Ready but new entries stopped after {PAPER_ENTRY_CUTOFF_HOUR:02d}:{PAPER_ENTRY_CUTOFF_MINUTE:02d}"
                continue
            allocation = _to_float(idea.get("allocation")) or self._thesis_allocation(str(idea.get("thesis") or ""))
            if self.snapshot()["availableCapital"] < allocation:
                idea["ready"] = False
                idea["status"] = "Ready but capital is fully allocated"
                continue
            trade = self._trade_from_idea(idea)
            self.active_trades[trade["key"]] = trade
            idea["status"] = "Trade placed"
            idea["ready"] = False

    def active_mark_targets(self) -> dict[str, str]:
        return {
            str(trade.get("symbol") or "").strip().upper(): str(trade.get("sector") or "")
            for trade in self.active_trades.values()
            if str(trade.get("symbol") or "").strip()
        }

    def mark_stream_prices(self, ticks: list[dict[str, Any]]) -> dict[str, Any]:
        by_symbol = {
            str(tick.get("symbol") or "").strip().upper(): tick
            for tick in ticks
            if str(tick.get("symbol") or "").strip()
        }
        if not by_symbol:
            return self.snapshot()
        for key, trade in list(self.active_trades.items()):
            tick = by_symbol.get(str(trade.get("symbol") or "").strip().upper())
            if not tick:
                continue
            price = _first_float(tick.get("current"), tick.get("ltp"), tick.get("lastPrice"))
            if price is None:
                continue
            self._mark_trade_price(key, trade, price, tick)
        self._persist()
        return self.snapshot()

    def _trade_from_idea(self, idea: dict[str, Any]) -> dict[str, Any]:
        trade_id = f"PT{self.next_trade_id:04d}"
        self.next_trade_id += 1
        entry_time = _now_label()
        return {
            "id": trade_id,
            "key": self._trade_key(idea["symbol"], idea["thesis"]),
            "symbol": idea["symbol"],
            "sector": idea["sector"],
            "side": idea["side"],
            "thesis": idea["thesis"],
            "entry": idea["entry"],
            "stopLoss": idea["stopLoss"],
            "target": idea["target"],
            "quantity": idea["quantity"],
            "allocation": idea.get("allocation") or self._thesis_allocation(idea["thesis"]),
            "currentPrice": idea["currentPrice"],
            "rr": idea["rr"],
            "lossIfSl": idea["lossIfSl"],
            "profitIfTp": idea["profitIfTp"],
            "unrealizedPnl": 0.0,
            "entryTime": entry_time,
            "openedAt": entry_time,
            "status": "ACTIVE",
        }

    @staticmethod
    def _trade_key(symbol: str, thesis: str) -> str:
        return f"{symbol}|{thesis}"

    def _mark_active_trades(self, stocks: list[dict[str, Any]]) -> None:
        by_symbol = {stock["symbol"]: stock for stock in stocks}
        for key, trade in list(self.active_trades.items()):
            stock = by_symbol.get(trade["symbol"])
            if not stock:
                continue
            price = _to_float(stock.get("current"))
            if price is None:
                continue
            self._mark_trade_price(key, trade, price)

    def _mark_trade_price(
        self,
        key: str,
        trade: dict[str, Any],
        price: float,
        tick: dict[str, Any] | None = None,
    ) -> None:
        entry = _to_float(trade.get("entry"))
        stop_loss = _to_float(trade.get("stopLoss"))
        target = _to_float(trade.get("target"))
        if entry is None or stop_loss is None or target is None:
            return
        trade["currentPrice"] = _round_price(price)
        trade["unrealizedPnl"] = _round_price(_trade_pnl(trade["side"], entry, price, trade["quantity"]))
        r_multiple = _trade_r_multiple(trade["side"], entry, stop_loss, price)
        trade["currentRr"] = round(r_multiple, 2) if r_multiple is not None else None
        if tick:
            trade["lastPriceSource"] = tick.get("dataSource") or "Upstox websocket"
            trade["lastTickAt"] = tick.get("tickTime") or _now_label()
            trade["websocketInstrumentKey"] = tick.get("instrumentKey")
        exit_reason = None
        exit_price = None
        if trade["side"] == "BUY":
            if price <= stop_loss:
                exit_reason, exit_price = "SL", stop_loss
            elif price >= target:
                exit_reason, exit_price = "TP", target
        else:
            if price >= stop_loss:
                exit_reason, exit_price = "SL", stop_loss
            elif price <= target:
                exit_reason, exit_price = "TP", target
        if exit_reason:
            self._close_trade(key, trade, exit_reason, exit_price)

    def close_trade_by_id(self, trade_id: str) -> dict[str, Any]:
        requested = str(trade_id or "").strip().upper()
        for key, trade in list(self.active_trades.items()):
            if str(trade.get("id") or "").upper() != requested:
                continue
            exit_price = _to_float(trade.get("currentPrice")) or _to_float(trade.get("entry"))
            if exit_price is None:
                return {"ok": False, "error": f"No current price available for {requested}."}
            closed = self._close_trade(key, trade, "MANUAL", exit_price)
            self._persist()
            return {"ok": True, "trade": closed}
        return {"ok": False, "error": f"Active trade {requested or '-'} was not found."}

    def _close_trade(self, key: str, trade: dict[str, Any], exit_reason: str, exit_price: float) -> dict[str, Any]:
        pnl = _trade_pnl(trade["side"], trade["entry"], exit_price, trade["quantity"])
        self.realized_pnl += pnl
        exit_time = _now_label()
        closed = {
            **trade,
            "exitReason": exit_reason,
            "exitPrice": _round_price(exit_price),
            "realizedPnl": _round_price(pnl),
            "entryTime": trade.get("entryTime") or trade.get("openedAt") or "-",
            "closedAt": exit_time,
            "exitTime": exit_time,
            "status": exit_reason,
        }
        self.closed_trades.append(closed)
        self.active_trades.pop(key, None)
        return closed


class NSEClient:
    def __init__(self) -> None:
        self.cookies = cookiejar.CookieJar()
        self.opener = request.build_opener(request.HTTPCookieProcessor(self.cookies))
        self.context = ssl.create_default_context()
        self.last_cookie_refresh = 0.0

    def fetch_all_indices(self) -> dict[str, Any]:
        return self._fetch_with_cookie_retry(NSE_ALL_INDICES_API)

    def fetch_sector_stocks(self, index_symbol: str) -> dict[str, Any]:
        encoded = parse.quote(index_symbol, safe="")
        return self._fetch_with_cookie_retry(
            f"{NSE_STOCK_INDICES_API}&symbol={encoded}",
            referer=NSE_LIVE_EQUITY_URL,
            warm_url=NSE_LIVE_EQUITY_URL,
        )

    def fetch_quote_equity(self, symbol: str) -> dict[str, Any]:
        encoded = parse.quote(symbol, safe="")
        return self._fetch_with_cookie_retry(f"{NSE_QUOTE_EQUITY_API}?symbol={encoded}")

    def fetch_market_status(self) -> dict[str, Any]:
        return self._fetch_with_cookie_retry(NSE_MARKET_STATUS_API)

    def fetch_trading_holidays(self) -> dict[str, Any]:
        return self._fetch_with_cookie_retry(
            NSE_HOLIDAY_API,
            referer=NSE_HOME,
            warm_url=NSE_HOME,
        )

    def _fetch_with_cookie_retry(
        self,
        url: str,
        referer: str = NSE_HEATMAP_URL,
        warm_url: str = NSE_HEATMAP_URL,
    ) -> dict[str, Any]:
        if time.time() - self.last_cookie_refresh > 600 or not list(self.cookies):
            self._warm_cookies(warm_url=warm_url)
        try:
            return self._get_json(url, referer=referer)
        except error.HTTPError as exc:
            if exc.code in {401, 403}:
                self._warm_cookies(force=True, warm_url=warm_url)
                return self._get_json(url, referer=referer)
            raise

    def _warm_cookies(self, force: bool = False, warm_url: str = NSE_HEATMAP_URL) -> None:
        if not force and time.time() - self.last_cookie_refresh < 60 and list(self.cookies):
            return
        req = request.Request(warm_url, headers=self._headers(NSE_HOME))
        with self.opener.open(req, timeout=15) as response:
            response.read(2048)
        self.last_cookie_refresh = time.time()

    def _get_json(self, url: str, referer: str = NSE_HEATMAP_URL) -> dict[str, Any]:
        req = request.Request(url, headers=self._headers(referer))
        with self.opener.open(req, timeout=15) as response:
            payload = response.read()
        return json.loads(payload.decode("utf-8"))

    @staticmethod
    def _headers(referer: str) -> dict[str, str]:
        return {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            "Accept": "application/json,text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": referer,
            "Connection": "keep-alive",
        }


class UpstoxInstrumentResolver:
    def __init__(self, token: str) -> None:
        self.token = token
        self.cache_path = UPSTOX_INSTRUMENT_CACHE_PATH
        self.lock = threading.RLock()
        self.cache = self._load_cache()
        self.cache.update(self._override_cache())
        self.last_error: str | None = None

    def resolve(self, symbols: list[str]) -> dict[str, str]:
        resolved: dict[str, str] = {}
        missing = []
        with self.lock:
            for symbol in self._clean_symbols(symbols):
                cached = self.cache.get(symbol)
                instrument_key = str(cached.get("instrument_key") or "") if isinstance(cached, dict) else ""
                if instrument_key:
                    resolved[symbol] = instrument_key
                else:
                    missing.append(symbol)

        changed = False
        for symbol in missing:
            instrument = self._search_symbol(symbol)
            if not instrument:
                continue
            instrument_key = str(instrument.get("instrument_key") or "")
            if not instrument_key:
                continue
            resolved[symbol] = instrument_key
            with self.lock:
                self.cache[symbol] = {
                    "instrument_key": instrument_key,
                    "trading_symbol": instrument.get("trading_symbol") or symbol,
                    "name": instrument.get("name") or instrument.get("short_name") or "",
                    "resolvedAt": _now_label(),
                }
                changed = True
        if changed:
            self._save_cache()
        return resolved

    def _search_symbol(self, symbol: str) -> dict[str, Any] | None:
        params = parse.urlencode(
            {
                "query": symbol,
                "exchanges": "NSE",
                "segments": "EQ",
                "instrument_types": "EQ",
                "page_number": "1",
                "records": "10",
            }
        )
        req = request.Request(
            f"{UPSTOX_API_BASE_URL}/instruments/search?{params}",
            headers=self._headers(),
        )
        try:
            with request.urlopen(req, timeout=12) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001 - NSE polling should continue when Upstox lookup fails
            self.last_error = f"{symbol}: {exc}"
            return None

        rows = payload.get("data") if isinstance(payload, dict) else []
        if not isinstance(rows, list):
            self.last_error = f"{symbol}: invalid Upstox instrument response"
            return None
        symbol_upper = symbol.upper()
        exact = [
            row for row in rows
            if isinstance(row, dict)
            and str(row.get("segment") or "").upper() == "NSE_EQ"
            and str(row.get("instrument_type") or "").upper() == "EQ"
            and str(row.get("trading_symbol") or "").upper() == symbol_upper
        ]
        if exact:
            self.last_error = None
            return exact[0]
        fallback = [
            row for row in rows
            if isinstance(row, dict)
            and str(row.get("segment") or "").upper() == "NSE_EQ"
            and str(row.get("instrument_key") or "").startswith("NSE_EQ|")
        ]
        if fallback:
            self.last_error = None
            return fallback[0]
        self.last_error = f"{symbol}: no NSE_EQ instrument found"
        return None

    def _load_cache(self) -> dict[str, dict[str, Any]]:
        try:
            payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict):
            return {}
        return {
            str(symbol).upper(): data
            for symbol, data in payload.items()
            if isinstance(data, dict)
        }

    def _save_cache(self) -> None:
        with self.lock:
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.write_text(json.dumps(self.cache, indent=2, sort_keys=True), encoding="utf-8")
            except OSError as exc:
                self.last_error = f"Could not save Upstox instrument cache: {exc}"

    @staticmethod
    def _override_cache() -> dict[str, dict[str, Any]]:
        overrides = {}
        for part in UPSTOX_INSTRUMENT_OVERRIDES.replace(",", ";").split(";"):
            if "=" not in part:
                continue
            symbol, instrument_key = part.split("=", 1)
            clean_symbol = symbol.strip().upper()
            clean_key = instrument_key.strip()
            if clean_symbol and clean_key:
                overrides[clean_symbol] = {
                    "instrument_key": clean_key,
                    "trading_symbol": clean_symbol,
                    "name": "manual override",
                    "resolvedAt": _now_label(),
                }
        return overrides

    @staticmethod
    def _clean_symbols(symbols: list[str]) -> list[str]:
        return sorted({str(symbol or "").strip().upper() for symbol in symbols if str(symbol or "").strip()})

    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
        }


class UpstoxPriceStreamer:
    def __init__(self, on_prices) -> None:
        self.on_prices = on_prices
        self.enabled = UPSTOX_WEBSOCKET_ENABLED
        self.token = UPSTOX_ACCESS_TOKEN
        self.mode = UPSTOX_MARKET_FEED_MODE or "ltpc"
        self.resolver = UpstoxInstrumentResolver(self.token) if self.token else None
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.streamer = None
        self.connected = False
        self.desired_keys: set[str] = set()
        self.subscribed_keys: set[str] = set()
        self.key_to_symbol: dict[str, str] = {}
        self.symbol_to_key: dict[str, str] = {}
        self.latest_ticks: dict[str, dict[str, Any]] = {}
        self.last_tick_at: str | None = None
        self.last_error: str | None = None
        self.last_subscription_at: str | None = None
        self.resolved_count = 0
        self.reconnect_delay_seconds = max(1, UPSTOX_RECONNECT_SECONDS)

    def update_targets(self, targets: dict[str, str] | list[str]) -> None:
        if not self.enabled:
            return
        symbols = self._symbols_from_targets(targets)
        if not symbols:
            self.stop(disconnect=True, clear_targets=True)
            return
        if not self.token or not self.resolver:
            with self.lock:
                self.last_error = "Upstox websocket enabled, but UPSTOX_ACCESS_TOKEN or UPSTOX_ANALYTICS_TOKEN is missing."
            return
        resolved = self.resolver.resolve(symbols)
        key_to_symbol = {instrument_key: symbol for symbol, instrument_key in resolved.items()}
        with self.lock:
            self.symbol_to_key = dict(resolved)
            self.key_to_symbol = key_to_symbol
            self.desired_keys = set(key_to_symbol)
            self.resolved_count = len(resolved)
            if not resolved:
                self.last_error = self.resolver.last_error or "No Upstox instrument keys resolved."
        if not resolved:
            return
        self.start()
        self._sync_subscription()

    def start(self) -> None:
        if not self.enabled:
            return
        with self.lock:
            self.stop_event.clear()
            if self.thread and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self._run, name="upstox-price-streamer", daemon=True)
            self.thread.start()

    def stop(self, disconnect: bool = True, clear_targets: bool = False) -> None:
        self.stop_event.set()
        with self.lock:
            stream = self.streamer
            if clear_targets:
                self.desired_keys = set()
                self.symbol_to_key = {}
                self.key_to_symbol = {}
                self.subscribed_keys = set()
        if disconnect and stream:
            self._call_streamer(stream, "disconnect")

    def status(self) -> dict[str, Any]:
        with self.lock:
            latest = sorted(self.latest_ticks.values(), key=lambda tick: str(tick.get("tickTime") or ""), reverse=True)[:8]
            return {
                "provider": "upstox_websocket",
                "enabled": self.enabled,
                "mode": self.mode,
                "connected": self.connected,
                "subscribedSymbols": len(self.symbol_to_key),
                "subscribedKeys": len(self.subscribed_keys),
                "desiredKeys": len(self.desired_keys),
                "resolvedSymbols": self.resolved_count,
                "lastSubscriptionAt": self.last_subscription_at,
                "lastTickAt": self.last_tick_at,
                "lastError": self.last_error or (self.resolver.last_error if self.resolver else None),
                "latestTicks": latest,
                "cachePath": str(UPSTOX_INSTRUMENT_CACHE_PATH),
            }

    def _run(self) -> None:
        try:
            import upstox_client  # type: ignore[import-not-found]
        except Exception as exc:  # noqa: BLE001 - optional dependency
            with self.lock:
                self.last_error = f"Install upstox-python-sdk to enable websocket streaming: {exc}"
            return

        while not self.stop_event.is_set():
            try:
                configuration = upstox_client.Configuration()
                configuration.access_token = self.token
                stream = upstox_client.MarketDataStreamerV3(upstox_client.ApiClient(configuration))
                stream.on("open", self._on_open)
                stream.on("message", self._on_message)
                stream.on("error", self._on_error)
                stream.on("close", self._on_close)
                self._call_streamer(stream, "auto_reconnect", False)
                with self.lock:
                    self.streamer = stream
                    self.connected = False
                    self.last_error = None
                stream.connect()
                if not self.stop_event.wait(self.reconnect_delay_seconds):
                    self.reconnect_delay_seconds = min(self.reconnect_delay_seconds * 2, 300)
            except Exception as exc:  # noqa: BLE001 - keep NSE polling alive if websocket drops
                with self.lock:
                    self.connected = False
                    self.streamer = None
                    self.subscribed_keys = set()
                    self.last_error = f"Upstox websocket stopped: {exc}"
                if self.stop_event.wait(self.reconnect_delay_seconds):
                    break
                self.reconnect_delay_seconds = min(self.reconnect_delay_seconds * 2, 300)

    def _on_open(self, *args) -> None:
        with self.lock:
            self.connected = True
            self.last_error = None
            self.reconnect_delay_seconds = max(1, UPSTOX_RECONNECT_SECONDS)
        self._sync_subscription()

    def _on_close(self, *args) -> None:
        with self.lock:
            self.connected = False
            self.subscribed_keys = set()

    def _on_error(self, *args) -> None:
        message = args[-1] if args else "unknown websocket error"
        with self.lock:
            self.last_error = str(message)

    def _on_message(self, *args) -> None:
        message = args[-1] if args else None
        ticks = self._ticks_from_message(message)
        if not ticks:
            return
        with self.lock:
            for tick in ticks:
                self.latest_ticks[tick["symbol"]] = tick
            self.last_tick_at = _now_label()
        self.on_prices(ticks)

    def _sync_subscription(self) -> None:
        with self.lock:
            stream = self.streamer
            if not self.connected or not stream:
                return
            desired = set(self.desired_keys)
            subscribed = set(self.subscribed_keys)
        to_subscribe = sorted(desired - subscribed)
        to_unsubscribe = sorted(subscribed - desired)
        try:
            if to_subscribe:
                self._call_streamer(stream, "subscribe", to_subscribe, self.mode)
            if to_unsubscribe:
                self._call_streamer(stream, "unsubscribe", to_unsubscribe)
            if to_subscribe or to_unsubscribe:
                with self.lock:
                    self.subscribed_keys = desired
                    self.last_subscription_at = _now_label()
                    self.last_error = None
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                self.last_error = f"Upstox subscription update failed: {exc}"

    @staticmethod
    def _call_streamer(stream, method_name: str, *args):
        method = getattr(stream, method_name, None)
        if method is None and "_" in method_name:
            parts = method_name.split("_")
            method = getattr(stream, parts[0] + "".join(part.title() for part in parts[1:]), None)
        if method is None:
            return None
        return method(*args)

    def _ticks_from_message(self, message: Any) -> list[dict[str, Any]]:
        if isinstance(message, bytes):
            with self.lock:
                self.last_error = "Upstox SDK returned raw protobuf bytes; decoded messages are required."
            return []
        if isinstance(message, str):
            try:
                message = json.loads(message)
            except json.JSONDecodeError:
                return []
        if not isinstance(message, dict):
            return []
        feeds = message.get("feeds")
        if not isinstance(feeds, dict):
            return []
        ticks = []
        with self.lock:
            key_to_symbol = dict(self.key_to_symbol)
        for instrument_key, feed in feeds.items():
            key = str(instrument_key or "")
            symbol = key_to_symbol.get(key)
            if not symbol:
                continue
            price = self._extract_ltp(feed)
            if price is None:
                continue
            ticks.append(
                {
                    "symbol": symbol,
                    "current": price,
                    "tickTime": _now_label(),
                    "instrumentKey": key,
                    "dataSource": "Upstox MarketDataStreamerV3",
                    "priceIsMock": False,
                }
            )
        return ticks

    def _extract_ltp(self, value: Any) -> float | None:
        if not isinstance(value, dict):
            return None
        ltpc = value.get("ltpc")
        if isinstance(ltpc, dict):
            price = _first_float(ltpc.get("ltp"), ltpc.get("last_price"), ltpc.get("lastPrice"))
            if price is not None:
                return price
        for child in value.values():
            if isinstance(child, dict):
                price = self._extract_ltp(child)
                if price is not None:
                    return price
        return None

    @staticmethod
    def _symbols_from_targets(targets: dict[str, str] | list[str]) -> list[str]:
        if isinstance(targets, dict):
            values = targets.keys()
        else:
            values = targets
        return sorted({str(symbol or "").strip().upper() for symbol in values if str(symbol or "").strip()})


@dataclass
class FeedState:
    running: bool = False
    started_at: str | None = None
    last_fetch_started_at: str | None = None
    last_success_at: str | None = None
    last_error: str | None = None
    source_url: str = NSE_HEATMAP_URL
    api_url: str = NSE_ALL_INDICES_API
    stock_api_url: str = NSE_STOCK_INDICES_API
    market_status_api_url: str = NSE_MARKET_STATUS_API
    holiday_api_url: str = NSE_HOLIDAY_API
    poll_seconds: int = POLL_SECONDS
    fetch_count: int = 0
    sector_rows: list[dict[str, Any]] = field(default_factory=list)
    sector_stock_groups: list[dict[str, Any]] = field(default_factory=list)
    paper_trading: dict[str, Any] = field(default_factory=dict)
    max_gainer: dict[str, Any] | None = None
    max_loser: dict[str, Any] | None = None
    market_status: dict[str, Any] = field(default_factory=dict)
    market_clock: dict[str, Any] = field(default_factory=dict)
    snapshot_time: str | None = None
    raw_count: int = 0
    price_streaming: dict[str, Any] = field(default_factory=dict)


class NSEStreamer:
    def __init__(self) -> None:
        self.client = NSEClient()
        self.paper_engine = PaperTradingEngine()
        self.price_streamer = UpstoxPriceStreamer(self._handle_stream_prices)
        self.state = FeedState()
        self.state.paper_trading = self.paper_engine.snapshot()
        self.state.price_streaming = self.price_streamer.status()
        self.lock = threading.RLock()
        self.paper_lock = threading.RLock()
        self.holiday_cache: dict[int, dict[str, str]] = {}
        self.holiday_loaded_at = 0.0
        self.holiday_error: str | None = None
        self.market_status_cache: dict[str, Any] = {}
        self.market_status_loaded_at = 0.0
        self.market_status_error: str | None = None
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None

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
        self.price_streamer.stop()
        return was_running

    def refresh_once(self) -> dict[str, Any]:
        self._fetch_and_store(force=True)
        return self.status()

    def close_paper_trade(self, trade_id: str) -> dict[str, Any]:
        with self.paper_lock:
            result = self.paper_engine.close_trade_by_id(trade_id)
            paper_trading = self.paper_engine.snapshot()
            active_targets = self.paper_engine.active_mark_targets()
        with self.lock:
            self.state.paper_trading = paper_trading
            status = self.status()
        if (self.state.market_clock or {}).get("shouldStream", False):
            self.price_streamer.update_targets(active_targets)
        else:
            self.price_streamer.update_targets({})
        return {**result, "status": status}

    def paper_report(self, date_key: str | None = None) -> dict[str, Any]:
        with self.paper_lock:
            return self.paper_engine.daily_report(date_key)

    def status(self) -> dict[str, Any]:
        with self.lock:
            clock = self.state.market_clock or {}
            data = {
                **self.state.__dict__,
                "streaming_label": "On" if self.state.running and clock.get("shouldStream", True) else "Scheduled" if self.state.running else "Off",
                "price_streaming": self.price_streamer.status(),
                "sector_selection_rule": self._sector_selection_rule(),
            }
        return data

    def _handle_stream_prices(self, ticks: list[dict[str, Any]]) -> None:
        if not ticks:
            return
        with self.paper_lock:
            paper_trading = self.paper_engine.mark_stream_prices(ticks)
            active_targets = self.paper_engine.active_mark_targets()
        with self.lock:
            self._overlay_stream_prices_locked(ticks)
            self.state.paper_trading = paper_trading
            self.state.price_streaming = self.price_streamer.status()
        if (self.state.market_clock or {}).get("shouldStream", False):
            self.price_streamer.update_targets(active_targets)
        else:
            self.price_streamer.update_targets({})

    def _refresh_price_stream_targets(self) -> None:
        if not UPSTOX_WEBSOCKET_ENABLED:
            return
        with self.paper_lock:
            active_targets = self.paper_engine.active_mark_targets()
        self.price_streamer.update_targets(active_targets)

    def _overlay_stream_prices_locked(self, ticks: list[dict[str, Any]]) -> None:
        by_symbol = {str(tick.get("symbol") or "").strip().upper(): tick for tick in ticks}
        if not by_symbol:
            return
        for group in self.state.sector_stock_groups:
            for stock in group.get("stocks") or []:
                symbol = str(stock.get("symbol") or "").strip().upper()
                tick = by_symbol.get(symbol)
                if not tick:
                    continue
                price = _to_float(tick.get("current"))
                if price is None:
                    continue
                stock["current"] = _round_price(price)
                stock["websocketLastTick"] = tick.get("tickTime")
                stock["websocketInstrumentKey"] = tick.get("instrumentKey")
                stock["dataSource"] = tick.get("dataSource") or stock.get("dataSource")

    def _run(self) -> None:
        while not self.stop_event.is_set():
            clock = self._market_clock()
            self._set_market_clock(clock)
            if clock["shouldStream"]:
                self._fetch_and_store(market_clock=clock)
                wait_seconds = POLL_SECONDS
            else:
                self.price_streamer.update_targets({})
                wait_seconds = max(POLL_SECONDS, min(IDLE_POLL_SECONDS, int(clock.get("secondsToNextOpen") or IDLE_POLL_SECONDS)))
            self.stop_event.wait(wait_seconds)

    def _fetch_and_store(self, market_clock: dict[str, Any] | None = None, force: bool = False) -> None:
        market_clock = market_clock or self._market_clock(force=force)
        if not force and not market_clock.get("shouldStream", False):
            self._set_market_clock(market_clock)
            self.price_streamer.update_targets({})
            return
        with self.lock:
            self.state.last_fetch_started_at = _now_label()
            self.state.market_clock = market_clock
        try:
            payload = self.client.fetch_all_indices()
            parsed = self._parse_payload(payload)
            stock_groups = self._fetch_sector_stock_groups(parsed["sector_rows"])
            with self.paper_lock:
                paper_trading = self.paper_engine.update(stock_groups, market_open=bool(market_clock.get("shouldStream")))
                active_targets = self.paper_engine.active_mark_targets()
                fallback_ticks = self._fetch_active_trade_quote_ticks(active_targets, stock_groups)
                if fallback_ticks:
                    paper_trading = self.paper_engine.mark_stream_prices(fallback_ticks)
                    active_targets = self.paper_engine.active_mark_targets()
            if market_clock.get("shouldStream"):
                self.price_streamer.update_targets(active_targets)
            else:
                self.price_streamer.update_targets({})
            with self.lock:
                self.state.last_error = None
                self.state.last_success_at = _now_label()
                self.state.fetch_count += 1
                self.state.sector_rows = parsed["sector_rows"]
                self.state.sector_stock_groups = stock_groups
                self.state.paper_trading = paper_trading
                self.state.max_gainer = parsed["max_gainer"]
                self.state.max_loser = parsed["max_loser"]
                self.state.market_status = self.market_status_cache or parsed["market_status"]
                self.state.market_clock = market_clock
                self.state.snapshot_time = parsed["snapshot_time"]
                self.state.raw_count = parsed["raw_count"]
                self.state.price_streaming = self.price_streamer.status()
        except Exception as exc:  # noqa: BLE001 - surface the feed problem to the UI
            with self.lock:
                self.state.last_error = str(exc)
                self.state.market_clock = market_clock

    def _fetch_active_trade_quote_ticks(
        self,
        active_targets: dict[str, str],
        stock_groups: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        selected_symbols = {
            str(stock.get("symbol") or "").strip().upper()
            for group in stock_groups
            for stock in group.get("stocks") or []
            if str(stock.get("symbol") or "").strip()
        }
        missing_symbols = sorted(
            symbol
            for symbol in active_targets
            if symbol and symbol not in selected_symbols
        )
        ticks = []
        for symbol in missing_symbols:
            try:
                quote = self.client.fetch_quote_equity(symbol)
            except Exception:
                continue
            row = _stock_row({"symbol": symbol}, active_targets.get(symbol) or "", "", quote)
            price = _to_float(row.get("current"))
            if price is None:
                continue
            ticks.append(
                {
                    "symbol": symbol,
                    "current": price,
                    "tickTime": _now_label(),
                    "instrumentKey": None,
                    "dataSource": "NSE quote-equity fallback",
                    "priceIsMock": False,
                }
            )
        return ticks

    def _set_market_clock(self, clock: dict[str, Any]) -> None:
        with self.paper_lock:
            paper_trading = self.paper_engine.snapshot()
        with self.lock:
            self.state.market_clock = clock
            self.state.market_status = self.market_status_cache
            self.state.paper_trading = paper_trading
            self.state.price_streaming = self.price_streamer.status()

    def _market_clock(self, force: bool = False) -> dict[str, Any]:
        today = dt.datetime.now().date()
        now = dt.datetime.now()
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

    @staticmethod
    def _sector_selection_rule() -> dict[str, Any]:
        return {
            "sectorPickCount": SECTOR_PICK_COUNT,
            "stocksPerSector": STOCKS_PER_SECTOR,
            "minRrExclusive": PAPER_MIN_RR,
            "dailyStockSlLimit": DAILY_STOCK_SL_LIMIT,
            "label": (
                f"NSE Top {SECTOR_PICK_COUNT} / Bottom {SECTOR_PICK_COUNT}; "
                f"{STOCKS_PER_SECTOR} stocks each; RR > {PAPER_MIN_RR:g}; "
                f"max {DAILY_STOCK_SL_LIMIT} SL per stock/day"
            ),
        }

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

        groups = []
        for sector, direction in selections:
            groups.append(self._fetch_sector_stock_group(sector, direction))
        return groups

    def _fetch_sector_stock_group(self, sector: dict[str, Any], direction: str) -> dict[str, Any]:
        sector_symbol = sector["symbol"]
        group = {
            "sector": sector_symbol,
            "sectorPercentChange": sector.get("percentChange"),
            "direction": direction,
            "stocks": [],
            "error": None,
        }
        try:
            payload = self.client.fetch_sector_stocks(sector_symbol)
            stocks = self._parse_sector_stocks(payload, sector_symbol, direction)
            enriched = []
            for stock in stocks[:STOCKS_PER_SECTOR]:
                if stock["vwap"] is not None:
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
        max_gainer = sector_rows[0] if sector_rows else None
        max_loser = sector_rows[-1] if sector_rows else None
        market_status = payload.get("marketStatus") or payload.get("marketState") or {}
        snapshot_time = (
            payload.get("timestamp")
            or payload.get("time")
            or next((item.get("lastUpdateTime") for item in rows if isinstance(item, dict) and item.get("lastUpdateTime")), None)
        )
        return {
            "sector_rows": sector_rows,
            "max_gainer": max_gainer,
            "max_loser": max_loser,
            "market_status": market_status,
            "snapshot_time": snapshot_time,
            "raw_count": len(rows),
        }


streamer = NSEStreamer()


class DashboardHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class AppHandler(BaseHTTPRequestHandler):
    server_version = "NSEHeatmapDashboard/0.1"

    def log_message(self, format: str, *args):  # noqa: A002
        return

    def do_GET(self):  # noqa: N802
        if self.path == "/" or self.path.startswith("/?"):
            self._serve_static("index.html", "text/html; charset=utf-8")
        elif self.path.startswith("/static/"):
            name = self.path.replace("/static/", "", 1).split("?", 1)[0]
            content_type = "text/css; charset=utf-8" if name.endswith(".css") else "application/javascript; charset=utf-8"
            self._serve_static(name, content_type)
        elif self.path == "/api/status":
            self._json(streamer.status())
        elif self.path.startswith("/api/paper-pnl"):
            query = parse.parse_qs(parse.urlsplit(self.path).query)
            date_key = (query.get("date") or [""])[0]
            self._json({"ok": True, "dailyReport": streamer.paper_report(date_key)})
        else:
            self._not_found()

    def do_POST(self):  # noqa: N802
        if self.path == "/api/start":
            started = streamer.start()
            self._json({"ok": True, "started": started, "status": streamer.status()})
        elif self.path == "/api/stop":
            stopped = streamer.stop()
            self._json({"ok": True, "stopped": stopped, "status": streamer.status()})
        elif self.path == "/api/refresh":
            self._json({"ok": True, "status": streamer.refresh_once()})
        elif self.path == "/api/paper-trades/close":
            payload = self._read_json()
            result = streamer.close_paper_trade(str(payload.get("trade_id") or payload.get("id") or ""))
            self._json(result, 200 if result.get("ok") else 400)
        else:
            self._not_found()

    def _serve_static(self, name: str, content_type: str) -> None:
        path = (STATIC_ROOT / name).resolve()
        if not str(path).startswith(str(STATIC_ROOT.resolve())) or not path.exists():
            self._not_found()
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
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


def main() -> None:
    host = "127.0.0.1"
    port = 8775
    streamer.start()
    server = DashboardHTTPServer((host, port), AppHandler)
    url = f"http://{host}:{port}"
    print(f"NSE Heatmap Dashboard: {url}")
    print(f"Source: {NSE_HEATMAP_URL}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCtrl+C received. Shutting down NSE Heatmap Dashboard...")
    finally:
        streamer.stop()
        server.server_close()
        print("NSE Heatmap Dashboard stopped.")
