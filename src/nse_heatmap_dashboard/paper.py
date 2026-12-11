"""Paper trading engine — "Flow bias + level trigger" (intraday only).

Educational simulator, not a broker: no real orders, ever. It reads the same
flow snapshot the dashboard strip uses, applies the documented strategy rules
(flow confluence = bias, VWAP zone = trigger), and tracks fills at *available*
prices — a stop/target touched between polls fills at the seen LTP (minus
adverse slippage), never at the exact SL/TP price.

Light by design (Render free tier, 512 MB): no candle store, no tick buffer,
one flow-snapshot fetch per minute max, one tiny JSON file for persistence,
API payloads capped (last 50 closed trades, last 30 days, last 300 equity
points). Stdlib only.
"""

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib import request as urlrequest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))
IST = timezone(timedelta(hours=5, minutes=30))


def _env_float(name, default):
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_int(name, default):
    try:
        return int(float(os.getenv(name, "") or default))
    except (TypeError, ValueError):
        return default


# ---- strategy + cost defaults (env-overridable, POST /api/paper/config) ----
INITIAL_CAPITAL = _env_float("PAPER_INITIAL_CAPITAL", 1_500_000.0)
RISK_PCT = _env_float("PAPER_RISK_PCT", 0.015)          # 1.5% of equity per trade
MAX_NOTIONAL_PCT = _env_float("PAPER_MAX_NOTIONAL_PCT", 0.25)  # one position <= 25% equity
MAX_TRADES_DAY = _env_int("PAPER_MAX_TRADES_DAY", 5)
MAX_OPEN = _env_int("PAPER_MAX_OPEN", 3)
MIN_AGREE = _env_int("PAPER_MIN_AGREE", 4)              # >=4 of 5 flow checks
MIN_AGREE_RATIO = _env_float("PAPER_MIN_AGREE_RATIO", 0.8)
MIN_STRENGTH = _env_float("PAPER_MIN_STRENGTH", 60.0)   # strengthScore 0-100
ZONE_TOL = _env_float("PAPER_ZONE_TOL", 0.0025)         # entry within 0.25% above VWAP
SL_BUF = _env_float("PAPER_SL_BUF", 0.001)             # stop sits 0.10% past the zone edge
TP_R = _env_float("PAPER_TP_R", 2.0)                   # target = 2R
MIN_RISK_PCT = _env_float("PAPER_MIN_RISK_PCT", 0.0015)  # skip dust-tight stops
SLIPPAGE = _env_float("PAPER_SLIPPAGE", 0.0005)        # 0.05% adverse fill each leg
ENTRY_START = (9, 30)    # new entries only 09:30-14:30 IST
ENTRY_END = (14, 30)
SQUARE_OFF = (15, 0)     # flat everything at/after 15:00 IST
STEP_TTL = _env_float("PAPER_STEP_SECONDS", 45.0)      # min seconds between engine steps

# Cost model (documented assumptions, Zerodha-style intraday equity):
BROKERAGE_PER_ORDER = 20.0   # flat per order leg
STT_SELL = 0.00025           # 0.025% on sell turnover (intraday)
EXCH_RATE = 0.0000297        # NSE transaction charges, both sides
SEBI_RATE = 0.000001         # SEBI turnover fee
STAMP_BUY = 0.00002          # stamp duty on buy side
GST_RATE = 0.18              # on brokerage + exchange + SEBI

STATE_PATH = os.path.join(REPO_ROOT, "data", "paper_flow_state.json")


def charges(buy_turnover, sell_turnover, legs=2):
    """Frictional cost in rupees. legs=1 prices a single fill (open or close);
    the round trip therefore costs 2 x Rs 20 brokerage, like a discount broker."""
    buy_turnover = max(0.0, float(buy_turnover or 0.0))
    sell_turnover = max(0.0, float(sell_turnover or 0.0))
    brokerage = legs * BROKERAGE_PER_ORDER
    stt = sell_turnover * STT_SELL
    exch = (buy_turnover + sell_turnover) * EXCH_RATE
    sebi = (buy_turnover + sell_turnover) * SEBI_RATE
    stamp = buy_turnover * STAMP_BUY
    gst = GST_RATE * (brokerage + exch + sebi)
    return brokerage + stt + exch + sebi + stamp + gst


