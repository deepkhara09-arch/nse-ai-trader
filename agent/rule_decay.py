"""
Rule-decay monitor — does each rule the tool relies on ACTUALLY add edge, or is it
noise (or actively hurting)?  (Idea adapted from tredye-noti's rule-decay report.)

The tool stacks many conditions on a trade: deep-dip, quality-gate pass, MTF
alignment, favourable sector momentum, bullish market mood, high confidence, a
favourable Monte-Carlo grade, etc. It's easy to BELIEVE each one helps. The honest
test is to split the closed trades by whether each condition was TRUE or FALSE at
entry and compare the win-rate / average return of the two groups. If "rule TRUE"
doesn't beat "rule FALSE" by more than the noise (a standard-error band), the rule
is not pulling its weight and is a candidate to drop or down-weight.

This never changes a trade. It only MEASURES, from the real closed-trade record, and
reports an honest verdict per rule — including "not enough data yet" when the sample
is too small to tell (which, early on, is the truthful answer).

No LLM, no network. Reads brain/paper_trades.json. Stdlib only.
"""

import json
import math
import statistics
from typing import Callable, Dict, List, Optional, Tuple

PAPER_FILE = "brain/paper_trades.json"
MIN_PER_GROUP = 5   # need at least this many trades on EACH side to judge a rule


def _won(t: dict) -> bool:
    return bool(t.get("won", t.get("pnl", 0) > 0))


def _ret(t: dict) -> float:
    return float(t.get("pnl_pct", 0) or 0)


# ── The rules to test. Each maps a closed trade -> True/False/None (None = N/A). ──
# A rule returning None for a trade excludes that trade from the rule's test (e.g. a
# field that didn't exist when the trade was taken).
def _rule_defs() -> Dict[str, Callable[[dict], Optional[bool]]]:
    def em(t, k, default=None):
        return (t.get("entry_market", {}) or {}).get(k, default)

    return {
        "mtf_aligned":        lambda t: (em(t, "mtf_alignment") == "aligned")
                                        if em(t, "mtf_alignment") is not None else None,
        "sector_tailwind":    lambda t: (em(t, "sector_momentum") > 0)
                                        if em(t, "sector_momentum") is not None else None,
        "low_internal_conflict": lambda t: (em(t, "opposing_ratio") < 0.4)
                                        if em(t, "opposing_ratio") is not None else None,
        "bullish_market_mood": lambda t: (em(t, "mood") == "bullish")
                                        if em(t, "mood") is not None else None,
        "high_confidence_80+": lambda t: (float(t["confidence"]) >= 80)
                                        if t.get("confidence") is not None else None,
        "quality_gate_pass":  lambda t: bool(t["quality_pass"])
                                        if t.get("quality_pass") is not None else None,
        "mc_favourable":      lambda t: (t.get("mc_grade") in ("strong", "favourable"))
                                        if t.get("mc_grade") not in (None, "n/a") else None,
        "is_BUY":             lambda t: t.get("action") == "BUY",
    }


def _std_err_diff(a: List[float], b: List[float]) -> float:
    """Standard error of the difference in means (for the significance band)."""
    def var(x):
        return statistics.pvariance(x) if len(x) > 1 else 0.0
    na, nb = len(a), len(b)
    if na == 0 or nb == 0:
        return float("inf")
    return math.sqrt(var(a) / na + var(b) / nb)


def _verdict(d_mean: float, se: float) -> str:
    """Judge the edge of a rule from the mean-return difference vs its noise band."""
    if se == float("inf"):
        return "n/a"
    z = d_mean / se if se > 0 else (0.0 if d_mean == 0 else math.copysign(9, d_mean))
    if z >= 2:    return "strong edge"
    if z >= 1:    return "likely helps"
    if z <= -2:   return "HURTING — drop it"
    if z <= -1:   return "likely hurts"
    return "no measurable edge"


