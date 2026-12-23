"""
Official NSE bhavcopy — the authoritative end-of-day source.

Why this exists
---------------
The per-stock daily feeds we were using (Stooq, Yahoo) are convenient but are
third-party mirrors: each stock is a separate HTTP call (213 scrapes/run), values
can be stale or subtly off, and there's no official provenance. NSE publishes a
single official end-of-day file — the "securities bhavcopy" — that contains the
authoritative OPEN/HIGH/LOW/CLOSE, volume, number of trades AND delivery quantity /
delivery % for EVERY NSE equity, in ONE no-auth request.

This module fetches that file ONCE per run, caches it in memory, and exposes a
simple lookup so the rest of the tool can anchor each stock's latest completed
daily bar (and its delivery %) to the official number instead of a scraped mirror.

Design rules (consistent with the whole tool):
  • FREE + no auth + headless (works on GitHub Actions, no login/token).
  • GRACEFUL: if NSE is unreachable from the runner (cloud IPs are sometimes
    blocked), every call returns None/empty and the caller falls back to the
    existing Stooq/Yahoo path. The bhavcopy is an UPGRADE layer, never a hard
    dependency — nothing breaks if it's missing.
  • HONEST: it is END-OF-DAY only (published after the 15:30 close). It must NOT
    be used as an intraday "live" price. During market hours the tool still uses
    Yahoo's real-time quote; bhavcopy corrects/anchors the completed daily bar.
"""

import csv
import io
from datetime import date, timedelta
from typing import Dict, Optional

import requests

from agent.trading_calendar import ist_today, is_trading_day

# NSE archive host for the "securities full bhavdata" file. This is the modern
# (post-2020) per-day CSV with delivery columns. Format of the date in the name
# is DDMMYYYY, e.g. sec_bhavdata_full_22122026.csv.
_BHAV_URL = ("https://nsearchives.nseindia.com/products/content/"
             "sec_bhavdata_full_{ddmmyyyy}.csv")

_SESSION = requests.Session()
_SESSION.headers.update({
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
    "Accept":     "text/csv,*/*",
    "Referer":    "https://www.nseindia.com/",
})

# In-memory cache for THIS run: {ddmmyyyy: {SYMBOL: row_dict}}. The whole-market
# file is ~400 KB; we fetch it at most a couple of times per run (the resolved
# trading day, plus a tiny lookback probe) and reuse across all 213 stocks.
_CACHE: Dict[str, Dict[str, dict]] = {}
_TRIED_DEAD = False   # once a fetch hard-fails, don't keep retrying this run


def _num(v, default=0.0) -> float:
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return default


def _fetch_file(d: date) -> Optional[Dict[str, dict]]:
    """Fetch and parse the bhavcopy for a single date. Returns {SYMBOL: row} for
    the EQ series only, or None if unavailable. Cached per run."""
    global _TRIED_DEAD
    key = d.strftime("%d%m%Y")
    if key in _CACHE:
        return _CACHE[key]
    if _TRIED_DEAD:
        return None
    url = _BHAV_URL.format(ddmmyyyy=key)
    try:
        r = _SESSION.get(url, timeout=10)
        if r.status_code != 200 or len(r.content) < 1000:
            # 404 on a holiday/weekend, or an error page — not fatal.
            return None
        rows = csv.DictReader(io.StringIO(r.text))
        table: Dict[str, dict] = {}
        for row in rows:
            # NSE pads column names with leading spaces — normalise keys.
            rec = {k.strip(): (v.strip() if isinstance(v, str) else v)
                   for k, v in row.items()}
            if rec.get("SERIES") != "EQ":
                continue   # only cash-market equity series
            sym = rec.get("SYMBOL", "")
            if sym:
                table[sym] = rec
        if table:
            _CACHE[key] = table
            print(f"[bhavcopy] loaded official EOD for {d.isoformat()} "
                  f"({len(table)} EQ securities)")
            return table
        return None
    except Exception as e:
        print(f"[bhavcopy] fetch failed for {d.isoformat()} ({e}) — "
              f"falling back to scraped daily data")
        _TRIED_DEAD = True
        return None


def latest_trading_file(max_lookback: int = 5) -> Optional[tuple]:
    """Return (date, {SYMBOL: row}) for the most recent available bhavcopy, probing
    back up to `max_lookback` trading days (handles 'today not published yet' and
    holidays). None if nothing is reachable."""
    d = ist_today()
    probes = 0
    back = 0
    while probes < max_lookback and back < max_lookback * 3:
        cand = d - timedelta(days=back)
        back += 1
        if not is_trading_day(cand):
            continue
        probes += 1
        table = _fetch_file(cand)
        if table:
            return cand, table
    return None


# ── Public lookup ────────────────────────────────────────────────────────────

def official_bar(ticker: str) -> Optional[dict]:
    """Authoritative latest completed daily bar + delivery for one stock.

    ticker: yfinance-style 'RELIANCE.NS' (we strip the suffix).
    Returns a normalised dict or None if the official file isn't reachable or the
    symbol isn't in it. The returned dict is the UPGRADE layer the data_fetcher
    overlays onto its scraped bar:
        {date, open, high, low, close, prev_close, volume, trades,
         deliv_qty, deliv_pct, source}
    """
    found = latest_trading_file()
    if not found:
        return None
    bar_date, table = found
    sym = ticker.replace(".NS", "").replace(".BO", "")
    rec = table.get(sym)
    if not rec:
        return None
    return {
        "date":       bar_date.isoformat(),
        "open":       _num(rec.get("OPEN_PRICE")),
        "high":       _num(rec.get("HIGH_PRICE")),
        "low":        _num(rec.get("LOW_PRICE")),
        "close":      _num(rec.get("CLOSE_PRICE")),
        "prev_close": _num(rec.get("PREV_CLOSE")),
        "volume":     int(_num(rec.get("TTL_TRD_QNTY"))),
        "trades":     int(_num(rec.get("NO_OF_TRADES"))),
        "deliv_qty":  int(_num(rec.get("DELIV_QTY"))),
        "deliv_pct":  _num(rec.get("DELIV_PER")),
        "source":     "nse_bhavcopy",
    }


def is_available() -> bool:
    """True if the official file for a recent trading day is reachable this run.
    Lets callers log provenance / show a data-source health badge."""
    return latest_trading_file() is not None
