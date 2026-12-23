"""
Central configuration — all tunable parameters in one place.
"""

# ── UTF-8 safety (imported by ~every module, so this runs everywhere) ──────────
# Log lines use unicode glyphs (₹ → — · ✅ ❌). On a non-UTF-8 console (Windows
# cp1252) a bare print() of those crashes the process. GitHub Actions is UTF-8 so
# prod is fine, but this makes the tool crash-proof for ANY entry point (tests,
# local runs, imported use) — not just main.py.
import sys as _sys
for _s in (_sys.stdout, _sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

# ── Trading sessions (IST) ────────────────────────────────────────────────────
# The agent runs 5x per trading day; each session has a distinct role:
SESSIONS = {
    "preopen":   {"utc_hour": 3,  "utc_min": 5,  "ist": "08:35"},   # pre-open macro sweep (no trading)
    "morning":   {"utc_hour": 4,  "utc_min": 5,  "ist": "09:35"},   # market open
    "midday":    {"utc_hour": 6,  "utc_min": 15, "ist": "11:45"},   # midday review
    "afternoon": {"utc_hour": 7,  "utc_min": 45, "ist": "13:15"},   # afternoon positioning
    "intraday_close": {"utc_hour": 9, "utc_min": 45, "ist": "15:15"},  # square off intraday before 3:30 close
    "preclose":  {"utc_hour": 10, "utc_min": 10, "ist": "15:40"},   # post-close: captures full session incl 3:30 close + day rollover
}

# ── Phase durations (trading sessions) ───────────────────────────────────────
# Longer phases = more data = better decisions. We'd rather wait.
EXPLORATION_DAYS   = 7    # raised from 5 → 7 days watching full universe
ANALYSIS_DAYS      = 10   # back to 10 (was 14): analysis is no longer passive —
                          # dry forward-testing + news-learning run daily AND keep
                          # running through paper trading, and paper trades are
                          # richer lessons (real fills + costs). The honest safety
                          # bar is the validation gate, not analysis length.
PAPER_TRADING_DAYS = 30   # raised from 20 → 30 days paper trading before alerting
# After paper trading, agent cycles back to keep signals fresh

# ── Universe — Nifty 100 stocks (CMP filter ≤ ₹5000 applied at runtime) ───────
# Stocks above ₹5000/share are excluded automatically during exploration scoring
# so you never get stuck in a high-priced name with poor position sizing.
MAX_STOCK_PRICE = 5000   # filter applied after first data fetch

NSE_UNIVERSE = [
    # ── Nifty 50 ──────────────────────────────────────────────────────────────
    "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "BHARTIARTL.NS", "ICICIBANK.NS",
    "INFY.NS", "SBIN.NS", "HINDUNILVR.NS", "ITC.NS", "LT.NS",
    "BAJFINANCE.NS", "HCLTECH.NS", "KOTAKBANK.NS", "AXISBANK.NS", "WIPRO.NS",
    "ASIANPAINT.NS", "MARUTI.NS", "NTPC.NS", "ONGC.NS", "TITAN.NS",
    "ULTRACEMCO.NS", "SUNPHARMA.NS", "POWERGRID.NS", "TATASTEEL.NS",
    "ADANIENT.NS", "ADANIPORTS.NS", "JSWSTEEL.NS", "COALINDIA.NS", "NESTLEIND.NS",
    "TECHM.NS", "GRASIM.NS", "TATACONSUM.NS", "BAJAJFINSV.NS", "CIPLA.NS",
    "DRREDDY.NS", "DIVISLAB.NS", "EICHERMOT.NS", "HEROMOTOCO.NS", "APOLLOHOSP.NS",
    "INDUSINDBK.NS", "BRITANNIA.NS", "BPCL.NS", "TRENT.NS", "BEL.NS",
    "SHRIRAMFIN.NS", "HINDALCO.NS", "SBILIFE.NS", "HDFCLIFE.NS", "PIDILITIND.NS",

    # ── Nifty Next 50 (51–100) ────────────────────────────────────────────────
    "SIEMENS.NS", "HAVELLS.NS", "DABUR.NS", "MARICO.NS", "GODREJCP.NS",
    "MUTHOOTFIN.NS", "IDFCFIRSTB.NS", "BANDHANBNK.NS", "PNB.NS", "CANBK.NS",
    "BANKBARODA.NS", "UNIONBANK.NS", "IRCTC.NS", "IRFC.NS", "HAL.NS",
    "ZOMATO.NS", "NYKAA.NS", "PAYTM.NS", "POLICYBZR.NS", "DMART.NS",
    "ABCAPITAL.NS", "MFSL.NS", "LICI.NS", "GICRE.NS", "NIACL.NS",
    "ICICIGI.NS", "HDFCAMC.NS", "NIPPONLIFE.NS", "AAVAS.NS", "HOMEFIRST.NS",
    "CHOLAFIN.NS", "M&MFIN.NS", "BAJAJHLDNG.NS", "PGHH.NS", "COLPAL.NS",
    "EMAMILTD.NS", "VBL.NS", "TATAPOWER.NS", "ADANIGREEN.NS", "ADANIPORTS.NS",
    "NHPC.NS", "SJVN.NS", "RECLTD.NS", "PFC.NS", "GAIL.NS",
    "IOC.NS", "HINDPETRO.NS", "APLAPOLLO.NS", "POLYCAB.NS", "CUMMINSIND.NS",

    # ── User-added stocks (June 2026) — treated identically across all phases ──
    "ANANTRAJ.NS", "ETERNAL.NS", "JIOFIN.NS", "ASHOKLEY.NS", "TMPV.NS",
    "FEDERALBNK.NS", "SWIGGY.NS", "BAJAJFL.NS", "BHEL.NS",
    # (ITC, TATASTEEL, TATAPOWER, PAYTM, BEL already present above)

    # ── Nifty 101–200 expansion (Dec 2026) — more deep-dip opportunities ────────
    # All large/mid-cap, liquid names. The strategy's quality + intact-structure
    # gates still filter these, so expansion widens the opportunity funnel without
    # lowering the bar. Keeps the universe ~liquid (avoids illiquid micro-caps).
    "DLF.NS", "LODHA.NS", "GODREJPROP.NS", "OBEROIRLTY.NS", "PHOENIXLTD.NS",
    "PRESTIGE.NS", "AMBUJACEM.NS", "ACC.NS", "SHREECEM.NS", "DALBHARAT.NS",
    "JSWENERGY.NS", "TORNTPOWER.NS", "ADANIENSOL.NS", "ADANIPOWER.NS",
    "TATAELXSI.NS", "PERSISTENT.NS", "COFORGE.NS", "LTIM.NS", "MPHASIS.NS",
    "OFSS.NS", "KPITTECH.NS", "TATATECH.NS",
    "LUPIN.NS", "AUROPHARMA.NS", "ZYDUSLIFE.NS", "ALKEM.NS", "TORNTPHARM.NS",
    "MANKIND.NS", "BIOCON.NS", "GLENMARK.NS", "LAURUSLABS.NS", "ABBOTINDIA.NS",
    "MAXHEALTH.NS", "FORTIS.NS", "LALPATHLAB.NS",
    "TVSMOTOR.NS", "BAJAJ-AUTO.NS", "MOTHERSON.NS", "BOSCHLTD.NS", "BHARATFORG.NS",
    "MRF.NS", "BALKRISIND.NS", "EXIDEIND.NS",
    "DIXON.NS", "VOLTAS.NS", "BLUESTARCO.NS", "CROMPTON.NS", "WHIRLPOOL.NS",
    "PGEL.NS", "KAYNES.NS",
    "AUBANK.NS", "YESBANK.NS", "IDBI.NS", "INDIANB.NS", "IOB.NS",
    "UCOBANK.NS", "CENTRALBK.NS", "BANKINDIA.NS", "MAHABANK.NS",
    "SRF.NS", "PIIND.NS", "DEEPAKNTR.NS", "AARTIIND.NS", "NAVINFLUOR.NS",
    "TATACHEM.NS", "UPL.NS", "COROMANDEL.NS", "CHAMBLFERT.NS",
    "JINDALSTEL.NS", "SAIL.NS", "NMDC.NS", "VEDL.NS", "NATIONALUM.NS",
    "HINDZINC.NS", "JSL.NS",
    "INDIGO.NS", "CONCOR.NS", "GMRINFRA.NS", "CONTAINER.NS",
    "PETRONET.NS", "IGL.NS", "GUJGASLTD.NS", "MGL.NS", "OIL.NS",
    "PAGEIND.NS", "JUBLFOOD.NS", "UBL.NS", "TATACOMM.NS", "INDUSTOWER.NS",
    "ABFRL.NS", "GODREJAGRO.NS", "BERGEPAINT.NS", "KANSAINER.NS",
    "ASTRAL.NS", "SUPREMEIND.NS", "POLYMED.NS", "SUNDRMFAST.NS",
    "ESCORTS.NS", "ASHOKA.NS", "KALYANKJIL.NS", "TITAGARH.NS", "RVNL.NS",
    "MAZDOCK.NS", "COCHINSHIP.NS", "BDL.NS", "SOLARINDS.NS",
]
# Deduplicate (ADANIPORTS appears in both halves)
NSE_UNIVERSE = list(dict.fromkeys(NSE_UNIVERSE))

FOCUS_STOCK_COUNT = 15   # increased from 12 → wider coverage across sectors

# Concurrent background exploration batches. Each is an independent full-universe
# scan that feeds the perpetual focus-competition pool. More batches = a fresher,
# more diverse candidate pool, at the cost of more scoring CPU per preclose. They
# reuse already-fetched data (no extra network), so 5 stays well under the runner
# timeout. This is the engine that keeps recommendations from ever going stale.
CONCURRENT_BATCH_CAP = 5

# ── Capital & risk ────────────────────────────────────────────────────────────
INITIAL_CAPITAL        = 100_000   # virtual INR
MAX_POSITION_SIZE_PCT  = 0.12      # max 12% per trade (normal market)
MAX_OPEN_POSITIONS     = 6         # 5→6: live data showed abundant signals (46 of
                                   # 60 recent reads were BUY) but capital only ~63%
                                   # deployed — the 5-cap, not selectivity, was the
                                   # bottleneck to reaching 25 validation trades.
                                   # 6×12% = 72% max, still a cash buffer, and the
                                   # drawdown/conviction sizing scales risk down.
MAX_DAILY_LOSS_PCT     = 0.03      # stop all trading if day loss > 3%
# Drawdown-scaled sizing (from the equity peak, not just today). Deliberately
# NEVER halts trading — a hard "stop all new trades" wall can DEADLOCK the tool
# in a losing regime: if it's gone to cash, drawdown can only recover by making
# new trades, which a halt forbids. So instead we only SHRINK size the deeper the
# drawdown, staying defensive while always able to trade back to the peak:
#   >= soft  → half size      >= deep → quarter size (small, but never zero)
# This is regime caution (risk less when the market is beating us), not a
# sunk-cost stop — old losses never block a new trade, they only size it down.
DRAWDOWN_SOFT_PCT      = 0.08      # 8% below peak → half size
DRAWDOWN_DEEP_PCT      = 0.15      # 15% below peak → quarter size (still trading)
MAX_SECTOR_POSITIONS   = 2         # max open positions from the same sector simultaneously

# Max holding period (trading days) per style before a time-based exit. Intraday
# is squared off same day; swing rides a couple of weeks; long-term is a
# fundamentally-driven hold of a couple of months. These make the paper trade's
# behaviour MATCH the horizon the recommendation shows the user.
MAX_HELD_DAYS = {
    "intraday":  1,
    # Mean-reversion (the proven edge) needs TIME to work: the 2yr backtest showed
    # the dip-buy paid best held ~8 weeks (+3.3%/63%). A 10-day hold cut winners off
    # before the recovery — a core reason the tool lost. Give swings ~8 weeks.
    "swing":     40,   # ~8 trading weeks — let the reversion play out
    "long_term": 60,   # ~3 months
}

# Realistic PER-SIDE trading costs as a fraction of turnover — brokerage + STT +
# exchange/SEBI charges + GST + stamp duty + typical slippage, for a discount
# broker on NSE. Delivery (swing/long_term) ≈ 0.15%/side; intraday ≈ 0.07%/side.
# Paper P&L is booked NET of these so the validated edge is the edge YOUR real
# money would actually experience — a 60% win-rate that only exists before costs
# would be a dishonest validation.
TRADE_COST_PCT_SIDE = {
    "intraday":  0.0007,
    "swing":     0.0015,
    "long_term": 0.0015,
}

# ── DEEP-DIP strategy geometry (Oct 2026, from a real daily backtest) ──────────
# After TWO failed live strategies (momentum, then shallow-dip), I fetched 1yr of
# real DAILY data for 29 Nifty-100 stocks and backtested head-to-head. Decisive and
# robust (18/18 parameter combos positive):
#   • momentum (buy strength):           NEGATIVE every variant
#   • shallow dip (5%) + tight stop:     NEGATIVE (what the live tool was doing)
#   • DEEP dip (>=8% below 50d MA) on a non-broken stock (above 80% of 200d MA),
#     WIDE 10% stop, 14% target, hold 30-40 days:  +3.2%/trade, 62% win
# The two things the live tool got wrong: the dip was too shallow (5%) and the stop
# too tight (clipped by the noise of a big dip). Fixed stops/targets as % — ATR
# multipliers were producing stops narrower than the dip itself.
DIP_STOP_PCT    = 0.10     # 10% stop — WIDER than the dip, so noise can't clip it
DIP_TARGET_PCT  = 0.14     # 14% target — recovery back toward/above the mean
# ATR multipliers kept for the fallback path / non-dip signals, but aligned wider.
ATR_STOP_MULTIPLIER    = 2.5
ATR_TARGET_MULTIPLIER  = 3.5
FLAT_STOP_PCT          = 0.04      # fallback if ATR unavailable
FLAT_TARGET_PCT        = 0.05
# Minimum stop DISTANCE as a fraction of price. Low-ATR (quiet) stocks were getting
# stops just 0.1% from entry — inside normal intraday noise, so they were clipped on
# a random tick before the thesis could play out. Floor it so every trade has real
# room; the target scales with the floored stop to preserve ≥2:1 reward:risk.
MIN_STOP_DISTANCE_PCT  = 0.012     # never place a stop tighter than 1.2% from entry

# ── Risk-parity per-trade cap ─────────────────────────────────────────────────
# CRITICAL sizing fix. Position size was purely a % of capital (qty = invest/price),
# which IGNORES stop distance — so a wide-stop trade silently risked far more than a
# tight-stop one (live data: dollar risk ranged ₹4–₹365 per trade, an 85x spread).
# Real risk management fixes the LOSS per trade, not the amount invested: cap each
# trade's risk = (entry − stop) × qty at this fraction of capital, and take the
# smaller of the capital-based and risk-based quantities. This makes every losing
# trade cost roughly the same, so no single wide-stop idea can dominate the book.
MAX_RISK_PER_TRADE_PCT = 0.005  # never risk more than 0.5% of capital on one trade
                                # (binds on wide-stop trades: HOMEFIRST/UNIONBANK type
                                #  risked ₹400-500; this caps them without touching the
                                #  tighter-stop majority — keeps the worst losses smaller)

# ── Volatility regime scaling ─────────────────────────────────────────────────
# Position size and stop width scale with VIX so dollar risk stays constant.
# Normal (VIX < 15): full size. Caution (VIX 15-20): 75%. Danger (VIX >= 20): 50%.
VOL_REGIME_NORMAL_MAX_PCT   = 0.12   # 12% position at normal VIX
VOL_REGIME_CAUTION_MAX_PCT  = 0.09   # 9%  position when VIX 15-20
VOL_REGIME_DANGER_MAX_PCT   = 0.06   # 6%  position when VIX >= 20 (but trade_allowed)
# ATR stop multiplier also widens in high vol (give trades more room to breathe)
VOL_REGIME_CAUTION_ATR_MULT = 1.75   # wider stop when VIX 15-20
VOL_REGIME_DANGER_ATR_MULT  = 2.25   # even wider when VIX 20-25

# Win rate needed before alerting you
# Conservative thresholds — we'd rather wait longer and be right than rush
WIN_RATE_THRESHOLD     = 0.60      # raised from 0.57 — need 60%+ win rate

# ── Post-validation drift monitor ─────────────────────────────────────────────
# Validation must be EARNED CONTINUOUSLY, not once. In the alerting phase the
# rolling win-rate over the last DRIFT_WINDOW_TRADES closed trades is re-checked
# every preclose; if it decays below DRIFT_WR_FLOOR the tool demotes itself back
# to paper_trading (alert_sent=False) — recommendations automatically revert to
# the honest 'practice / not-yet-validated' framing until the edge is re-proven.
DRIFT_WINDOW_TRADES = 20
DRIFT_WR_FLOOR      = 0.45
MIN_TRADES_FOR_SIGNAL  = 25        # raised from 12 — need 25 closed paper trades

# Recommendation validity — how long a rec stays "fresh" after generation
# If price moves more than this % away from entry zone, rec is flagged as STALE
REC_STALE_PRICE_MOVE_PCT = 0.8    # flag if CMP has moved >0.8% from entry midpoint
# Session validity windows (IST) — what each session's recs are valid until
# (i.e. until the NEXT session that regenerates them). Matches the 5-session day.
REC_SESSION_VALID_UNTIL = {
    "preopen":   "09:35 IST",   # pre-open backdrop valid until the morning run
    "morning":   "11:45 IST",   # morning recs valid until midday run
    "midday":    "13:15 IST",   # midday recs valid until afternoon run
    "afternoon": "15:15 IST",   # afternoon recs valid until intraday-close run
    "intraday_close": "15:40 IST",  # intraday square-off valid until preclose run
    "preclose":  "09:35 IST",   # preclose recs valid until next morning (next trading day)
}

# ── Technical indicator parameters ───────────────────────────────────────────
EMA_SHORT    = 9
EMA_LONG     = 21
EMA_TREND    = 50
RSI_PERIOD   = 14
MACD_FAST    = 12
MACD_SLOW    = 26
MACD_SIGNAL  = 9
BB_PERIOD    = 20
BB_STD       = 2
ATR_PERIOD   = 14
VOLUME_MA    = 20
VWAP_ENABLED = True    # computed from intraday ticks

# ── Brain self-improvement ────────────────────────────────────────────────────
# Pattern reliability decays over time if it hasn't been tested recently
PATTERN_DECAY_RATE     = 0.02      # (legacy) kept for back-compat; superseded by half-life
# Recency decay half-life for learned pattern evidence (in days). The accumulated
# wins/losses behind a pattern's reliability halve over this span, so RECENT trade
# outcomes dominate and a pattern that stops working loses its edge instead of
# coasting on old wins. Markets are non-stationary — this keeps learning adaptive.
# ~120 days ≈ 6 months: fast enough to adapt, slow enough to ignore short noise.
PATTERN_DECAY_HALFLIFE_DAYS = 120
MIN_PATTERN_SAMPLES    = 3         # minimum trades before trusting a pattern
CONFIDENCE_FLOOR       = 0.40      # patterns below this are ignored

# Signal scoring thresholds
# ── Selectivity (redesigned Sep 2026) ──────────────────────────────────────────
# 42% of the universe was "actionable" — far too trigger-happy for a tool whose
# edge is weak. A low-edge system must trade only its STRONGEST few setups, not
# half the market. Raised the bar substantially; combined with the far-fewer-but-
# closer-target geometry, the tool now takes fewer, higher-conviction trades.
BUY_SIGNAL_MIN_SCORE   = 6         # dip-buys (the proven edge) score ~6-10; keep the
                                   # bar reachable for them but above weak setups
SELL_SIGNAL_MIN_SCORE  = 8         # shorts are structurally hard on up-drifting
                                   # Nifty-100 (live: SELLs went 2/6, −₹177) — hold
                                   # them to an even higher bar than longs
SIGNAL_SCORE_GAP       = 1.5       # winning side must beat the other, but don't let a
                                   # bearish-market sell_score block a proven dip-buy

# ── Re-analysis early-exit (thesis-break) — HIGH-STAKES, so CONFIRMED not hasty ─
# An open position is cut early ONLY when the tool has leaned against it across
# MULTIPLE sessions, not on a single flip (which is usually noise/whipsaw). This
# mirrors a disciplined trader waiting for confirmation before abandoning a plan.
REVERSAL_CONF_MIN       = 70   # the opposite signal must be this confident to count
REVERSAL_CONFIRM_COUNT  = 3    # need this many opposing sessions in the window…
REVERSAL_WINDOW         = 4    # …out of the last this-many re-analyses
REVERSAL_MIN_HELD_DAYS  = 2    # never reverse-exit in the first N days (entry room)

# ── Price-action thesis cut (the exit that the signal-based reversal can't give) ─
# The confident-opposite-signal reversal above almost never fires, because the same
# entry gates (deep-dip-only, long-bias) that make the strategy work also suppress
# the OPPOSITE signal — so a loser that moves against us just bleeds to its stop.
# This cuts a position whose PRICE has turned decisively against the trade, WITHOUT
# waiting for a signal. CRITICAL TUNING: a dip-BUY is *supposed* to be underwater
# early (you bought a dip; recovery takes days — our winners took 5-24 days). So the
# cut must NOT strangle a developing dip-recovery like the old stale-stop did. It
# only fires when the loss is both DEEP (most of the way to the stop) AND still
# trending against us — i.e. the thesis is genuinely failing, not just maturing.
PRICE_CUT_MIN_HELD_DAYS   = 3     # give a dip real time to start recovering first
PRICE_CUT_STOP_FRACTION   = 0.70  # only cut once price has given back >=70% of the way to the stop
PRICE_CUT_ADVERSE_TREND   = 1.5   # AND price still trending this % against us over the window…
PRICE_CUT_TREND_DAYS      = 5     # …measured over this many recent sessions
# Shorts (SELL) have no recovery edge and fight the market's up-drift, so cut them a
# touch sooner — a smaller give-back toward the stop is enough.
PRICE_CUT_STOP_FRACTION_SELL = 0.55

# ── Hard loss-cut (minimise losses) ─────────────────────────────────────────────
# A SECOND, simpler safety net alongside the trend-based price-cut above. The
# deep-dip stop is a WIDE 10% (so noise can't clip a maturing recovery), but a trade
# that is already down this much AND past the grace days is very unlikely to be the
# edge working — it's a loser bleeding toward the full stop. Cut it here near -6%
# instead of giving back the remaining ~4% to the 10% stop. Deliberately set BELOW
# the 10% stop but ABOVE the typical dip (~8%), and gated on held-days, so it trims
# give-back on genuine failures without strangling a dip that's still recovering.
HARD_LOSS_CUT_PCT       = 0.06   # cut a BUY once down ~6% from entry (past grace days)
HARD_LOSS_CUT_MIN_DAYS  = 3      # …but never in the first N days (dip needs room)

# ── Target extension (let strong winners run past the fixed target) ─────────────
# A fixed target leaves money on the table when a winner is still trending hard.
# When price reaches the target WITH strong momentum intact, push the target out
# (and the trailing stop protects the locked-in gain), so the biggest moves are
# ridden instead of cut at the first target.
TARGET_EXTEND_ENABLED     = True
TARGET_EXTEND_STEP_PCT    = 0.05  # push the target this much further (of entry) each extension
TARGET_EXTEND_MAX_TIMES   = 3     # cap extensions so it can't chase forever

# ── (REMOVED) Time-decayed stop on stale losers ────────────────────────────────
# These drove the "stale-loser stop tightening" that the data proved was net
# harmful (trades it touched went 0-for-9, −₹832; see paper_trader._update_trailing
# _stops). The rule is gone; the constants are retained as no-ops only so any
# external reference does not error. Do NOT reintroduce tightening on drawdown —
# a trade needs room to breathe; strangling it on noise guarantees a shakeout.
STALE_LOSS_START_DAY       = 999   # (disabled — effectively never)
STALE_LOSS_TIGHTEN_PER_DAY = 0.0   # (disabled)

# ── News RSS feeds ────────────────────────────────────────────────────────────
NEWS_FEEDS = [
    "https://www.moneycontrol.com/rss/latestnews.xml",
    "https://economictimes.indiatimes.com/markets/rssfeeds/1977021557.cms",
    "https://www.business-standard.com/rss/markets-106.rss",
    "https://www.livemint.com/rss/markets",
]

POSITIVE_WORDS = [
    "surge", "rally", "gain", "profit", "beat", "upgrade", "buy", "bullish",
    "record", "growth", "strong", "positive", "rise", "soar", "breakout",
    "outperform", "expansion", "revenue", "dividend", "acquisition", "partnership",
    "order", "wins", "approval", "launch", "robust", "recovery",
]
NEGATIVE_WORDS = [
    "fall", "drop", "loss", "miss", "downgrade", "sell", "bearish", "weak",
    "decline", "crash", "concern", "risk", "debt", "cut", "layoff",
    "underperform", "contraction", "penalty", "probe", "fraud", "recall",
    "resign", "investigation", "default", "write-off", "slowdown",
]

# ── File paths ────────────────────────────────────────────────────────────────
BRAIN_DIR           = "brain"
STATE_FILE          = "brain/state.json"
STOCK_DATA_FILE     = "brain/stock_data.json"
NEWS_FILE           = "brain/news_sentiment.json"
PATTERN_FILE        = "brain/patterns.json"
PAPER_TRADES_FILE   = "brain/paper_trades.json"
BRAIN_DECISIONS_FILE= "brain/decisions.json"
DAILY_LOG_FILE      = "brain/daily_log.json"
DASHBOARD_FILE        = "docs/index.html"
STRATEGY_REPORT       = "STRATEGY_REPORT.md"
RECOMMENDATIONS_FILE  = "brain/recommendations.json"