def _r2(x):
    try:
        return round(float(x), 2)
    except (TypeError, ValueError):
        return 0.0


class PaperEngine:
    """Intraday paper portfolio driven by flow-snapshot polls."""

    def __init__(self, state_path=STATE_PATH):
        self.state_path = state_path
        self.lock = threading.RLock()
        self.last_step = 0.0
        self._redis_dirty = False  # set on entries/closes/config; app.py mirrors to Redis
        self._setups = []  # latest OB-context cards (in-memory only, rebuilt each step)
        self._load()

    # ---------- persistence ----------
    def _fresh(self):
        return {
            "cash": float(INITIAL_CAPITAL),
            "open": {},          # symbol -> position
            "closed": [],        # oldest-first, capped
            "daily": {},         # IST date -> {trades, wins, realized}
            "equity_curve": [],  # [{t, e}] capped
            "peak": float(INITIAL_CAPITAL),
            "max_dd": 0.0,
            "realized_total": 0.0,
            "day_entries": {},   # IST date -> count
            "config": self._default_config(),
            "note": "waiting for first session poll",
        }

    def _default_config(self):
        return {
            "initial_capital": float(INITIAL_CAPITAL),
            "risk_pct": float(RISK_PCT),
            "max_notional_pct": float(MAX_NOTIONAL_PCT),
            "max_trades_day": int(MAX_TRADES_DAY),
            "max_open": int(MAX_OPEN),
            "min_agree": int(MIN_AGREE),
            "min_strength": float(MIN_STRENGTH),
            "tp_r": float(TP_R),
            "slippage": float(SLIPPAGE),
        }

    def _load(self):
        self.s = self._fresh()
        try:
            if os.path.exists(self.state_path):
                with open(self.state_path, "r", encoding="utf-8") as fh:
                    payload = json.load(fh)
                if isinstance(payload, dict):
                    cfg = self._default_config()
                    if isinstance(payload.get("config"), dict):
                        cfg.update({k: v for k, v in payload["config"].items() if k in cfg})
                    self.s.update({k: v for k, v in payload.items() if k in self.s})
                    self.s["config"] = cfg
                    self._migrate_pristine()
        except Exception:
            self.s = self._fresh()

    def _migrate_pristine(self):
        """Adopt raised defaults on books that never traded (cash untouched)."""
        try:
            untouched = (not self.s.get("closed") and not self.s.get("open")
                         and not self.s.get("daily") and not self.s.get("realized_total"))
            if not untouched:
                return
            cfg = self.s["config"]
            if self.s.get("cash") == 1_000_000.0:
                self.s["cash"] = float(INITIAL_CAPITAL)
            if cfg.get("initial_capital") == 1_000_000.0:
                cfg["initial_capital"] = float(INITIAL_CAPITAL)
            if cfg.get("max_trades_day") == 3:
                cfg["max_trades_day"] = int(MAX_TRADES_DAY)
            self.s["peak"] = self.s["cash"]
            self.s["max_dd"] = 0.0
            self.s["equity_curve"] = []
            self.mark_redis_dirty()
        except Exception:
            pass

    def _save(self):
        try:
            self.s["updated_at"] = time.time()
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.s, fh)
            os.replace(tmp, self.state_path)
        except Exception:
            pass

    # ---------- Redis mirror (survives redeploys; disk remains the fallback) ----------
    def mark_redis_dirty(self):
        self._redis_dirty = True

    def consume_redis_dirty(self):
        dirty = self._redis_dirty
        self._redis_dirty = False
        return dirty

    def export_state(self):
        return {"v": 1, "updated_at": time.time(), "state": self.s}

    def import_state(self, payload):
        try:
            st = (payload or {}).get("state")
            if not isinstance(st, dict) or not isinstance(st.get("config"), dict):
                return False
            self.s.update({k: v for k, v in st.items() if k in self.s})
            self._redis_dirty = False
            self._save()
            return True
        except Exception:
            return False

    # ---------- market data ----------
    def _fetch_snapshot(self):
        base = (os.getenv("FLOW_TERMINAL_URL", "http://127.0.0.1:4600") or "").strip().rstrip("/")
        url = base + "/api/ob/live/snapshot?sort=MAX_GAINS"
        req = urlrequest.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlrequest.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        stocks = payload.get("stocks") or []
        meta = payload.get("meta") or {}
        return stocks, meta

    def _fetch_ob(self):
        """Order-block context for the top setups (display only — never a gate).

        Returns {SYM: {zone, dist, status, side, str}}. Empty on any failure;
        the strategy trigger stays the VWAP zone either way."""
        try:
            base = (os.getenv("FLOW_TERMINAL_URL", "http://127.0.0.1:4600") or "").strip().rstrip("/")
            req = urlrequest.Request(base + "/api/state", headers={"User-Agent": "Mozilla/5.0"})
            with urlrequest.urlopen(req, timeout=15) as resp:
                st = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return []
        cards = []
        for c in (st.get("topBull") or []) + (st.get("topBear") or []):
            if not isinstance(c, dict):
                continue
            ob = c.get("primaryOB") or {}
            plan = c.get("referencePlan") or {}
            dist = ob.get("distPct")
            try:
                dist = None if dist is None else round(float(dist), 2)
            except (TypeError, ValueError):
                dist = None
            cards.append({
                "symbol": str(c.get("symbol") or "").upper(),
                "side": str(c.get("side") or ""),
                "agree": c.get("agree"), "total": c.get("totalChecks"),
                "strength": c.get("strengthScore"),
                "ltp": c.get("ltp"),
                "zone": plan.get("zoneText"),
                "dist": dist,
                "buildup": str(c.get("buildup") or "") or None,
                "ob_status": ob.get("status"),
                "ob_side": "BULL" if ob.get("bull") else ("BEAR" if ob.get("bull") is False else None),
                "ob_str": ob.get("str"),
            })
        return [c for c in cards if c["symbol"]]

    # ---------- main driver (called from the NSE poll loop; throttled inside) ----------
    def maybe_step(self, now=None):
        t = time.time() if now is None else now
        with self.lock:
            if t - self.last_step < STEP_TTL:
                return self.summary()
            self.last_step = t
        try:
            stocks, meta = self._fetch_snapshot()
        except Exception as exc:
            with self.lock:
                self.s["note"] = "flow engine unreachable: %s" % str(exc)[:80]
                return self.summary()
        try:
            setups = self._fetch_ob()
        except Exception:
            setups = []
        with self.lock:
            self._setups = setups
            self._step(stocks, meta)
            self._save()
            return self.summary()

    def _step(self, stocks, meta):
        now = datetime.now(IST)
        today = now.date().isoformat()
        hhmm = (now.hour, now.minute)
        session_live = bool((meta.get("sessionLive")) if isinstance(meta, dict) else False)
        prices = {}
        by_symbol = {}
        for row in stocks or []:
            if not isinstance(row, dict):
                continue
            sym = str(row.get("s") or "").upper()
            ltp = row.get("l")
            if not sym or not isinstance(ltp, (int, float)) or ltp <= 0:
                continue
            prices[sym] = float(ltp)
            by_symbol[sym] = row

        # 1) manage open positions at AVAILABLE prices (current LTP, adverse slippage)
        obmap = {c["symbol"]: c for c in (self._setups or []) if c.get("symbol")}
        for sym in list(self.s["open"]):
            pos = self.s["open"][sym]
            ltp = prices.get(sym, pos.get("last"))
            if ltp is None:
                continue
            pos["last"] = ltp
            if sym in obmap:
                pos["ob_last"] = self._ob_tag(obmap[sym])
            exit_fill, reason = self._exit_check(pos, ltp, hhmm)
            if exit_fill is not None:
                self._close(sym, exit_fill, reason, now)

        # 2) new entries: session window + live tape + daily/open caps
        entries_today = self.s["day_entries"].get(today, 0)
        can_enter = (
            ENTRY_START <= hhmm <= ENTRY_END
            and session_live
            and entries_today < self.s["config"]["max_trades_day"]
            and len(self.s["open"]) < self.s["config"]["max_open"]
        )
        if can_enter:
            scored = [r for r in (stocks or []) if isinstance(r, dict)]
            med_cr = self._median_cr(scored)
            cands = []
            for row in scored:
                cand = self._evaluate(row, med_cr)
                if cand and cand["symbol"] not in self.s["open"]:
                    cands.append(cand)
            cands.sort(key=lambda c: c["strength"], reverse=True)
            for cand in cands:
                if len(self.s["open"]) >= self.s["config"]["max_open"]:
                    break
                if self.s["day_entries"].get(today, 0) >= self.s["config"]["max_trades_day"]:
                    break
                if self._open(cand, now):
                    self.s["day_entries"][today] = self.s["day_entries"].get(today, 0) + 1

        # 3) equity, peak, drawdown
        unreal = sum(self._unreal(p) for p in self.s["open"].values())
        equity = self.s["cash"] + unreal
        if equity > self.s.get("peak", equity):
            self.s["peak"] = equity
        peak = self.s.get("peak", equity) or 1.0
        dd = (peak - equity) / peak if peak > 0 else 0.0
        if dd > self.s.get("max_dd", 0.0):
            self.s["max_dd"] = dd
        curve = self.s["equity_curve"]
        curve.append({"t": now.strftime("%H:%M"), "e": _r2(equity), "d": today})
        if len(curve) > 300:
            del curve[: len(curve) - 300]
        self.s["note"] = self._note(hhmm, session_live, len(by_symbol))

    @staticmethod
    def _ob_tag(card):
        """Compact OB readout: 'BUY OB ₹x–₹y · IN ZONE' (display only)."""
        if not card:
            return None
        zone = card.get("zone")
        dist = card.get("dist")
        where = "IN ZONE" if dist == 0 else ("%s%% away" % dist if dist is not None else "—")
        action = {"BULL": "BUY OB", "BEAR": "SELL OB"}.get(card.get("side"), "OB")
        return "%s %s · %s" % (action, zone or "—", where)

    # ---------- strategy: flow bias + VWAP-zone trigger ----------
    def _median_cr(self, stocks):
        vals = sorted(abs(float(r.get("flowCr") or 0)) for r in stocks
                      if isinstance(r.get("flowCr"), (int, float)))
        if not vals:
            return 0.0
        mid = len(vals) // 2
        return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0

    def _evaluate(self, row, med_cr):
        cfg = self.s["config"]
        sym = str(row.get("s") or "").upper()
        ltp = row.get("l")
        f = row.get("f") or {}
        vwap = f.get("vw")
        if not sym or not isinstance(ltp, (int, float)) or ltp <= 0:
            return None
        if not isinstance(vwap, (int, float)) or vwap <= 0:
            return None
        side = (row.get("flowSide") or row.get("g") or "").upper()
        agree = row.get("flowAgree")
        total = row.get("flowTotal")
        strength = row.get("strengthScore")
        if not isinstance(agree, (int, float)) or not isinstance(total, (int, float)) or total <= 0:
            return None
        if agree < cfg["min_agree"] or (agree / total) < MIN_AGREE_RATIO:
            return None
        if not isinstance(strength, (int, float)) or strength < cfg["min_strength"]:
            return None
        flow_cr = row.get("flowCr")
        if not isinstance(flow_cr, (int, float)):
            return None
        imb = (f.get("imb"))
        dev = (ltp - vwap) / vwap  # distance from VWAP, signed
        if side in ("BULL", "BULLISH"):
            if flow_cr <= 0 or flow_cr < med_cr:
                return None
            if imb is not None and not (imb > 0):
                return None
            if not (0.0 <= dev <= ZONE_TOL):
                return None
            direction, entry = "LONG", ltp * (1.0 + cfg["slippage"])
            stop = vwap * (1.0 - ZONE_TOL) - entry * SL_BUF
        elif side in ("BEAR", "BEARISH"):
            if flow_cr >= 0 or abs(flow_cr) < med_cr:
                return None
            if imb is not None and not (imb < 0):
                return None
            if not (-ZONE_TOL <= dev <= 0.0):
                return None
            direction, entry = "SHORT", ltp * (1.0 - cfg["slippage"])
            stop = vwap * (1.0 + ZONE_TOL) + entry * SL_BUF
        else:
            return None
        risk_dist = abs(entry - stop)
        if risk_dist < entry * MIN_RISK_PCT:
            return None
        target = entry + (TP_R * risk_dist if direction == "LONG" else -TP_R * risk_dist)
        buildup = str(row.get("bu") or "").upper().replace("_", " ").strip()
        would_veto = (direction == "LONG" and buildup == "SHORT COVERING") or (
            direction == "SHORT" and buildup == "LONG UNWINDING")
        return {
            "symbol": sym, "direction": direction, "entry": entry, "stop": stop,
            "target": target, "strength": float(strength), "agree": int(agree),
            "total": int(total), "vwap": float(vwap), "flow_cr": float(flow_cr),
            "sector": str(row.get("sec") or "OTHER"),
            "buildup": buildup or None, "would_veto": would_veto,
        }

    def _open(self, cand, now):
        cfg = self.s["config"]
        equity = self._equity_now()
        risk_rs = equity * cfg["risk_pct"]
        risk_dist = abs(cand["entry"] - cand["stop"])
        if risk_dist <= 0:
            return False
        qty = int(risk_rs // risk_dist)
        if qty < 1:
            return False
        notional = qty * cand["entry"]
        if notional > equity * cfg["max_notional_pct"]:
            qty = int((equity * cfg["max_notional_pct"]) // cand["entry"])
            if qty < 1:
                return False
            notional = qty * cand["entry"]
        fee_in = charges(notional if cand["direction"] == "LONG" else 0.0,
                         notional if cand["direction"] == "SHORT" else 0.0, legs=1)
        if notional + fee_in > self.s["cash"]:
            return False
        if cand["direction"] == "LONG":
            # pay for the shares + buy-leg costs
            self.s["cash"] -= (notional + fee_in)
        else:
            # SHORT: receive sale proceeds minus sell-leg costs; pre-trade cash
            # covers the notional as collateral (checked above, no leverage).
            self.s["cash"] += (notional - fee_in)
        self.s["open"][cand["symbol"]] = {
            "symbol": cand["symbol"], "direction": cand["direction"],
            "qty": qty, "entry": _r2(cand["entry"]), "stop": _r2(cand["stop"]),
            "target": _r2(cand["target"]), "last": _r2(cand["entry"]),
            "fee_in": _r2(fee_in), "fee_out": 0.0,
            "agree": cand["agree"], "total": cand["total"],
            "strength": _r2(cand["strength"]), "vwap": _r2(cand["vwap"]),
            "sector": cand["sector"], "opened_at": now.strftime("%H:%M"),
            "date": now.date().isoformat(),
            "buildup": cand.get("buildup"), "would_veto": bool(cand.get("would_veto")),
            "ob_at_entry": self._ob_tag(
                next((c for c in (self._setups or []) if c.get("symbol") == cand["symbol"]), None)),
            "ob_last": None,
        }
        self.mark_redis_dirty()
        return True

    def _unreal(self, pos):
        last = pos.get("last", pos["entry"])
        if pos["direction"] == "LONG":
            return pos["qty"] * (last - pos["entry"])
        return pos["qty"] * (pos["entry"] - last)

    def _exit_check(self, pos, ltp, hhmm):
        slip = self.s["config"]["slippage"]
        if hhmm >= SQUARE_OFF:
            fill = ltp * (1.0 - slip) if pos["direction"] == "LONG" else ltp * (1.0 + slip)
            return _r2(fill), "TIME 15:00 square-off"
        if pos["direction"] == "LONG":
            if ltp <= pos["stop"]:
                return _r2(ltp * (1.0 - slip)), "SL"
            if ltp >= pos["target"]:
                return _r2(ltp * (1.0 - slip)), "TP"
        else:
            if ltp >= pos["stop"]:
                return _r2(ltp * (1.0 + slip)), "SL"
            if ltp <= pos["target"]:
                return _r2(ltp * (1.0 + slip)), "TP"
        return None, ""

    def _close(self, sym, fill, reason, now):
        pos = self.s["open"].pop(sym)
        qty, entry = pos["qty"], pos["entry"]
        if pos["direction"] == "LONG":
            fee_out = charges(0.0, qty * fill, legs=1)  # exit = sell leg
            self.s["cash"] += qty * fill - fee_out
            gross = qty * (fill - entry)
        else:
            fee_out = charges(qty * fill, 0.0, legs=1)  # exit = buy-to-cover leg
            self.s["cash"] -= qty * fill + fee_out
            gross = qty * (entry - fill)
        pnl = round(gross - pos.get("fee_in", 0.0) - fee_out, 2)
        trade = {
            "symbol": sym, "direction": pos["direction"], "qty": qty,
            "entry": pos["entry"], "stop": pos["stop"], "target": pos["target"],
            "exit": reason, "exit_price": fill, "fees": _r2(pos.get("fee_in", 0.0) + fee_out),
            "pnl": pnl, "opened_at": pos.get("opened_at"), "closed_at": now.strftime("%H:%M"),
            "date": now.date().isoformat(),
            "agree": "%d/%d" % (pos.get("agree", 0), pos.get("total", 0)),
            "strength": pos.get("strength"),
            "ob": pos.get("ob_last") or pos.get("ob_at_entry"),
            "buildup": pos.get("buildup"),
            "would_veto": bool(pos.get("would_veto")),
        }
        trade["id"] = "PT%04d" % (len(self.s["closed"]) + 1)
        self.s["closed"].append(trade)
        if len(self.s["closed"]) > 500:
            del self.s["closed"][: len(self.s["closed"]) - 500]
        day = self.s["daily"].setdefault(trade["date"], {"trades": 0, "wins": 0, "realized": 0.0})
        day["trades"] += 1
        if pnl > 0:
            day["wins"] += 1
        day["realized"] = _r2(day["realized"] + pnl)
        self.s["realized_total"] = _r2(self.s["realized_total"] + pnl)
        self.mark_redis_dirty()

    def _equity_now(self):
        return _r2(self.s["cash"] + sum(self._unreal(p) for p in self.s["open"].values()))

    def _note(self, hhmm, session_live, universe_n):
        if not session_live:
            return "tape not live — engine idles, no entries (universe %d)" % universe_n
        if hhmm < ENTRY_START:
            return "waiting for 09:30 entry window (universe %d)" % universe_n
        if hhmm > ENTRY_END:
            return "entries closed — managing open positions to 15:00 square-off"
        return "scanning %d symbols for flow + VWAP-zone setups" % universe_n

    # ---------- views ----------
    def summary(self):
        equity = self._equity_now()
        today = datetime.now(IST).date().isoformat()
        return {
            "equity": equity,
            "cash": _r2(self.s["cash"]),
            "total_pnl": _r2(equity - self.s["config"]["initial_capital"]),
            "day_pnl": _r2(self.s["daily"].get(today, {}).get("realized", 0.0)),
            "max_dd_pct": round(self.s.get("max_dd", 0.0) * 100.0, 2),
            "open_count": len(self.s["open"]),
            "closed_count": len(self.s["closed"]),
            "note": self.s.get("note", ""),
        }

    def api_view(self):
        closed = self.s["closed"]
        wins = sum(1 for t in closed if t.get("pnl", 0) > 0)
        expectancy = round(sum(t.get("pnl", 0) for t in closed) / len(closed), 2) if closed else 0.0
        opens = []
        for pos in self.s["open"].values():
            u = self._unreal(pos)
            risk = abs(pos["entry"] - pos["stop"]) * pos["qty"] or 1.0
            opens.append({
                "symbol": pos["symbol"], "direction": pos["direction"], "qty": pos["qty"],
                "entry": pos["entry"], "last": pos.get("last"), "stop": pos["stop"],
                "target": pos["target"], "unrealized": _r2(u),
                "r_multiple": round(u / risk, 2),
                "agree": "%d/%d" % (pos.get("agree", 0), pos.get("total", 0)),
                "strength": pos.get("strength"), "sector": pos.get("sector"),
                "opened_at": pos.get("opened_at"), "date": pos.get("date"),
                "ob": pos.get("ob_last") or pos.get("ob_at_entry"),
                "buildup": pos.get("buildup"),
                "would_veto": bool(pos.get("would_veto")),
            })
        opens.sort(key=lambda o: o["unrealized"])
        daily = [{"date": d, **v} for d, v in sorted(self.s["daily"].items(), reverse=True)[:30]]
        curve = self.s["equity_curve"][-300:]
        kept = [t for t in closed if not t.get("would_veto")]
        avoided = [t for t in closed if t.get("would_veto")]
        kept_net = _r2(sum(t.get("pnl", 0) for t in kept))
        avoided_net = _r2(sum(t.get("pnl", 0) for t in avoided))
        return {
            "config": dict(self.s["config"]),
            "summary": self.summary(),
            "open": opens,
            "closed": list(reversed(closed[-50:])),
            "daily": daily,
            "equity_curve": curve,
            "setups": list(self._setups or []),
            "closed_count": len(closed),
            "win_rate_pct": round(100.0 * wins / len(closed), 1) if closed else 0.0,
            "expectancy_rs": expectancy,
            "veto": {
                "kept_count": len(kept), "avoided_count": len(avoided),
                "kept_net": kept_net, "avoided_net": avoided_net,
                "net_if_filtered": kept_net,
                "note": "Counterfactual only: entries were NOT filtered. kept_net = realized PnL excluding would-veto trades.",
            },
            "costs": {
                "brokerage_per_leg_rs": BROKERAGE_PER_ORDER,
                "stt_sell_pct": STT_SELL * 100.0,
                "exchange_pct": EXCH_RATE * 100.0,
                "stamp_buy_pct": STAMP_BUY * 100.0,
                "gst_pct": GST_RATE * 100.0,
                "slippage_pct": round(self.s["config"]["slippage"] * 100.0, 3),
                "note": "Zerodha-style intraday equity assumptions; STT on sell leg, stamp on buy leg, GST on brokerage+exchange+SEBI.",
            },
        }

    def digest_for_ai(self):
        """Compact paper-trading brief for the Ask-Anubhav context (cheap)."""
        with self.lock:
            s = self.summary()
            opens = [{
                "sym": p["symbol"], "dir": p["direction"], "qty": p["qty"],
                "entry": p["entry"], "last": p.get("last"),
                "pnl": self._unreal(p), "agree": "%d/%d" % (p.get("agree", 0), p.get("total", 0)),
            } for p in self.s["open"].values()]
            recent = [{
                "sym": t["symbol"], "dir": t["direction"], "exit": t["exit"],
                "pnl": t["pnl"],
            } for t in self.s["closed"][-5:]]
            closed = self.s["closed"]
            wins = sum(1 for t in closed if t.get("pnl", 0) > 0)
            return {
                "equity": s["equity"], "total_pnl": s["total_pnl"], "day_pnl": s["day_pnl"],
                "max_dd_pct": s["max_dd_pct"], "open": opens, "recent_closed": recent,
                "closed_count": len(closed),
                "win_rate_pct": round(100.0 * wins / len(closed), 1) if closed else 0.0,
                "note": s.get("note", ""),
            }

    def update_config(self, partial):
        with self.lock:
            cfg = self.s["config"]
            for key in ("risk_pct", "max_notional_pct", "max_trades_day", "max_open",
                        "min_agree", "min_strength", "tp_r", "slippage"):
                if key in (partial or {}):
                    try:
                        cfg[key] = type(cfg[key])(float(partial[key]))
                    except (TypeError, ValueError):
                        pass
            # clamp to sane bounds
            cfg["risk_pct"] = min(max(cfg["risk_pct"], 0.001), 0.05)
            cfg["max_notional_pct"] = min(max(cfg["max_notional_pct"], 0.05), 1.0)
            cfg["max_trades_day"] = int(min(max(cfg["max_trades_day"], 1), 10))
            cfg["max_open"] = int(min(max(cfg["max_open"], 1), 10))
            cfg["min_agree"] = int(min(max(cfg["min_agree"], 1), 5))
            cfg["min_strength"] = min(max(cfg["min_strength"], 0), 100)
            cfg["tp_r"] = min(max(cfg["tp_r"], 0.5), 5.0)
            cfg["slippage"] = min(max(cfg["slippage"], 0.0), 0.01)
            self._save()
            self.mark_redis_dirty()
            return dict(cfg)

    def reset(self):
        with self.lock:
            cfg = self.s["config"]
            self.s = self._fresh()
            self.s["config"] = cfg
            self._save()
            self.mark_redis_dirty()
            return self.summary()