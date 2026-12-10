"""
Walk-forward validator — the honest test of whether the dip edge is REAL or curve-fit.

Everything in this tool (the deep-dip thresholds, hold period, geometry) was tuned
by looking at the full 2-year history. That is exactly how trading systems fool
themselves: parameters that fit the past perfectly can have zero predictive power.
The only trustworthy test is OUT-OF-SAMPLE — tune on an early slice of history,
then measure performance ONLY on a later slice the tuning never saw.

This module does that on the 2-year weekly series the tool already stores
(brain/history_context.json → price_2y_weekly). It:
  1. Splits the timeline into an in-sample (IS) front half and an out-of-sample
     (OOS) back half.
  2. On IS ONLY, grid-searches the dip-buy parameters (dip depth, stop, target,
     hold) and picks the best by average return.
  3. Applies those EXACT parameters, unchanged, to the OOS slice and reports the
     result. If the edge holds OOS, it is real; if it collapses, it was curve-fit.
  4. Also reports a buy-&-hold OOS baseline — the edge must beat simply holding.

Costs are included (round-trip), so the number is what real money would see.
Standard library only. Run:  python -m agent.walk_forward
"""

import json
import statistics
from typing import Dict, List, Optional, Tuple

HISTORY_FILE = "brain/history_context.json"
ROUND_TRIP_COST = 0.003   # ~0.15%/side delivery cost + slippage


def _load_series() -> Dict[str, List[float]]:
    try:
        hc = json.load(open(HISTORY_FILE, encoding="utf-8"))
    except Exception:
        return {}
    return {t: v["price_2y_weekly"] for t, v in hc.items()
            if isinstance(v.get("price_2y_weekly"), list) and len(v["price_2y_weekly"]) >= 60}


def _sma(p: List[float], i: int, n: int) -> float:
    w = p[max(0, i - n): i]
    return sum(w) / len(w) if w else p[i]


def _run_dip_strategy(series: Dict[str, List[float]], lo: int, hi: int,
                      dip: float, stop: float, target: float, hold: int,
                      ma_len: int = 20) -> Optional[dict]:
    """Run the deep-dip strategy over week indices [lo, hi) of every stock's series.
    Returns {avg, win_rate, n} or None. Entry: price >= `dip` below its MA, held up
    to `hold` weeks, exit first-touch of stop or target, else at horizon."""
    trades = []
    for p in series.values():
        if len(p) <= ma_len + 1:
            continue
        i = max(lo, ma_len)
        end = min(hi, len(p) - 1)
        while i < end:
            ma = _sma(p, i, ma_len)
            # only a "not-broken" dip: price below MA by `dip`, but MA itself not collapsing
            ma_long = _sma(p, i, min(ma_len * 2, i))
            dipped = ma > 0 and p[i] < ma * (1 - dip)
            intact = ma_long > 0 and p[i] > ma_long * 0.80
            if dipped and intact:
                e = p[i]; res = None
                for j in range(i + 1, min(i + hold + 1, len(p))):
                    r = (p[j] - e) / e
                    if r <= -stop:
                        res = -stop; break
                    if r >= target:
                        res = target; break
                if res is None:
                    res = (p[min(i + hold, len(p) - 1)] - e) / e
                trades.append(res * 100 - ROUND_TRIP_COST * 100)
                i += hold
            else:
                i += 1
    if not trades:
        return None
    return {"avg": statistics.mean(trades),
            "win_rate": sum(1 for x in trades if x > 0) / len(trades) * 100,
            "n": len(trades)}


def _buy_hold(series: Dict[str, List[float]], lo: int, hi: int) -> float:
    rets = []
    for p in series.values():
        if hi - 1 < len(p) and lo < len(p) and p[lo] > 0:
            rets.append((p[hi - 1] - p[lo]) / p[lo] * 100)
    return statistics.mean(rets) if rets else 0.0


# Parameter grid searched on the IN-SAMPLE slice only.
_DIP_GRID   = [0.08, 0.10, 0.12]
_STOP_GRID  = [0.08, 0.10, 0.12]
_HOLD_GRID  = [8, 12]


def walk_forward() -> dict:
    """Tune on IS, test on OOS. Returns the honest OOS verdict."""
    series = _load_series()
    if not series:
        return {"ok": False, "reason": "no 2-year weekly history available"}
    length = min(len(p) for p in series.values())
    split = length // 2   # front half = in-sample, back half = out-of-sample

    # 1. Grid-search on the IN-SAMPLE slice only.
    best = None
    for dip in _DIP_GRID:
        for stop in _STOP_GRID:
            target = round(stop * 1.4, 3)   # keep the tool's ~1.4 reward:risk
            for hold in _HOLD_GRID:
                r = _run_dip_strategy(series, 0, split, dip, stop, target, hold)
                if r and r["n"] >= 10 and (best is None or r["avg"] > best["avg"]):
                    best = {**r, "dip": dip, "stop": stop, "target": target, "hold": hold}
    if not best:
        return {"ok": False, "reason": "no parameter set produced enough in-sample trades"}

    # 2. Apply the WINNING params, unchanged, to the OUT-OF-SAMPLE slice.
    oos = _run_dip_strategy(series, split, length, best["dip"], best["stop"],
                            best["target"], best["hold"])
    oos_bh = _buy_hold(series, split, length)

    verdict = "no out-of-sample trades"
    if oos:
        if oos["avg"] > 0 and oos["avg"] > oos_bh / max(1, best["hold"]):
            verdict = "EDGE HOLDS out-of-sample (real, not curve-fit)"
        elif oos["avg"] > 0:
            verdict = "positive OOS but weaker than buy-&-hold — edge is marginal"
        else:
            verdict = "EDGE COLLAPSES out-of-sample — the in-sample result was curve-fit"

    return {
        "ok": True,
        "stocks": len(series), "weeks": length, "split_week": split,
        "in_sample":  {k: round(v, 2) if isinstance(v, float) else v for k, v in best.items()},
        "out_of_sample": {k: round(v, 2) if isinstance(v, float) else v
                          for k, v in (oos or {}).items()},
        "oos_buy_hold_pct": round(oos_bh, 2),
        "verdict": verdict,
    }


if __name__ == "__main__":
    import pprint
    res = walk_forward()
    print("=" * 64)
    print("WALK-FORWARD VALIDATION — is the dip edge real or curve-fit?")
    print("=" * 64)
    pprint.pprint(res)