def analyse(closed_trades: Optional[List[dict]] = None) -> dict:
    """Split every closed trade by each rule and compare the two groups.
    Returns a per-rule report with win-rates, mean returns, the difference, and an
    honest verdict (or 'not enough data')."""
    if closed_trades is None:
        try:
            closed_trades = json.load(open(PAPER_FILE, encoding="utf-8")).get("closed_trades", [])
        except Exception:
            closed_trades = []

    rules = _rule_defs()
    out = {"total_trades": len(closed_trades), "rules": {}}
    for name, fn in rules.items():
        yes, no = [], []
        for t in closed_trades:
            try:
                v = fn(t)
            except Exception:
                v = None
            if v is True:
                yes.append(t)
            elif v is False:
                no.append(t)
        if len(yes) < MIN_PER_GROUP or len(no) < MIN_PER_GROUP:
            out["rules"][name] = {"status": "not enough data",
                                  "n_true": len(yes), "n_false": len(no)}
            continue
        yr = [_ret(t) for t in yes]; nr = [_ret(t) for t in no]
        d_mean = statistics.mean(yr) - statistics.mean(nr)
        se = _std_err_diff(yr, nr)
        out["rules"][name] = {
            "status": "measured",
            "n_true": len(yes), "n_false": len(no),
            "win_true":  round(sum(1 for t in yes if _won(t)) / len(yes) * 100, 0),
            "win_false": round(sum(1 for t in no if _won(t)) / len(no) * 100, 0),
            "avg_ret_true":  round(statistics.mean(yr), 2),
            "avg_ret_false": round(statistics.mean(nr), 2),
            "edge_pp": round(d_mean, 2),   # mean-return advantage when the rule is TRUE
            "verdict": _verdict(d_mean, se),
        }
    return out


def excursion_summary(closed_trades: Optional[List[dict]] = None) -> dict:
    """MFE/MAE insight: how far trades ran FOR us (max favourable) vs AGAINST us (max
    adverse) before closing. Reveals whether stops are too tight or targets too close.
      • winners with large MAE  → stops nearly shook us out of winners (give more room)
      • winners with MFE >> exit → left profit on the table (targets too close / extend)
      • losers with small MFE    → thesis was wrong fast (entries, not exits, to fix)
    Only trades that recorded watermarks (mfe_pct/mae_pct) count."""
    if closed_trades is None:
        try:
            closed_trades = json.load(open(PAPER_FILE, encoding="utf-8")).get("closed_trades", [])
        except Exception:
            closed_trades = []
    tr = [t for t in closed_trades if t.get("mfe_pct") is not None and t.get("mae_pct") is not None]
    if len(tr) < 3:
        return {"status": "not enough data", "n": len(tr)}
    wins = [t for t in tr if _won(t)]
    losses = [t for t in tr if not _won(t)]
    def avg(xs, k):
        vals = [t.get(k, 0) for t in xs]
        return round(statistics.mean(vals), 2) if vals else None
    return {
        "status": "measured", "n": len(tr),
        "win_avg_mfe": avg(wins, "mfe_pct"),   "win_avg_mae": avg(wins, "mae_pct"),
        "loss_avg_mfe": avg(losses, "mfe_pct"), "loss_avg_mae": avg(losses, "mae_pct"),
        "win_avg_exit": avg(wins, "pnl_pct"),
        # how much of the favourable move winners actually captured (exit / MFE)
        "capture_ratio": (round(avg(wins, "pnl_pct") / avg(wins, "mfe_pct"), 2)
                          if wins and avg(wins, "mfe_pct") else None),
    }


if __name__ == "__main__":
    import pprint
    print("--- excursion (MFE/MAE) ---")
    pprint.pprint(excursion_summary())
    r = analyse()
    print("=" * 64)
    print(f"RULE-DECAY MONITOR — {r['total_trades']} closed trades")
    print("=" * 64)
    for name, info in r["rules"].items():
        if info["status"] != "measured":
            print(f"  {name:24s} {info['status']} (true={info['n_true']} false={info['n_false']})")
        else:
            print(f"  {name:24s} edge {info['edge_pp']:+.2f}pp | "
                  f"win {info['win_true']:.0f}% vs {info['win_false']:.0f}% | {info['verdict']}")
