import os
import subprocess

def _get_secret(secret_name: str) -> str:
    """Fetch secret from environment variable (Cloud Run mounts secrets as env vars).
    Falls back to gcloud for local dev if env var not found."""
    # Cloud Run mounts secrets as environment variables
    env_var = secret_name.upper().replace("-", "_")
    if env_var in os.environ:
        return os.environ[env_var]

    # Fallback to gcloud for local dev
    try:
        result = subprocess.run(
            ["gcloud", "secrets", "versions", "access", "latest", f"--secret={secret_name}",
             f"--project={os.environ.get('GCP_PROJECT_ID', 'nifty-dashboard-kg2026')}"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass

    # If all else fails, raise error
    raise ValueError(f"Secret not found: {secret_name} (env var: {env_var})")

GCP_PROJECT_ID = os.environ.get("GCP_PROJECT_ID", "nifty-dashboard-kg2026")
KITE_API_KEY = _get_secret("kite-api-key")
KITE_API_SECRET = _get_secret("kite-api-secret")
KITE_REDIRECT_URL = _get_secret("kite-redirect-url")
DASHBOARD_PASSWORD = _get_secret("dashboard-password")
SESSION_SECRET = _get_secret("session-secret")

# Optional (os.environ.get, not os.environ[...]) - unlike the required Kite/GCP
# credentials above, a missing key here degrades gracefully (see
# app.services.market_regime_ai) rather than crashing the whole app's boot -
# this feature is purely informational, not load-bearing for any real trade.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")

# Stoxkart (SMC Group broker) - Phase 1: login + read-only account view only
# (positions/holdings/funds), no order placement yet - see app.stoxkart_client
# and app.services.stoxkart_account. A second, separate real broker account
# alongside Zerodha. Optional (os.environ.get, not os.environ[...]) so the
# app still boots fine before these are configured - same graceful-
# degradation posture as ANTHROPIC_API_KEY.
STOXKART_API_KEY = os.environ.get("STOXKART_API_KEY")
STOXKART_API_SECRET = os.environ.get("STOXKART_API_SECRET")

SESSION_COOKIE_NAME = "nifty_dash_session"
SESSION_MAX_AGE_SECONDS = 30 * 24 * 60 * 60  # 30 days

# NIFTY 50 constituents as NSE tradingsymbols (for kite.quote() as "NSE:<symbol>").
# NSE reconstitutes this index periodically (typically twice a year) - verify this list
# against the latest NSE index circular (niftyindices.com) before relying on it, and
# update here if it drifts.
NIFTY50_SYMBOLS = [
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
    "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL",
    "CIPLA", "COALINDIA", "DIVISLAB", "DRREDDY", "EICHERMOT",
    "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HEROMOTOCO",
    "HINDALCO", "HINDUNILVR", "ICICIBANK", "ITC", "INDUSINDBK",
    "INFY", "JSWSTEEL", "KOTAKBANK", "LT", "LTIM",
    "M&M", "MARUTI", "NESTLEIND", "NTPC", "ONGC",
    "POWERGRID", "RELIANCE", "SBILIFE", "SHRIRAMFIN", "SBIN",
    "SUNPHARMA", "TCS", "TATACONSUM", "TATAMOTORS", "TATASTEEL",
    "TECHM", "TITAN", "TRENT", "ULTRACEMCO", "WIPRO",
]

# NIFTY 50 index quote itself, batched into the same equity quote call so we
# get the current index level for free alongside the 50 constituent quotes.
NIFTY_INDEX_KEY = "NSE:NIFTY 50"

# Intraday breadth timeframes -> lookback minutes. "1d" (previous close) is
# handled separately since it needs no historical API call.
TIMEFRAMES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60}
# How much PCR needs to have moved over a given window (see
# pcr_calc.classify_pcr_change_signal / /api/pcr/by-timeframe) to count as a
# real directional shift rather than noise - PCR typically sits in the
# 0.5-1.5 range, so 0.01 is a fairly small, sensitive bar.
PCR_CHANGE_SIGNAL_THRESHOLD = float(os.environ.get("PCR_CHANGE_SIGNAL_THRESHOLD", "0.01"))
# Approximate NIFTY 50 free-float weights (%), for estimating each stock's
# point contribution to the index move. NSE publishes exact weights monthly
# at niftyindices.com and rebalances periodically - these are ballpark
# figures that WILL drift; verify/update before trusting contribution numbers
# for anything beyond a rough sense of what's moving the index.
NIFTY50_WEIGHTS = {
    "HDFCBANK": 13.0, "RELIANCE": 9.5, "ICICIBANK": 8.0, "INFY": 5.7,
    "BHARTIARTL": 4.0, "ITC": 3.8, "LT": 3.6, "TCS": 3.5,
    "AXISBANK": 3.1, "KOTAKBANK": 2.8, "SBIN": 2.6, "BAJFINANCE": 2.5,
    "HINDUNILVR": 2.1, "M&M": 2.0, "MARUTI": 1.7, "SUNPHARMA": 1.6,
    "HCLTECH": 1.5, "TITAN": 1.4, "ULTRACEMCO": 1.3, "TATAMOTORS": 1.3,
    "ONGC": 1.2, "NTPC": 1.2, "POWERGRID": 1.1, "ASIANPAINT": 1.1,
    "BAJAJFINSV": 1.1, "ADANIPORTS": 1.0, "COALINDIA": 1.0, "NESTLEIND": 0.9,
    "WIPRO": 0.9, "JSWSTEEL": 0.9, "ADANIENT": 0.9, "TATASTEEL": 0.8,
    "INDUSINDBK": 0.8, "GRASIM": 0.8, "HINDALCO": 0.8, "TECHM": 0.8,
    "CIPLA": 0.7, "DRREDDY": 0.7, "EICHERMOT": 0.6, "APOLLOHOSP": 0.6,
    "DIVISLAB": 0.6, "HDFCLIFE": 0.6, "SBILIFE": 0.6, "BAJAJ-AUTO": 0.6,
    "HEROMOTOCO": 0.5, "BEL": 0.5, "SHRIRAMFIN": 0.5, "TATACONSUM": 0.5,
    "TRENT": 0.5, "LTIM": 0.5,
}

# Refresh cadence for the in-memory breadth/PCR cache.
MARKET_DATA_REFRESH_SECONDS = 10

# Refresh cadence for the news feed cache. Deliberately much slower than
# market data - headlines don't turn over every 10s, and hitting these
# public RSS feeds / NSE's API too often risks getting rate-limited or
# blocked.
NEWS_REFRESH_SECONDS = 300
NEWS_MAX_ITEMS = 60
# (display name, RSS URL) - general market/business headlines, not
# NIFTY50-specific (NSE corporate announcements below cover that angle).
NEWS_RSS_FEEDS = [
    ("Economic Times", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Moneycontrol", "https://www.moneycontrol.com/rss/marketreports.xml"),
    ("Business Standard", "https://www.business-standard.com/rss/markets-106.rss"),
    ("LiveMint", "https://www.livemint.com/rss/markets"),
]

# --- Order safety limits (hard, not runtime-editable) ---
# Symbols allowed to be traded through the order bot. Defaults to the NIFTY 50 list;
# narrow this down if you only intend to trade a subset.
ALLOWED_ORDER_SYMBOLS = set(NIFTY50_SYMBOLS)
MAX_ORDER_QTY = int(os.environ.get("MAX_ORDER_QTY", "10"))
MAX_ORDER_VALUE_INR = float(os.environ.get("MAX_ORDER_VALUE_INR", "50000"))
ORDER_CONFIRM_TOKEN_TTL_SECONDS = 60

# Hard ceiling on futures order size, independent of whatever the VWAP
# strategy is configured to trade - a bug in the strategy's own sizing logic
# still can't exceed this many lots in a single order.
MAX_FUTURES_LOTS_PER_TRADE = int(os.environ.get("MAX_FUTURES_LOTS_PER_TRADE", "3"))

# Kite rejects plain MARKET orders on NFO outright ("Market orders without
# market protection are not allowed via API") - every NFO order this app
# places is transparently converted to a LIMIT order banded this percentage
# around the live price instead (see order_service.validate_order), which
# satisfies that requirement while still behaving like a protected market
# order - near-certain fill at close to the live price, just capped against
# an extreme/illiquid print. NSE F&O's own tick size, for rounding the
# computed limit price to a price Kite will actually accept.
NFO_MARKET_PROTECTION_PCT = float(os.environ.get("NFO_MARKET_PROTECTION_PCT", "0.01"))
NFO_TICK_SIZE = 0.05

# --- Stoxkart order safety limits (separate account, separate limits - not
# inherited from the Kite ones above; the real account balance confirmed
# 2026-09-01 is Rs.~1.04L, a fraction of what the Kite limits were tuned
# for, so these default far more conservatively rather than reusing them) ---
STOXKART_MAX_LOTS_PER_TRADE = int(os.environ.get("STOXKART_MAX_LOTS_PER_TRADE", "1"))
STOXKART_ORDER_CONFIRM_TOKEN_TTL_SECONDS = 60
# Same NFO market-protection reasoning as NFO_MARKET_PROTECTION_PCT/
# NFO_TICK_SIZE above - unverified against a real Stoxkart order yet
# (see app.services.stoxkart_order_service), kept as a separate constant in
# case Stoxkart's own circuit/tick behavior turns out to need different
# tuning than Kite's once a real order is actually placed.
STOXKART_NFO_MARKET_PROTECTION_PCT = float(os.environ.get("STOXKART_NFO_MARKET_PROTECTION_PCT", "0.01"))
STOXKART_NFO_TICK_SIZE = 0.05

# --- VWAP double-crossover strategy (NIFTY current-month future) ---
# Off by default - must be explicitly enabled from the UI. Independent of the
# dry_run flag: test with strategy_enabled=true + dry_run=true (simulated)
# before ever turning dry_run off.
STRATEGY_LOTS_PER_TRADE = int(os.environ.get("STRATEGY_LOTS_PER_TRADE", "1"))
# Real position size now comes from available margin AND the trade's own
# stop distance (see vwap_strategy.compute_dynamic_lots) - sized so the
# trade's real max loss (if the stop is hit) comes out to ~STRATEGY_RISK_PCT
# of available margin, the standard "risk a fixed % per trade" rule (1-2% is
# the common range) - NOT a flat capital-allocation percentage, which would
# only approximate a risk target as a side effect of whatever the stop-loss
# % happens to be at the time, and drift if that ever changes. Kept only as
# the fallback when margin data can't be resolved at all (a Kite API
# hiccup), so a data-availability gap blocks a trade's SIZE, never blocks it
# entirely. Briefly lowered to 0.01 on 2026-07-27, reverted the same day back
# to 0.02 - CREDIT_RISK_PCT is its own separate constant (also 0.02) so a
# future change here doesn't also shrink Credit spread's sizing, which was
# already rounding down to close to 1 lot at 2% and would mostly skip
# entries entirely (lots -> 0) if it shared a lower figure.
STRATEGY_RISK_PCT = float(os.environ.get("STRATEGY_RISK_PCT", "0.02"))
# Widened from 3 - the tighter buffer was getting clipped by ordinary
# intraday noise/whipsaw (many stop-losses were losing only ~1 point),
# taking a real loss on setups that would otherwise have gone on to hit
# target. See backtest results from 2026-07-05 (13/30 trades stopped out,
# avg loss -15.4 pts vs avg win +21.4 pts on option premium - a materially
# worse than 1:2 realized ratio, partly explained by theta decay eating into
# gains that take longer to develop than losses do to trigger).
STRATEGY_STOPLOSS_BUFFER_POINTS = float(os.environ.get("STRATEGY_STOPLOSS_BUFFER_POINTS", "6"))
# Cap on detect_signals()'s underlying-based stop ONLY (chart display, on
# the future's own points scale) - no longer used for the real premium exit
# (see STRATEGY_MAX_STOPLOSS_PCT below, which replaced it there).
STRATEGY_MAX_STOPLOSS_POINTS = float(os.environ.get("STRATEGY_MAX_STOPLOSS_POINTS", "15"))
# A cap on the REAL position's stop distance (entry premium to stop premium -
# see vwap_strategy.compute_premium_stop_loss), as a PERCENTAGE of entry
# premium rather than a flat points value. A flat points cap (this used to be
# STRATEGY_MAX_STOPLOSS_POINTS = 15 here too) means wildly different risk as
# a fraction of the trade depending on which option got selected that day -
# 15 points is ~10% on a 150-premium option but ~35-40% on a 40-premium one,
# purely from which strike/expiry the delta band happened to land on, not
# from any actual view on the trade. A percentage cap keeps that consistent
# across trades - the tradeoff is a cheap option now gets a tighter POINTS
# stop (more likely to get clipped by ordinary noise) and an expensive one a
# looser one (more rupee risk per trade).
STRATEGY_MAX_STOPLOSS_PCT = float(os.environ.get("STRATEGY_MAX_STOPLOSS_PCT", "0.20"))
# The structural stop anchor (the option's own confirmed swing low - see
# compute_premium_stop_loss) previously sat EXACTLY at that swing low, no
# room at all - a candle that merely touches the same level without truly
# breaking it would still stop the trade out. This buffer places the stop
# a few points BELOW the swing low instead, on the premium's own points
# scale (unlike STRATEGY_STOPLOSS_BUFFER_POINTS above, which is on the
# underlying's points scale and ~40x smaller in relative terms - not
# reusable here). Still subject to the STRATEGY_MAX_STOPLOSS_PCT cap, so a
# wide swing low doesn't get even wider from this buffer stacking on top.
STRATEGY_PREMIUM_SWING_BUFFER_POINTS = float(os.environ.get("STRATEGY_PREMIUM_SWING_BUFFER_POINTS", "2.5"))
# Target = entry +/- this multiple of the stop distance (on the underlying's
# price, same basis as the stop-loss). Tightened from 2 (1:2) to 1.5 (1:1.5)
# - a bought option's premium decays with time (theta) the whole way, so a
# target that takes longer to reach gives decay more time to erode the gain;
# a closer target resolves faster, keeping more of the intended edge.
STRATEGY_TARGET_RR_RATIO = float(os.environ.get("STRATEGY_TARGET_RR_RATIO", "1.5"))
STRATEGY_MAX_TRADES_PER_DAY = int(os.environ.get("STRATEGY_MAX_TRADES_PER_DAY", "5"))
# A signal only fires if its candle's volume is at least this multiple of
# the rolling average volume (STRATEGY_VOLUME_AVG_WINDOW candles) - filters
# out low-conviction breakouts on thin volume.
STRATEGY_VOLUME_SURGE_MULTIPLIER = float(os.environ.get("STRATEGY_VOLUME_SURGE_MULTIPLIER", "1.2"))
STRATEGY_VOLUME_AVG_WINDOW = int(os.environ.get("STRATEGY_VOLUME_AVG_WINDOW", "20"))
# The "surge" check sums volume across this many trailing 1-minute candles
# (the rejection candle itself + the ones just before it) rather than
# judging conviction off a single candle in isolation - NIFTY futures
# volume is naturally lumpy minute-to-minute (a lot of order flow clusters
# right at 5-min marks), so a single quiet minute can wrongly block a
# genuinely real move (confirmed directly: 2026-07-16 10:41 touched/
# rejected/closed correctly but that one candle's volume was ~12x under
# the bar, even though price went on to run from 24150 to 24190 by 10:55).
# The rolling average (STRATEGY_VOLUME_AVG_WINDOW) is still per-candle, so
# it's scaled up by this window size for a fair sum-vs-sum comparison.
# Widened from 3 to 5 after comparing both against real 2026-07 data via
# run_backtest: 5 gave the same win rate/trade count as 3 but +~1 point
# total (a marginally better entry on one trade), with no downside - a
# genuine, if small-sample, improvement.
STRATEGY_VOLUME_SURGE_WINDOW_CANDLES = int(os.environ.get("STRATEGY_VOLUME_SURGE_WINDOW_CANDLES", "5"))
# A breakout only fires if the underlying's close is within this many points
# of VWAP at that moment - VWAP anchors to the whole day from market open,
# so on a day that gapped/ran hard from the open it lags far behind price
# (SMA(20) tracks much more closely), and the [VWAP, SMA] zone's rejection-
# candle touch ends up governed almost entirely by SMA, with VWAP satisfied
# only because price is already far away from it. Checked directly against
# every real live entry so far (2026-07-08 through 2026-07-15): all 4 fired
# 39-71 points from VWAP (1.6-3.6x a typical single 5-min candle's own
# range, ~20-25 points) and all 4 lost - buying/selling this extended from
# VWAP is buying into a move that's already run, with real reversion risk
# back toward VWAP. 25 is roughly one typical candle's worth of movement.
STRATEGY_MAX_VWAP_DISTANCE_POINTS = float(os.environ.get("STRATEGY_MAX_VWAP_DISTANCE_POINTS", "25"))
# ...UNLESS the bias-timeframe ADX at that exact moment is already at or
# above this - a genuinely strong, sustained trend (as opposed to a
# borderline one that only just cleared TREND_STRATEGY_MIN_ADX) explains why
# price has drifted far from VWAP on its own, so the distance cap above is
# skipped entirely rather than blocking what's likely a real continuation.
# Checked directly against the 3 real "far from VWAP" trades so far: the one
# loser sat at ADX 23.2 (barely trending), the two winners at 44.8 and 51.6
# (clearly strong trends) - 35 sits in the middle of that gap.
STRATEGY_STRONG_TREND_ADX = float(os.environ.get("STRATEGY_STRONG_TREND_ADX", "0"))
# Bias timeframe (VWAP/SMA20 alignment) and entry timeframe (pullback/
# rejection-candle/breakout timing) - see detect_signals' docstring for the
# full pattern. Deliberately two different granularities, same split SMC
# already uses (bias_timeframe/entry_timeframe): the bias needs to be a
# steady, higher-timeframe read (not whipsawing every 1-minute candle),
# while the actual entry trigger wants to be as precise as possible.
STRATEGY_BIAS_TIMEFRAME = os.environ.get("STRATEGY_BIAS_TIMEFRAME", "5m")
STRATEGY_ENTRY_TIMEFRAME = os.environ.get("STRATEGY_ENTRY_TIMEFRAME", "1m")
# SMA(period) alongside VWAP forms the bias zone: LONG bias requires price
# closing above BOTH VWAP and SMA(period) on the bias timeframe, SHORT
# requires below both. Replaces the old EMA-trend/slope filter entirely -
# two independent reference lines agreeing is a cleaner "is this a real
# trend" read than one EMA's slope was.
STRATEGY_SMA_PERIOD = int(os.environ.get("STRATEGY_SMA_PERIOD", "20"))
# 2026-08-10: additionally requires VWAP AND SMA to both be sloping in the
# bias's own direction (see compute_bias_series' require_slope param) before
# a bias counts as real, not just price technically sitting on the right
# side of both lines while they're flat/still catching up (the exact
# "close 1.9 points below a barely-moving SMA" case a real trade got
# stopped out on). Was backtest-only until a real 10-day/4-variant
# comparison showed it live: 2 trades/100% win rate/+11.8 pts vs the
# baseline's 4 trades/75%/+8.9 pts - small sample, but a real, direct
# improvement, so flipped on for the live strategy.
STRATEGY_REQUIRE_SLOPE = os.environ.get("STRATEGY_REQUIRE_SLOPE", "true").lower() == "true"
STRATEGY_SLOPE_LOOKBACK_CANDLES = int(os.environ.get("STRATEGY_SLOPE_LOOKBACK_CANDLES", "3"))
STRATEGY_SLOPE_MIN_POINTS = float(os.environ.get("STRATEGY_SLOPE_MIN_POINTS", "1.0"))
# IST, "HH:MM" - new entries only fire within this window: skips the first 15
# minutes after the 09:15 open (opening noise) and the last 15 minutes before
# the 15:30 close (closing volatility, and too late to matter before EOD
# square-off anyway).
STRATEGY_ENTRY_WINDOW_START = os.environ.get("STRATEGY_ENTRY_WINDOW_START", "09:30")
STRATEGY_ENTRY_WINDOW_END = os.environ.get("STRATEGY_ENTRY_WINDOW_END", "15:15")
# IST, "HH:MM" - hold-until-EOD positions are squared off at this time even if
# the stop-loss hasn't hit. Kept a bit before the 15:30 close for latency.
STRATEGY_EOD_SQUAREOFF_TIME = os.environ.get("STRATEGY_EOD_SQUAREOFF_TIME", "15:15")
# Once an open position's unrealized profit reaches this multiple of its
# initial risk (entry-to-stop distance), the OPTION's own stop starts
# trailing its most recent confirmed swing low instead of the original fixed
# level (see compute_swing_low_trailing_stop) - the fixed target stops
# applying once trailing engages.
STRATEGY_TRAIL_TRIGGER_R = float(os.environ.get("STRATEGY_TRAIL_TRIGGER_R", "1.0"))
# Market-wide directional bias gate (app.services.market_bias): the VWAP
# strategy is only allowed to act on a LONG signal when PCR and the
# Advance/Decline ratio both read bullish, or a SHORT signal when both read
# bearish - anything else (they disagree, or sit in the neutral band)
# means stand aside regardless of what VWAP itself signals.
STRATEGY_BULLISH_PCR_MIN = float(os.environ.get("STRATEGY_BULLISH_PCR_MIN", "1.1"))
# A/D ratio simply above/below 1.0 (more advances than declines, or the
# reverse) - not a wider band like PCR's, per direct instruction.
STRATEGY_BULLISH_AD_RATIO_MIN = float(os.environ.get("STRATEGY_BULLISH_AD_RATIO_MIN", "1.0"))
STRATEGY_BEARISH_PCR_MAX = float(os.environ.get("STRATEGY_BEARISH_PCR_MAX", "0.80"))
STRATEGY_BEARISH_AD_RATIO_MAX = float(os.environ.get("STRATEGY_BEARISH_AD_RATIO_MAX", "1.0"))
# Loop cadence for candle-detection + position/stop-loss/EOD monitoring.
STRATEGY_LOOP_SECONDS = 20
# A close attempt (stop-loss/trail/target/EOD) places a real order but does
# NOT immediately assume it filled - "placed" only means Kite accepted it,
# not that a LIMIT order actually executed (see straddle_strategy's own
# STRADDLE_CLOSE_GRACE_PERIOD_SECONDS for the real incident this class of
# constant guards against). This many seconds is given for a close
# attempt's order to actually fill before checking again.
STRATEGY_CLOSE_GRACE_PERIOD_SECONDS = int(os.environ.get("STRATEGY_CLOSE_GRACE_PERIOD_SECONDS", "45"))
# If a close attempt's order still hasn't filled after the grace period, the
# stale/unfilled one is cancelled and a fresh one submitted (up to this many
# times total) - NOT an unbounded retry loop. Once this cap is hit, the
# position is marked as needing manual intervention and the strategy stops
# touching it entirely until a human clears it.
STRATEGY_MAX_CLOSE_ATTEMPTS = int(os.environ.get("STRATEGY_MAX_CLOSE_ATTEMPTS", "3"))

# --- ORB (Opening Range Breakout) strategy (NIFTY current-month future) ---
# Off by default - must be explicitly enabled from the UI, independent of the
# dry_run flag - same safety posture as the VWAP strategy above.
# Minutes from market open (09:15) that define the opening range - the
# breakout level this strategy actually trades off. A wider range than the
# 15-minute one already drawn on the NIFTY spot chart display, by design:
# fewer, higher-conviction breakouts, entry realistically can't happen before
# 09:45.
ORB_RANGE_MINUTES = int(os.environ.get("ORB_RANGE_MINUTES", "30"))
ORB_LOTS_PER_TRADE = int(os.environ.get("ORB_LOTS_PER_TRADE", "1"))
# Extra room beyond the opening range level for the chart's dashed-line
# stop-loss display (underlying's own points scale) - the actual position
# exit runs on the option's own premium regardless (see ORB_MAX_STOPLOSS_POINTS).
ORB_STOPLOSS_BUFFER_POINTS = float(os.environ.get("ORB_STOPLOSS_BUFFER_POINTS", "3"))
# A cap on the stop distance (entry premium to stop premium). Unlike VWAP,
# there's no pullback swing to anchor a tighter stop to - a breakout's
# initial stop is simply this flat cap below entry (see
# vwap_strategy.compute_premium_stop_loss, called with swing_low=None).
ORB_MAX_STOPLOSS_POINTS = float(os.environ.get("ORB_MAX_STOPLOSS_POINTS", "15"))
ORB_TARGET_RR_RATIO = float(os.environ.get("ORB_TARGET_RR_RATIO", "1.5"))
ORB_MAX_TRADES_PER_DAY = int(os.environ.get("ORB_MAX_TRADES_PER_DAY", "4"))
# A breakout candle only fires if its volume is at least this multiple of the
# rolling average volume (ORB_VOLUME_AVG_WINDOW candles) - the ONLY
# confirmation filter beyond the level break itself (no EMA trend/slope
# filter, unlike VWAP - the breakout is meant to be the signal on its own).
ORB_VOLUME_SURGE_MULTIPLIER = float(os.environ.get("ORB_VOLUME_SURGE_MULTIPLIER", "1.2"))
ORB_VOLUME_AVG_WINDOW = int(os.environ.get("ORB_VOLUME_AVG_WINDOW", "20"))
# IST, "HH:MM" - new entries only fire up to this time (skips the last 15
# minutes before close). The window START isn't a separate constant - it's
# derived as market open + ORB_RANGE_MINUTES (09:45 by default), since a
# breakout of a range that hasn't finished forming yet isn't meaningful.
ORB_ENTRY_WINDOW_END = os.environ.get("ORB_ENTRY_WINDOW_END", "15:15")
ORB_EOD_SQUAREOFF_TIME = os.environ.get("ORB_EOD_SQUAREOFF_TIME", "15:15")
# Once an open position's unrealized premium profit reaches this multiple of
# its initial risk, its stop starts trailing the option's own most recent
# confirmed swing low since entry instead (see
# vwap_strategy.compute_swing_low_trailing_stop) - identical mechanism to
# VWAP, just its own separate trigger constant.
ORB_TRAIL_TRIGGER_R = float(os.environ.get("ORB_TRAIL_TRIGGER_R", "1.0"))
# Loop cadence for candle-detection + position/stop-loss/EOD monitoring.
ORB_LOOP_SECONDS = 20
# See STRATEGY_CLOSE_GRACE_PERIOD_SECONDS/STRATEGY_MAX_CLOSE_ATTEMPTS above -
# identical fill-verification/bounded-retry mechanism, ORB's own constants.
ORB_CLOSE_GRACE_PERIOD_SECONDS = int(os.environ.get("ORB_CLOSE_GRACE_PERIOD_SECONDS", "45"))
ORB_MAX_CLOSE_ATTEMPTS = int(os.environ.get("ORB_MAX_CLOSE_ATTEMPTS", "3"))

# --- ORB Credit Spread Mode (optional) ---
# DISABLED - causing app hang on startup. Re-enable after fixing strategy loop.
# Toggle between buy-to-open (default, current ORB behavior) and sell-to-open
# (credit spreads). When enabled:
# - LONG signal: Sell PUT + Buy protective CALL (put spread)
# - SHORT signal: Sell CALL + Buy protective PUT (call spread)
ORB_CREDIT_MODE = False  # os.environ.get("ORB_CREDIT_MODE", "false").lower() == "true"
# Spread width in points (distance between sold leg and protective hedge)
ORB_CREDIT_SPREAD_WIDTH = float(os.environ.get("ORB_CREDIT_SPREAD_WIDTH", "100"))
# Profit target as percentage of collected credit (e.g., 0.6 = 60% of entry credit)
ORB_CREDIT_PROFIT_TARGET_PCT = float(os.environ.get("ORB_CREDIT_PROFIT_TARGET_PCT", "0.6"))
# Max loss per spread in points (absolute max loss when protective hedge is breached)
ORB_CREDIT_MAX_LOSS_POINTS = float(os.environ.get("ORB_CREDIT_MAX_LOSS_POINTS", "19"))

# --- SMC (Smart Money Concepts / ICT) strategy (NIFTY current-month future) ---
# Off by default - must be explicitly enabled from the UI, independent of the
# dry_run flag - same safety posture as VWAP/ORB above.
# Two timeframes: BIAS (structure - liquidity pools, BOS/CHoCH, the dealing
# range/premium-discount split) and ENTRY (the actual order-block/FVG retest
# and confirmation candle) - a genuinely different shape from VWAP/ORB, which
# only ever look at one timeframe.
SMC_BIAS_TIMEFRAME = os.environ.get("SMC_BIAS_TIMEFRAME", "15m")
SMC_ENTRY_TIMEFRAME = os.environ.get("SMC_ENTRY_TIMEFRAME", "5m")
# How many calendar days of bias-timeframe history to fetch for structure
# detection (swing points, liquidity pools, BOS/CHoCH, dealing range) -
# restricting this to "today only" left SMC structurally blind for a chunk
# of the morning (at 09:30 there's exactly one completed 15m candle, nowhere
# near enough to have a real swing point). Real ICT practice uses higher-
# timeframe history for structure and only the entry timeframe for timing -
# SMC_ENTRY_TIMEFRAME candles (see fetch_today_candles) stay today-only,
# only this bias side gets the longer window.
SMC_BIAS_LOOKBACK_DAYS = int(os.environ.get("SMC_BIAS_LOOKBACK_DAYS", "10"))
# Two swing highs (or lows) within this % of each other count as "equal
# highs/lows" - an obvious liquidity pool (a cluster of stops), one of the
# two pool types this strategy sweeps (the other is the prior day's
# high/low).
SMC_EQUAL_LEVEL_TOLERANCE_PCT = float(os.environ.get("SMC_EQUAL_LEVEL_TOLERANCE_PCT", "0.05"))
# A liquidity sweep must close back on the right side of the pool within
# this many candles (including the wick-through candle itself) - a "sweep
# and reject" needs to actually reject promptly, not just eventually drift
# back.
SMC_SWEEP_LOOKBACK_CANDLES = int(os.environ.get("SMC_SWEEP_LOOKBACK_CANDLES", "3"))
# How many entry-TF candles after the bias-TF CHoCH to keep watching for a
# retest of the order block/FVG zone before giving up on that setup.
SMC_RETEST_WINDOW_CANDLES = int(os.environ.get("SMC_RETEST_WINDOW_CANDLES", "12"))
SMC_LOTS_PER_TRADE = int(os.environ.get("SMC_LOTS_PER_TRADE", "1"))
# A cap on the stop distance (entry premium to stop premium) - the initial
# stop is derived from the order block/FVG's far edge (a real underlying
# price level), converted to premium terms via the option's own entry delta
# (see smc_strategy.compute_structure_stop_loss), then tightened to this cap
# same as VWAP/ORB.
SMC_MAX_STOPLOSS_POINTS = float(os.environ.get("SMC_MAX_STOPLOSS_POINTS", "15"))
SMC_TARGET_RR_RATIO = float(os.environ.get("SMC_TARGET_RR_RATIO", "1.5"))
SMC_TRAIL_TRIGGER_R = float(os.environ.get("SMC_TRAIL_TRIGGER_R", "1.0"))
SMC_MAX_TRADES_PER_DAY = int(os.environ.get("SMC_MAX_TRADES_PER_DAY", "4"))
SMC_ENTRY_WINDOW_START = os.environ.get("SMC_ENTRY_WINDOW_START", "09:30")
SMC_ENTRY_WINDOW_END = os.environ.get("SMC_ENTRY_WINDOW_END", "15:15")
SMC_EOD_SQUAREOFF_TIME = os.environ.get("SMC_EOD_SQUAREOFF_TIME", "15:15")
# Loop cadence for candle-detection + position/stop-loss/EOD monitoring.
SMC_LOOP_SECONDS = 20
# See STRATEGY_CLOSE_GRACE_PERIOD_SECONDS/STRATEGY_MAX_CLOSE_ATTEMPTS above -
# identical fill-verification/bounded-retry mechanism, SMC's own constants.
SMC_CLOSE_GRACE_PERIOD_SECONDS = int(os.environ.get("SMC_CLOSE_GRACE_PERIOD_SECONDS", "45"))
SMC_MAX_CLOSE_ATTEMPTS = int(os.environ.get("SMC_MAX_CLOSE_ATTEMPTS", "3"))

# --- Intraday history sampler (NIFTY spot/breadth/PCR/max-OI charts) ---
# How often this ticks - matched to market_data's own 15s refresh cadence
# rather than the once-a-minute Firestore write this used to be, since the
# NIFTY spot candle now needs several sub-minute readings to build a real
# open/high/low/close (see intraday_history._update_nifty_spot_accumulator) -
# breadth/PCR/max-OI are still only computed and written once a minute
# actually completes, so this doesn't multiply Firestore writes.
INTRADAY_SAMPLE_SECONDS = 15

# --- Options pricing (Black-Scholes) ---
# India short-term risk-free rate proxy - flag if you want a different figure.
RISK_FREE_RATE = float(os.environ.get("RISK_FREE_RATE", "0.065"))

# Target delta band for weekly option strike selection: only strikes whose
# computed delta falls in this band are eligible at all (PE deltas are
# negative - the band is applied to the absolute value for puts).
STRATEGY_DELTA_MIN = float(os.environ.get("STRATEGY_DELTA_MIN", "0.30"))
STRATEGY_DELTA_MAX = float(os.environ.get("STRATEGY_DELTA_MAX", "0.40"))
STRATEGY_DELTA_TARGET = (STRATEGY_DELTA_MIN + STRATEGY_DELTA_MAX) / 2
# Among strikes that clear the delta band above, VWAP additionally requires
# the live premium to be at most this - a cheap option is fine (no floor),
# but delta alone doesn't rule out an expensive one (that also depends on
# time-to-expiry/volatility), and a much pricier contract both deploys more
# capital and (via STRATEGY_MAX_STOPLOSS_PCT) risks more rupees per trade
# than intended. A hard ceiling, not a tie-break - if nothing in the delta
# band is also priced at or below this, no trade fires that tick (see
# options_selector.select_strike_from_prices). VWAP-specific: ORB/SMC don't
# pass this, so they're unaffected.
STRATEGY_PREMIUM_MAX = float(os.environ.get("STRATEGY_PREMIUM_MAX", "90"))

# --- Short straddle strategy (NIFTY ATM, sell-to-open) ---
# Completely separate from the VWAP strategy above - own enable flag, own
# position state, own backtest. Sells (writes) both a CE and PE at the
# strike nearest to spot. Unlike the VWAP strategy, which only ever BUYS
# options (loss capped at the premium paid), writing options carries large/
# undefined loss potential on whichever side moves against it - bounded only
# by the roll-then-stop-loss logic below, not by the position's own structure.
# Off by default - must be explicitly enabled from the UI, same as the VWAP
# strategy, independent of the dry_run flag.
STRADDLE_LOTS_PER_TRADE = int(os.environ.get("STRADDLE_LOTS_PER_TRADE", "1"))
# Roll to a freshly-selected nearest-ATM strike once the cost to buy back
# both legs rises to this multiple of the credit originally collected
# (1.2 = the position is down 20% of the credit received).
STRADDLE_ROLL_LOSS_MULTIPLE = float(os.environ.get("STRADDLE_ROLL_LOSS_MULTIPLE", "1.2"))
# Hard stop - close the whole position and do not re-enter for the rest of
# the day once the cost to buy back both legs reaches this multiple of the
# credit collected (2.0 = lost 100% of the credit, i.e. it now costs 2x what
# was collected to close). This is the actual bound on the loss for a given
# straddle - the roll above alone does not cap it on a single fast move.
STRADDLE_STOPLOSS_MULTIPLE = float(os.environ.get("STRADDLE_STOPLOSS_MULTIPLE", "2.0"))
# IST, "HH:MM" - a still-open position is only force-squared-off at this
# time on its OWN expiry day (see straddle_strategy._manage_straddle) - any
# other day it's left open overnight for real theta runway, same reasoning
# CREDIT_EOD_SQUAREOFF_TIME already uses.
STRADDLE_EOD_SQUAREOFF_TIME = os.environ.get("STRADDLE_EOD_SQUAREOFF_TIME", "15:15")
STRADDLE_LOOP_SECONDS = 20
# Iron Condor trades a further-dated contract for real multi-day theta
# runway (mirrors CREDIT_MIN_DAYS_TO_EXPIRY's own reasoning) instead of the
# current week's soon-to-expire chain.
STRADDLE_MIN_DAYS_TO_EXPIRY = int(os.environ.get("STRADDLE_MIN_DAYS_TO_EXPIRY", "6"))
# Self-healing: once EITHER short leg's live delta drifts to this level (up
# from its own entry band of IRON_CONDOR_SHORT_DELTA_MIN/MAX = 0.25-0.35),
# the WHOLE structure is closed and re-entered fresh at current spot - real
# professional Iron Condor management (not invented - see
# straddle_strategy._check_delta_adjustment's docstring): a delta-based
# trigger catches a leg getting tested EARLY, before the old net-cost-based
# roll (STRADDLE_ROLL_LOSS_MULTIPLE, now retired for Iron Condor) would have
# fired. Re-centering BOTH sides (not just the tested one) deliberately -
# rolling only the tested side resets its delta but leaves the untested side
# wherever it drifted to, skewing the position's net delta rather than
# rebalancing it. Continuous delta-hedging with futures was considered and
# rejected - the same research flags it as impractical for retail (real
# transaction costs, needs multiple adjustments a day near expiry). Capped
# at one adjustment per position - see adjustments_made on the position
# itself.
IRON_CONDOR_ADJUST_DELTA = float(os.environ.get("IRON_CONDOR_ADJUST_DELTA", "0.45"))
# A close attempt (stop-loss/roll/EOD) places real orders but does NOT
# immediately assume they filled - "placed" only means Kite accepted the
# order, not that a LIMIT order actually executed (a real incident: an
# illiquid far-OTM leg's banded LIMIT order sat pending, so the position
# never actually cleared, and the strategy kept blindly re-submitting a
# fresh close attempt every tick - ~25 times over 10 minutes - since nothing
# ever told it the previous attempt hadn't filled). This many seconds is
# given for a close attempt's orders to actually fill before checking again.
STRADDLE_CLOSE_GRACE_PERIOD_SECONDS = int(os.environ.get("STRADDLE_CLOSE_GRACE_PERIOD_SECONDS", "45"))
# If a close attempt's orders still haven't all filled after the grace
# period, the stale/unfilled ones are cancelled and a fresh attempt is made
# (up to this many times total) - NOT an unbounded retry loop. Once this cap
# is hit, the position is marked as needing manual intervention and the
# strategy stops touching it entirely until a human clears it - the hard
# safety net that would have prevented the real incident above.
STRADDLE_MAX_CLOSE_ATTEMPTS = int(os.environ.get("STRADDLE_MAX_CLOSE_ATTEMPTS", "3"))
# IST, "HH:MM" - the daily entry decision only fires inside this window
# (market open to the EOD squareoff time above) - unlike the VWAP strategy,
# which gates entries via detect_signals()'s own entry_window_start/end,
# nothing previously stopped the straddle's single daily regime check from
# firing (and placing a real order) at any hour if entered_today happened to
# be false, including well outside market hours.
# Was "09:15" (market open) - moved to "09:30" per user request, matching
# VWAP/SMC's own STRATEGY_ENTRY_WINDOW_START/SMC_ENTRY_WINDOW_START default:
# the first 15 minutes are the noisiest part of the session (still forming
# the opening range, ADX/IV Rank readings least settled), so waiting a beat
# before committing to a regime classification and a real short-premium
# position is consistent with how the other three strategies already treat
# that same window.
STRADDLE_ENTRY_WINDOW_START = os.environ.get("STRADDLE_ENTRY_WINDOW_START", "09:30")
# Shared across every strategy that opens a NEW options position (VWAP,
# ORB, SMC, Straddle/Iron Condor) - rolls forward to next week's expiry
# instead of the nearest one when the nearest is within this many days of
# expiring (1 = skips both expiry day itself and the day before). An
# expiring-that-soon contract has little to no time value left, its
# delta/premium behavior gets erratic (gamma effects the app's delta-based
# stop-loss math assumes are small get much larger right near expiry), and
# far-OTM strikes are often too thin to have a live quote yet. A roll
# (re-centering an existing Straddle/Iron Condor position) goes through the
# same entry functions, so it rolls forward too - sensible, since rolling
# INTO an even-more-expiring contract isn't what you'd want.
OPTIONS_MIN_DAYS_TO_EXPIRY = int(os.environ.get("OPTIONS_MIN_DAYS_TO_EXPIRY", "1"))

# --- Market regime filter (gates which structure, if any, the straddle
# strategy's daily entry uses) ---
# ADX(14) on the NIFTY future's daily candles: >= this counts as "trending",
# in which case the day is skipped entirely regardless of volatility - a
# trend risks losing more on the wrong side of a short premium position than
# theta can make back. Below this counts as "range-bound" (20-25 is treated
# as still range-bound, not trending, per the gray-zone rule).
MARKET_REGIME_ADX_HIGH_THRESHOLD = float(os.environ.get("MARKET_REGIME_ADX_HIGH_THRESHOLD", "25"))
# IV Rank proxy: India VIX's percentile over the trailing lookback window
# (rank = (today's VIX - window min) / (window max - window min) * 100),
# since fetching NIFTY's own historical option-chain IV isn't practical.
# >= this counts as "moderate/high" (still-decent premium, worth selling a
# straddle); below it, premium is thin (an Iron Condor's defined risk suits
# thin premium/range-bound conditions better than a naked straddle).
MARKET_REGIME_IV_RANK_LOOKBACK_DAYS = int(os.environ.get("MARKET_REGIME_IV_RANK_LOOKBACK_DAYS", "365"))
MARKET_REGIME_IV_RANK_THRESHOLD = float(os.environ.get("MARKET_REGIME_IV_RANK_THRESHOLD", "40"))

# Was the mirror-image regime filter for VWAP/ORB/SMC's live entry gate
# (breakout/momentum entries, not straddle's mean-reversion one) - added
# after the 2026-07-09 incident (both VWAP and ORB got stopped out the same
# afternoon while NIFTY's daily ADX was ~17.5), then REMOVED as a live gate
# on 2026-07-17 after three independent backtests (the original 8-combo
# filter grid search, a focused ADX-on/off A/B, then a repeat over a wider
# 8-trading-day window) all found it net-negative - ADX-off consistently
# won on both win rate and net points, not just trade count. Kept only as
# the reference threshold drawn on the live chart's ADX pane (see
# align_adx_to_candles's callers) so it's still visible for context, even
# though nothing gates on it anymore.
TREND_STRATEGY_MIN_ADX = float(os.environ.get("TREND_STRATEGY_MIN_ADX", "22"))

# How many calendar days of bias-timeframe candles the chart's ADX pane
# draws from (see vwap_strategy.fetch_recent_candles/align_adx_to_candles),
# for VWAP/ORB (SMC already fetches this many days for its own structure
# detection - see SMC_BIAS_LOOKBACK_DAYS). Wilder's ADX never resets in a
# real charting platform (Zerodha etc.) - it's one continuous smoothed
# series, already "seeded" from a session's first candle. Feeding it only
# today's candles would force every display through a ~2h20m blind window
# before ADX(14) can produce any reading at all - confirmed directly against
# a real missed 2026-07-16 09:35 breakout that a Zerodha chart would have
# already read as trending. This lookback carries Wilder's smoothing across
# the day boundary instead, same as any real chart.
TREND_ADX_LOOKBACK_DAYS = int(os.environ.get("TREND_ADX_LOOKBACK_DAYS", "10"))

# --- Risk control: auto-pause NEW entries after a losing streak (see
# app.services.risk_control) ---
# Combined across all four strategies (VWAP/ORB/SMC/Straddle), not
# per-strategy - the most recent N closed trades, regardless of which
# strategy closed them, being ALL losses trips the pause. Deliberately
# lighter than the manual kill switch (app.routers.orders): this only blocks
# NEW entries, never closing an already-open position - the manual kill
# switch's full stop (blocking exits too) caused two real stuck-position
# incidents this session (2026-07-09, 2026-07-10) when it was active while a
# Straddle/Iron Condor position needed its EOD close.
RISK_CONTROL_CONSECUTIVE_LOSS_LIMIT = int(os.environ.get("RISK_CONTROL_CONSECUTIVE_LOSS_LIMIT", "2"))
# Same 24h default as the manual kill switch, for consistency - can be lifted
# early via /api/risk-control/deactivate, same as the kill switch's own
# manual override.
RISK_CONTROL_PAUSE_SECONDS = int(os.environ.get("RISK_CONTROL_PAUSE_SECONDS", str(24 * 60 * 60)))

# Combined daily loss limit - KILL SWITCH at ₹5,000 loss per day
# Once today's realized P&L across all strategies drops below -₹5,000,
# new entries pause for the rest of the day (still never blocks closing
# an already-open position). With ₹3,00,000 margin: 5,000/3,00,000 = 1.67%
RISK_CONTROL_DAILY_LOSS_LIMIT_PCT = float(os.environ.get("RISK_CONTROL_DAILY_LOSS_LIMIT_PCT", "0.0167"))

# --- Signal staleness: refuse to act on a detected signal once it's this
# old (see vwap_strategy.is_signal_stale, shared by VWAP/ORB/SMC) ---
# Found via a real 2026-07-20 incident: an SMC SHORT signal detected at
# 09:30 got blocked by the consecutive-loss auto-pause above at 10:15, then
# - because the dedup check only tracks "have I already acted on this exact
# signal", not "is it still fresh" - the pause lifting later let the
# strategy enter on that SAME 09:30 signal at 12:45, over 3 hours after the
# setup that justified it. The market had already moved on; it lost -15.2
# points. The loop already ticks every *_LOOP_SECONDS (20s), so a signal
# still unacted-on after several minutes means something (a pause, a stale
# in-flight check) delayed it well past its own relevance, not that it's
# about to be caught on the next tick - safer to drop it than trade a setup
# that's no longer the current market.
SIGNAL_MAX_STALENESS_MINUTES = float(os.environ.get("SIGNAL_MAX_STALENESS_MINUTES", "3"))

# Credit Spread's own staleness allowance, separate from the shared
# SIGNAL_MAX_STALENESS_MINUTES above. The 10-minute default built for the
# other, immediate-entry strategies was dropping most real Credit signals
# before they were even looked at - 30 of 2026-07-24..2026-08-24's 50 real
# signals were lost this way (back when entry was additionally gated on OI-
# level confirmation - see the 2026-08-24 removal note on
# CREDIT_OI_LEVEL_MAX_DISTANCE_POINTS below). Real measured gaps (detected-
# signal-time to actually-evaluated-time) across those 30: 15.8-331.3 min,
# mostly NOT a processing lag but _check_for_entry_signal returning early
# whenever a position is already open or CREDIT settings.max_trades_per_day
# is hit (see vwap_credit_strategy.py) - by the time Credit frees up,
# detect_signals' "latest" signal is often long past. 20 minutes (a same-
# order-of-magnitude bump) only rescued 2 of those 30; 45 minutes covers 14
# of 30 while still rejecting the >1hr-stale tail this check exists to
# catch. This still applies post-OI-removal: an open position can hold for
# days, during which any signal that fires goes unseen until it closes.
CREDIT_SIGNAL_MAX_STALENESS_MINUTES = float(os.environ.get("CREDIT_SIGNAL_MAX_STALENESS_MINUTES", "5"))

# --- Iron Condor (the market-regime filter's "thin premium" alternative to
# the naked straddle above) ---
# Short strikes target this delta (magnitude) - further OTM than the
# straddle's ATM legs; defined risk comes from the long wings below, not
# from this band alone. Raised 2026-07-23 from 0.10-0.20 (target 0.15, the
# original "15-20 delta" conservative condor convention) to 0.25-0.35
# (target 0.30) for more premium per trade - a deliberate tradeoff, since
# this also raises the probability the short strike actually gets tested
# (roughly 2-3x that of the old, further-OTM band), pushing this structure's
# risk character somewhat closer to the naked Straddle's, even though the
# regime filter still treats it as the "thin premium, lower-risk" fallback.
IRON_CONDOR_SHORT_DELTA_MIN = float(os.environ.get("IRON_CONDOR_SHORT_DELTA_MIN", "0.25"))
IRON_CONDOR_SHORT_DELTA_MAX = float(os.environ.get("IRON_CONDOR_SHORT_DELTA_MAX", "0.35"))
IRON_CONDOR_SHORT_DELTA_TARGET = (IRON_CONDOR_SHORT_DELTA_MIN + IRON_CONDOR_SHORT_DELTA_MAX) / 2
# The protective long wings sit this many strikes further OTM than the short
# strikes - this distance is what actually bounds the position's max loss
# (unlike the naked straddle, which has none), so this is the single most
# important number in the whole structure.
IRON_CONDOR_WING_STRIKES_AWAY = int(os.environ.get("IRON_CONDOR_WING_STRIKES_AWAY", "2"))
IRON_CONDOR_LOTS_PER_TRADE = int(os.environ.get("IRON_CONDOR_LOTS_PER_TRADE", "1"))

# --- VWAP Credit Spread strategy (real orders - see vwap_credit_strategy.py) ---
# Reuses the VWAP strategy's own signal (bias + pullback/rejection entry, see
# vwap_strategy.detect_signals) unchanged, but flips the trade from buying an
# option by delta to selling a directional, defined-risk credit spread: a
# LONG signal sells a bull put spread, a SHORT signal sells a bear call
# spread (see options_selector.select_credit_spread_strikes) - same
# protective wing width as the Iron Condor above (IRON_CONDOR_WING_STRIKES_
# AWAY), reused as-is since "how wide to protect" is the same question
# regardless of which side of the chain it's asked on.
# Fallback lot count ONLY, used when compute_dynamic_lots can't resolve
# live margin data (see vwap_strategy.compute_dynamic_lots and
# vwap_credit_strategy._enter_position) - real sizing is risk-based off the
# spread's own defined max loss, same as VWAP, not a flat lot count.
CREDIT_LOTS_PER_TRADE = int(os.environ.get("CREDIT_LOTS_PER_TRADE", "0"))
# Its own risk-pct, deliberately separate from STRATEGY_RISK_PCT (VWAP's own,
# lowered to 0.01 on 2026-07-27) - Credit spread's risk-based lot count was
# already rounding down to close to 1 lot at 2%, so sharing VWAP's lower
# figure would push it to 0 most of the time (skipping nearly every real
# entry) rather than sizing down.
# Raised 2026-07-29 from 0.02 to 0.09, a deliberate user decision (not a
# backtested finding) - at 2%, real available margin (~Rs.1.2L that day)
# couldn't cover even 1 lot's FULL theoretical max loss (sizing intentionally
# uses the full max loss, not the smaller delta-based-stop estimate, because
# this strategy now holds positions overnight/multi-day and the stop can't be
# relied on to fire before a gap - see estimate_risk_at_stop's own docstring).
# 9% targets 2 lots at that day's margin/spread economics (~Rs.10,809 at risk
# per trade at full max loss) - both of those figures will drift day to day
# with spot/strikes/IV, so this percentage should be revisited if margin or
# typical spread width changes materially, not treated as permanently tuned.
# Max loss per trade: ₹3,750 (not per lot, per trade)
# ₹3,750 / ₹950 per lot = ~4 lots max
# With ₹3,00,000 margin: 3,750 / 3,00,000 = 1.25% per trade
CREDIT_RISK_PCT = float(os.environ.get("CREDIT_RISK_PCT", "0.0125"))
CREDIT_BIAS_TIMEFRAME = os.environ.get("CREDIT_BIAS_TIMEFRAME", "5m")
CREDIT_ENTRY_TIMEFRAME = os.environ.get("CREDIT_ENTRY_TIMEFRAME", "1m")
CREDIT_MAX_TRADES_PER_DAY = int(os.environ.get("CREDIT_MAX_TRADES_PER_DAY", "5"))
# Rolls the contract this strategy trades forward past the CURRENT week,
# onto next week's - much higher than the shared OPTIONS_MIN_DAYS_TO_EXPIRY
# (which only skips the last day or two for every other caller). A same-day-
# only version of this strategy (2026-07 real trades + a modeled backtest
# across 86 of VWAP's own signals) lost money on the exact signal set VWAP
# itself profits on, and the diagnostic reason was structural: every trade
# exited same-day, so theta never had room to actually work. Next week's
# contract gives ~7-11 days of runway instead of the ~1-4 the current week
# often has left, and was verified to also modestly improve the credit/width
# ratio (more time value fattens both legs a bit unevenly in the seller's
# favor) - see vwap_credit_strategy.py's module docstring for the full
# redesign this enables (multi-day hold, OI-level entry gate, gamma tie-
# break, max-loss-based sizing).
CREDIT_MIN_DAYS_TO_EXPIRY = int(os.environ.get("CREDIT_MIN_DAYS_TO_EXPIRY", "0"))
# Short strike targets this delta (magnitude). Lowered 2026-07-26 from
# 0.30-0.40 (target 0.35, tuned for the same-day-only version above) to
# 0.20-0.30 (target 0.25) for the multi-day hold this contract now uses -
# a position that can't react to an overnight gap needs more margin of
# safety than one that's flattened every afternoon. Checked numerically
# against next week's contract: 0.25 sits at a genuine middle ground
# (credit/width ~22%, between a more conservative 0.15-0.20's ~16% and the
# old 0.30-0.40 band's ~32%) while keeping max loss LOWER than the old band
# (the short leg sits further from the wing). Widening the wing instead of
# lowering delta was tested and found to make the ratio WORSE, not better
# (the wing's own value shrinks faster than the width it adds) - so the wing
# width (IRON_CONDOR_WING_STRIKES_AWAY) is deliberately left alone here.
CREDIT_SHORT_DELTA_MIN = float(os.environ.get("CREDIT_SHORT_DELTA_MIN", "0.20"))
CREDIT_SHORT_DELTA_MAX = float(os.environ.get("CREDIT_SHORT_DELTA_MAX", "0.30"))
CREDIT_SHORT_DELTA_TARGET = (CREDIT_SHORT_DELTA_MIN + CREDIT_SHORT_DELTA_MAX) / 2
# Credit Spread's own protective-wing distance, independent of the shared
# IRON_CONDOR_WING_STRIKES_AWAY above (see options_selector.
# select_credit_spread_strikes's wing_strikes_away param) - added 2026-08-24
# so Credit's wing can be tuned without touching Iron Condor's. At 50-point
# NIFTY strike spacing there are only two realistic values near the current
# one: 2 strikes (100pt width, the same as Iron Condor, ~22% credit/width)
# or 1 strike (50pt width) - there's no integer strike count that lands on
# an exact ratio target, so pick by comparing actual modeled backtest
# results at each value rather than assuming.
CREDIT_WING_STRIKES_AWAY = int(os.environ.get("CREDIT_WING_STRIKES_AWAY", "2"))
# REMOVED 2026-08-24: CREDIT_OI_SWEEP_LOOKBACK_CANDLES and
# CREDIT_OI_CONFIRMATION_MAX_WAIT_MINUTES used to gate entry on price
# resolving against the OI level below before a trade was allowed - real
# event history showed that gate was the strategy's single biggest source of
# attrition (50 real signals reached the pending stage over a month, only 1
# became an actual trade), so it was removed rather than further tuned. The
# OI level itself is still computed and attached to each entry as advisory
# context (see vwap_credit_strategy._check_for_entry_signal) - only the
# max-distance constant below is still used, for picking a level realistic
# enough to be worth logging.
#
# The single highest-OI strike can sit far enough from spot that it isn't a
# meaningful reference point - a real 2026-07-27 signal's snapshotted
# support level was 235 points away (more than that day's entire 143-point
# range). summarize_oi_by_strike walks down the OI ranking until it finds a
# strike within this many points of spot, rather than blindly taking the
# single highest-OI strike regardless of distance - 150 is close to a
# typical NIFTY day's full range, so a level further out than this isn't a
# realistic same-day reference anyway.
CREDIT_OI_LEVEL_MAX_DISTANCE_POINTS = float(os.environ.get("CREDIT_OI_LEVEL_MAX_DISTANCE_POINTS", "150"))
# Hard stop - close (buy back) the whole spread once the SHORT LEG'S OWN
# current delta (recomputed live each tick from its live premium - see
# vwap_credit_strategy.current_short_leg_delta) reaches this FIXED level,
# regardless of what delta it was originally sold at. Delta approximates
# probability of expiring ITM, so this only triggers once the underlying
# has genuinely moved toward threatening the strike - unlike a flat
# premium-cost multiple (the more common convention, but one that can't
# tell a real directional move against the position apart from the same
# cost rise caused by a pure IV/vega swing with no underlying move at all).
# 0.50 = ATM - a universal, meaningful line (50/50 odds of finishing ITM,
# and the point of maximum gamma, where the option starts behaving almost
# like the underlying itself) rather than a multiple of the entry delta.
# Was CREDIT_STOP_DELTA_MULTIPLE (2x entry delta) until 2026-07-24 - that
# only coincidentally landed near ATM for the current 0.20-0.30 entry band;
# a higher entry delta would have pushed the stop trigger PAST ATM (e.g.
# 0.35 entry x 2 = 0.70), riding well into the danger zone before exiting -
# a fixed ATM line doesn't have that problem regardless of entry delta.
CREDIT_STOP_ATM_DELTA = float(os.environ.get("CREDIT_STOP_ATM_DELTA", "0.50"))
# Second, independent stop trigger added 2026-08-24 (see vwap_credit_
# strategy.decide_exit_reason) - closes the spread once its cost to close
# has risen this many points above entry_credit, regardless of what the
# delta stop above says. Unlike the delta stop, this CAN fire on a pure
# IV/vega premium spike with no real underlying move (the exact false-stop
# failure mode the delta stop was built to avoid) - a blunter backstop
# layered on top, not a replacement.
#
# Value chosen by sweeping 15-30 through the modeled backtest
# (2026-07-24..2026-08-24, 65 real signals) and checking against the
# REALISTIC trade set (i.e. after applying max_trades_per_day=2 - the extra
# signals beyond that cap are never actually traded live, so improvements
# that only show up in the uncapped set are noise). Findings: 15-18 are
# tight enough to catch 2 real trades mid-swing and flip them from winners
# to losers - net WORSE than no cap at all (capped total_points 214 vs
# 259.6 baseline at 15). 19 is the lowest value that never does that in this
# sample (capped total_points identical to baseline, 259.6) while still
# tightening the uncapped tail (190.0 vs 174.6 baseline) for any trade that
# manages to exceed the daily cap in the future. 20-30 bind even less often
# and converge to the same result. Picked 19 as the tightest value with no
# observed downside, not because it measurably improves on the realistic
# trade set today - re-check against real credit_events after real trading
# days accumulate rather than trusting this modeled sweep indefinitely.
CREDIT_MAX_LOSS_POINTS = float(os.environ.get("CREDIT_MAX_LOSS_POINTS", "19"))
# Take profit once this fraction of the credit collected has been captured
# (cost to close has decayed to (1 - this) of the entry credit) - a defined-
# risk credit spread's max profit is capped at the credit itself, so unlike
# VWAP's R-multiple target there's nothing to multiply; the standard
# professional credit-spread rule of thumb is to close at 50-70% of max
# profit rather than hold for the last few points into expiry, where gamma
# risk near the money rises sharply for little remaining reward.
CREDIT_PROFIT_TARGET_PCT = float(os.environ.get("CREDIT_PROFIT_TARGET_PCT", "0.30"))
# IST, "HH:MM" - a still-open position is squared off at this time ONLY on
# its own expiry day (see vwap_credit_strategy._manage_open_position), even
# if neither the stop nor the profit target has been hit - a real, deliberate
# close rather than relying on cash-settlement math. On any other day the
# position is simply left open overnight - this is what actually lets the
# multi-day hold happen; squaring off unconditionally every day (the
# original behavior here) is exactly what left theta no room to work.
CREDIT_EOD_SQUAREOFF_TIME = os.environ.get("CREDIT_EOD_SQUAREOFF_TIME", "15:10")
CREDIT_LOOP_SECONDS = 20
# A close attempt (stop_loss/profit_target/eod_squareoff) places real orders
# but does NOT immediately assume they filled - "placed" only means Kite
# accepted the order, not that a MARKET order actually executed. This many
# seconds is given for a close attempt's orders to actually fill before
# checking again - same convention/default as STRADDLE_CLOSE_GRACE_PERIOD_
# SECONDS, and the same real incident (an illiquid leg's order sitting
# pending while the strategy kept blindly re-submitting) it guards against.
CREDIT_CLOSE_GRACE_PERIOD_SECONDS = int(os.environ.get("CREDIT_CLOSE_GRACE_PERIOD_SECONDS", "45"))
# If a close attempt's orders still haven't all filled after the grace
# period, the stale/unfilled ones are cancelled and a fresh attempt is made
# (up to this many times total) - NOT an unbounded retry loop. Once this cap
# is hit, the position is marked as needing manual intervention and the
# strategy stops touching it entirely until a human clears it.
CREDIT_MAX_CLOSE_ATTEMPTS = int(os.environ.get("CREDIT_MAX_CLOSE_ATTEMPTS", "3"))

# --- Stock watchlist (signal-only, no live orders) ---
# 2026-08-10 redesign: auto-scans the FULL wide universe (NIFTY 500 +
# sectors - same app.services.instruments.wide_universe_instrument_tokens
# value_swing.py uses) for daily-bar technical setups, no manual stock
# picking. Previously this ran VWAP/ORB/SMC intraday on a manually-selected
# NIFTY 50 subset - dropped because scanning ~500 symbols on 1-5m candles
# every minute isn't feasible under Kite's historical_data rate limits (the
# same reason value_swing itself only ever scanned once a day), and manual
# picking meant most of the wide universe was never actually watched. Golden/
# death cross and near-low reversal are both daily-bar signals by nature, so
# a once-a-day full-universe scan (same cadence pattern as VALUE_SWING_LOOP_
# SECONDS - wakes up this often, but the actual scan is gated to once per
# calendar day via a Firestore marker) fits without that constraint.
WATCHLIST_LOOP_SECONDS = int(os.environ.get("WATCHLIST_LOOP_SECONDS", "1800"))
WATCHLIST_RATE_LIMIT_SLEEP_SECONDS = float(os.environ.get("WATCHLIST_RATE_LIMIT_SLEEP_SECONDS", "0.34"))
# Calendar days of daily-candle history to fetch per symbol - comfortably
# more trading days than WATCHLIST_NEAR_LOW_LOOKBACK_DAYS (the largest of
# this module's own lookback windows) needs, accounting for weekends/
# holidays (~252 real trading days needs roughly 365 calendar days; this
# adds real margin on top, same principle as VALUE_SWING_LOOKBACK_DAYS).
WATCHLIST_LOOKBACK_DAYS = int(os.environ.get("WATCHLIST_LOOKBACK_DAYS", "420"))
# Golden Cross (50-SMA crosses above 200-SMA, LONG) / Death Cross (crosses
# below, SHORT) - a well-established trend-following signal (see e.g.
# Trendlyne/Chartink's own "50 SMA crossing 200 SMA" screeners). Crosses are
# only evaluated once both SMAs have a full real window behind them (not
# vwap_strategy.compute_sma_series' own partial-window average for the
# first slow_period-1 candles), same guard style value_swing_detection's
# own "rising" check uses, so a spurious "cross" can't fire purely from
# insufficient warm-up history.
WATCHLIST_SMA_FAST_PERIOD = int(os.environ.get("WATCHLIST_SMA_FAST_PERIOD", "50"))
WATCHLIST_SMA_SLOW_PERIOD = int(os.environ.get("WATCHLIST_SMA_SLOW_PERIOD", "200"))
# 2026-08-10: a raw SMA crossover alone can lag or false-signal on a choppy
# stock, so a cross only fires as a real signal once RSI, MACD, and volume
# all confirm the same direction (a GATE, not just display context - unlike
# the P/E/P/B fields, a real cross with none of these confirming is simply
# never logged). Golden cross needs RSI between WATCHLIST_RSI_BULLISH_MIN
# and WATCHLIST_RSI_OVERBOUGHT (real upward momentum, not already extended),
# MACD histogram positive (MACD line above its own signal line), and a
# volume surge on the cross day itself. Death cross mirrors this with
# WATCHLIST_RSI_OVERSOLD/WATCHLIST_RSI_BEARISH_MAX and a negative MACD
# histogram. Reuses app.services.indicators.compute_rsi/compute_macd
# (already-proven Wilder's RSI / standard 12-26-9 MACD implementations, no
# new indicator math needed) and WATCHLIST_VOLUME_SURGE_MULTIPLIER (same
# volume-surge concept detect_near_low_reversal_signals already uses).
WATCHLIST_RSI_PERIOD = int(os.environ.get("WATCHLIST_RSI_PERIOD", "14"))
WATCHLIST_RSI_OVERBOUGHT = float(os.environ.get("WATCHLIST_RSI_OVERBOUGHT", "70"))
WATCHLIST_RSI_OVERSOLD = float(os.environ.get("WATCHLIST_RSI_OVERSOLD", "30"))
WATCHLIST_RSI_BULLISH_MIN = float(os.environ.get("WATCHLIST_RSI_BULLISH_MIN", "50"))
WATCHLIST_RSI_BEARISH_MAX = float(os.environ.get("WATCHLIST_RSI_BEARISH_MAX", "50"))
# The stop-loss on a cross signal sits beyond the recent swing low/high over
# this many trailing candles (tightened/loosened by WATCHLIST_STOPLOSS_
# BUFFER_PCT below/above it) - a cross itself doesn't imply a natural risk
# level the way a rejection candle's own low does, so this borrows a swing
# extreme instead.
WATCHLIST_CROSS_STOPLOSS_LOOKBACK_DAYS = int(os.environ.get("WATCHLIST_CROSS_STOPLOSS_LOOKBACK_DAYS", "10"))
# Near-52-week-low reversal (LONG only - a bottom-fishing play, not
# something this app takes SHORT): price within WATCHLIST_NEAR_LOW_PCT of
# its own trailing WATCHLIST_NEAR_LOW_LOOKBACK_DAYS low, on a day that
# closes green above the prior close with a volume surge - a real reversal
# TRIGGER, not the bare proximity-to-low level alone (a 52-week low by
# itself is a well-known unreliable signal used in isolation - see this
# module's own migration notes). 252 trading days ~= a real 52-week window.
# Only evaluated once WATCHLIST_NEAR_LOW_MIN_HISTORY_DAYS of real history
# exists, so a symbol with a short fetched history can't trivially look
# "near its low" just because there's barely any history to compare against.
WATCHLIST_NEAR_LOW_LOOKBACK_DAYS = int(os.environ.get("WATCHLIST_NEAR_LOW_LOOKBACK_DAYS", "252"))
WATCHLIST_NEAR_LOW_PCT = float(os.environ.get("WATCHLIST_NEAR_LOW_PCT", "5"))
WATCHLIST_NEAR_LOW_MIN_HISTORY_DAYS = int(os.environ.get("WATCHLIST_NEAR_LOW_MIN_HISTORY_DAYS", "100"))
WATCHLIST_VOLUME_SURGE_MULTIPLIER = float(os.environ.get("WATCHLIST_VOLUME_SURGE_MULTIPLIER", "2.0"))
# Percentage-based (not points) - stocks span a huge range of price scales,
# same reasoning as VALUE_SWING_STOPLOSS_BUFFER_PCT.
WATCHLIST_STOPLOSS_BUFFER_PCT = float(os.environ.get("WATCHLIST_STOPLOSS_BUFFER_PCT", "2"))
WATCHLIST_TARGET_RR_RATIO = float(os.environ.get("WATCHLIST_TARGET_RR_RATIO", "2"))

# --- Value-swing scanner (fundamental screen + daily-candle technical
# signal, signal-only, no live orders) ---
# Fundamentals (P/E, P/B) come from Yahoo Finance (app.services.fundamentals)
# since neither Kite nor NSE's own API exposes them to this app - see that
# module's docstring. A symbol passes the screen when its P/E AND P/B both
# sit at or below this percentile of the whole scanned universe (50 = at or
# below the median) - "cheap relative to its peers right now", not a fixed
# threshold needing per-sector tuning.
VALUE_SWING_PE_PERCENTILE = float(os.environ.get("VALUE_SWING_PE_PERCENTILE", "50"))
VALUE_SWING_PB_PERCENTILE = float(os.environ.get("VALUE_SWING_PB_PERCENTILE", "50"))
# Long-only (value investing is inherently long-side): price above a rising
# SMA(period) is the trend "bias"; a pullback candle that touches the SMA
# but closes back above it, green, on a volume surge, is a rejection
# candle; the signal fires the day price closes above that candle's own
# high. Same rejection+breakout shape as vwap_strategy.detect_signals, just
# on daily bars with a single SMA instead of a VWAP+SMA zone.
VALUE_SWING_SMA_PERIOD = int(os.environ.get("VALUE_SWING_SMA_PERIOD", "50"))
VALUE_SWING_SMA_SLOPE_LOOKBACK = int(os.environ.get("VALUE_SWING_SMA_SLOPE_LOOKBACK", "10"))
VALUE_SWING_VOLUME_SURGE_MULTIPLIER = float(os.environ.get("VALUE_SWING_VOLUME_SURGE_MULTIPLIER", "1.5"))
# Percentage-based (not points) - unlike NIFTY's own option premium, stocks
# span a huge range of price scales, so a fixed point buffer would be
# meaningless across e.g. a Rs.50 stock and a Rs.5000 one.
VALUE_SWING_STOPLOSS_BUFFER_PCT = float(os.environ.get("VALUE_SWING_STOPLOSS_BUFFER_PCT", "2"))
VALUE_SWING_TARGET_RR_RATIO = float(os.environ.get("VALUE_SWING_TARGET_RR_RATIO", "2"))
# Calendar days of daily-candle history to fetch per symbol - comfortably
# more trading days than VALUE_SWING_SMA_PERIOD needs to stabilize past its
# initial seeding.
VALUE_SWING_LOOKBACK_DAYS = int(os.environ.get("VALUE_SWING_LOOKBACK_DAYS", "150"))
# The scanner wakes up this often, but the actual scan (fundamentals fetch +
# a daily candle per screened symbol - real Kite rate-limited work across
# potentially hundreds of symbols) only runs once per calendar day, tracked
# via a Firestore marker - daily-bar signals can't change more often than
# once a day anyway.
VALUE_SWING_LOOP_SECONDS = int(os.environ.get("VALUE_SWING_LOOP_SECONDS", "1800"))
VALUE_SWING_RATE_LIMIT_SLEEP_SECONDS = float(os.environ.get("VALUE_SWING_RATE_LIMIT_SLEEP_SECONDS", "0.34"))

# --- Option history capture (app.services.option_history_capture) ---
# Kite only retains historical price data for a CURRENTLY-LISTED weekly
# option contract - once it expires, that history is gone for good, which
# has been the single biggest constraint on every backtest/analysis this
# session (most real signals from more than ~1 week back had no option
# price data left at all to simulate against). This captures the FULL
# day's 1-minute candles, once, for every option VWAP/ORB/SMC actually
# entered a real position in that day - permanent local storage that
# outlives Kite's own retention, so future analysis of real past trades
# isn't limited to whatever the current week's chain still happens to have.
# Runs once per calendar day, well after every strategy's own EOD
# square-off (15:15) and the market's own close (15:30), so that day's
# candles are complete and stable before being captured.
OPTION_HISTORY_CAPTURE_TIME = os.environ.get("OPTION_HISTORY_CAPTURE_TIME", "15:35")
OPTION_HISTORY_LOOP_SECONDS = int(os.environ.get("OPTION_HISTORY_LOOP_SECONDS", "300"))
# Per-strategy event fetch limit when scanning today's log for which options
# actually got a real entry - generous relative to how many trades any one
# strategy could plausibly make in a single day.
OPTION_HISTORY_EVENTS_FETCH_LIMIT = int(os.environ.get("OPTION_HISTORY_EVENTS_FETCH_LIMIT", "50"))

# --- AI market regime tile (app.services.market_regime_ai) ---
# Informational only - does NOT gate any real strategy's entries (confirmed
# explicitly before building this). Every MARKET_REGIME_AI_LOOP_SECONDS, sends
# the current VWAP/SMA20/volume-surge/PCR reading to the Claude API and asks
# for a plain trending-vs-range-bound classification, purely to see whether an
# LLM's read adds a genuinely different signal alongside the numeric ones
# (ADX-based market_regime.py, PCR, breadth) already in the dashboard.
# Haiku 4.5 - fast/cheap, appropriate for a repeated, simple structured
# classification task, not one needing deep reasoning.
MARKET_REGIME_AI_MODEL = os.environ.get("MARKET_REGIME_AI_MODEL", "claude-haiku-4-5")
MARKET_REGIME_AI_LOOP_SECONDS = int(os.environ.get("MARKET_REGIME_AI_LOOP_SECONDS", "900"))
# Same bias-timeframe convention as STRATEGY_BIAS_TIMEFRAME - the VWAP/SMA20
# inputs are computed off this timeframe's candles on the current NIFTY
# FUTURE (not the index - see compute_vwap_series' own docstring: NSE index
# candles report zero volume, which would silently degenerate "VWAP" into a
# plain TWAP; the future has real volume, which this feature explicitly wants
# as an input).
MARKET_REGIME_AI_TIMEFRAME = os.environ.get("MARKET_REGIME_AI_TIMEFRAME", "5m")
# How far back to look for the OI-change reading (call_oi_change/
# put_oi_change) fed to the AI alongside the current OI/PCR snapshot - must
# be one of TIMEFRAMES' own keys (see historical_pcr.get_reference_oi, which
# this reuses as-is). 15m roughly matches the forecast's own "next 5-15
# minutes" horizon, so the AI is judging OI momentum on a comparable window
# to what it's predicting.
MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME = os.environ.get("MARKET_REGIME_AI_OI_CHANGE_TIMEFRAME", "15m")

# --- Claude-decides paper strategy (app.services.claude_strategy) ---
# The first strategy where Claude actually DECIDES trades, not just an
# informational tile like market_regime_ai above - built from a user-shared
# architecture guide (claude_algo_trading_comprehensive.md), adapted onto
# this codebase's real infrastructure. PAPER ONLY - same "no real money can
# move through this file, full stop" guarantee as future_strategy.py/
# vwap_slope_strategy.py; see app/services/claude_strategy.py's own
# docstring. Confirmed via AskUserQuestion before building: full lifecycle
# (Claude re-consulted while a position is open, not just at entry), both a
# single-leg directional option buy AND a credit spread available for it to
# choose between, and a mechanical hard-stop backstop always running
# independent of Claude (every real incident this session involving an
# unmanaged position came from exactly the opposite of that).
#
# Haiku - cheapest option for cost efficiency
CLAUDE_STRATEGY_MODEL = os.environ.get("CLAUDE_STRATEGY_MODEL", "claude-haiku-4-5-20251001")
# The fast mechanical tick - checks the hard-stop backstop and decides
# whether it's time to re-consult/re-scan yet. Matches every other
# strategy's own loop cadence; this is NOT how often Claude itself gets
# called (see the two constants below).
CLAUDE_STRATEGY_LOOP_SECONDS = 20
# How often to ask Claude for a fresh entry decision while flat - mirrors
# MARKET_REGIME_AI_LOOP_SECONDS' own precedent (no reason to scan faster
# than the market itself meaningfully changes).
CLAUDE_STRATEGY_SCAN_SECONDS = int(os.environ.get("CLAUDE_STRATEGY_SCAN_SECONDS", "900"))
# How often to re-consult Claude on an OPEN position for hold/adjust/exit -
# shorter than the entry-scan interval since a live position needs closer
# attention, but still an order of magnitude slower than the mechanical
# hard-stop tick above, which is what actually protects the position in
# between these check-ins.
CLAUDE_STRATEGY_RECONSULT_SECONDS = int(os.environ.get("CLAUDE_STRATEGY_RECONSULT_SECONDS", "600"))
CLAUDE_STRATEGY_LOTS_PER_TRADE = int(os.environ.get("CLAUDE_STRATEGY_LOTS_PER_TRADE", "1"))
CLAUDE_STRATEGY_MAX_TRADES_PER_DAY = int(os.environ.get("CLAUDE_STRATEGY_MAX_TRADES_PER_DAY", "3"))
# Mechanical hard-stop backstop for a directional_option position - percent
# of entry premium, same convention STRATEGY_MAX_STOPLOSS_PCT already uses.
CLAUDE_STRATEGY_MAX_STOPLOSS_PCT = float(os.environ.get("CLAUDE_STRATEGY_MAX_STOPLOSS_PCT", "0.30"))
# Mechanical hard-stop backstop for a credit_spread position - multiple of
# the credit collected, same convention STRADDLE_STOPLOSS_MULTIPLE already
# uses (2.0 = the position now costs 2x what was collected to close, i.e.
# lost 100% of the credit).
CLAUDE_STRATEGY_CREDIT_STOPLOSS_MULTIPLE = float(os.environ.get("CLAUDE_STRATEGY_CREDIT_STOPLOSS_MULTIPLE", "2.0"))
# Long Strangle's own delta band - further OTM than the directional/credit
# structures' own band (STRATEGY_DELTA_*/CREDIT_SHORT_DELTA_*/
# IRON_CONDOR_SHORT_DELTA_*), since a strangle is bought (not sold) and
# wants cheap, far-OTM legs that pay off big on a real volatility move.
CLAUDE_STRATEGY_STRANGLE_DELTA_MIN = float(os.environ.get("CLAUDE_STRATEGY_STRANGLE_DELTA_MIN", "0.15"))
CLAUDE_STRATEGY_STRANGLE_DELTA_MAX = float(os.environ.get("CLAUDE_STRATEGY_STRANGLE_DELTA_MAX", "0.25"))

# --- Future strategy (app.services.future_strategy) ---
# Trades the NIFTY FUTURE directly (BUY for LONG, SELL/short for SHORT) off
# the identical signal detection VWAP itself uses (vwap_strategy.
# detect_signals) - real backtest 2026-07-28 found the future version's win
# rate/points flip from clearly negative to clearly positive once the stop
# widens from VWAP-options' own chart-only 15pt cap to ~25pt (27%->44% win
# rate, -205.7->+264.0 points over the same 59 real signals, 41-day window).
# This strategy exists to validate that finding LIVE rather than only in
# backtest - but unlike every other strategy here, it does NOT respect the
# shared app-wide dry_run flag (state_store.get_dry_run()): it has its OWN,
# always-on paper-trading mode (see future_strategy._submit_order) that never
# calls order_service/kite.place_order at all, regardless of the global
# flag's state. That flag is currently OFF (real trading is live for every
# other strategy) - reusing it here would make a "just backtested, never
# traded live" idea go live immediately, which is exactly the kind of
# dry-run/live mismatch that caused the real 2026-07-28 Iron Condor incident.
# Starts disabled on top of that (own enable flag, own settings doc).
FUTURE_STRATEGY_MAX_STOPLOSS_POINTS = float(os.environ.get("FUTURE_STRATEGY_MAX_STOPLOSS_POINTS", "25"))
FUTURE_STRATEGY_LOTS_PER_TRADE = int(os.environ.get("FUTURE_STRATEGY_LOTS_PER_TRADE", "1"))
FUTURE_STRATEGY_MAX_TRADES_PER_DAY = int(os.environ.get("FUTURE_STRATEGY_MAX_TRADES_PER_DAY", "2"))
FUTURE_STRATEGY_EOD_SQUAREOFF_TIME = os.environ.get("FUTURE_STRATEGY_EOD_SQUAREOFF_TIME", "15:15")
FUTURE_STRATEGY_TRAIL_TRIGGER_R = float(os.environ.get("FUTURE_STRATEGY_TRAIL_TRIGGER_R", "1.0"))
# Loop cadence for candle-detection + position/stop-loss/EOD monitoring.
FUTURE_STRATEGY_LOOP_SECONDS = 20

# --- VWAP-slope strategy (app.services.vwap_slope_strategy) ---
# A/B comparison sibling of the LIVE VWAP-options strategy: identical in
# every respect (same delta-selected option, same premium-based stop/
# target/trailing, same dynamic risk-based lot sizing) EXCEPT signal
# detection additionally requires VWAP AND SMA20 to both be sloping in the
# bias direction (detect_signals(require_slope=True) - see
# vwap_strategy.compute_bias_series) - built to test, live, whether that
# extra confluence check improves real results over the real VWAP strategy
# it runs alongside, not just in backtest.
#
# Same PAPER-ONLY exception as future_strategy - never places a real order
# regardless of the app-wide dry_run flag, for the identical reason (an
# unproven filter shouldn't go live just because the shared flag happens to
# be off). Starts disabled on top of that.
VWAP_SLOPE_STRATEGY_SLOPE_LOOKBACK_CANDLES = int(os.environ.get("VWAP_SLOPE_STRATEGY_SLOPE_LOOKBACK_CANDLES", "3"))
VWAP_SLOPE_STRATEGY_SLOPE_MIN_POINTS = float(os.environ.get("VWAP_SLOPE_STRATEGY_SLOPE_MIN_POINTS", "1.0"))
VWAP_SLOPE_STRATEGY_MAX_TRADES_PER_DAY = int(os.environ.get("VWAP_SLOPE_STRATEGY_MAX_TRADES_PER_DAY", "2"))
VWAP_SLOPE_STRATEGY_LOOP_SECONDS = 20

# --- RSI Slope Filter (additional confirmation for strategies) ---
# RSI slope indicates momentum direction: rising RSI = bullish momentum,
# falling RSI = bearish momentum. Can be used as a confluence filter
# alongside existing signals (VWAP, ORB, SMC) to avoid counter-trend entries.
RSI_PERIOD = int(os.environ.get("RSI_PERIOD", "14"))
RSI_SLOPE_LOOKBACK_CANDLES = int(os.environ.get("RSI_SLOPE_LOOKBACK_CANDLES", "3"))
RSI_SLOPE_MIN_POINTS = float(os.environ.get("RSI_SLOPE_MIN_POINTS", "2.0"))
# RSI levels: <30 oversold, >70 overbought, 30-70 neutral
RSI_OVERBOUGHT = float(os.environ.get("RSI_OVERBOUGHT", "70"))
RSI_OVERSOLD = float(os.environ.get("RSI_OVERSOLD", "30"))

# --- Signal explainer (app.services.signal_explainer) ---
# Plain-English, one-sentence explanations for the VWAP strategy's own event
# log (state_store.strategy_signals) - built to answer, straight from the
# dashboard's own event log, the exact kind of "why didn't X fire"/"why was
# this skipped/rejected" question that took a manual real-data investigation
# script every time this session. Runs as a periodic SWEEP over the most
# recent events, not on the strategy's own hot path - a slow/failed Claude
# call must never add latency to real order placement. Purely descriptive,
# same posture as market_regime_ai - never gates or changes any real
# strategy behavior, just annotates events already logged.
SIGNAL_EXPLAINER_MODEL = os.environ.get("SIGNAL_EXPLAINER_MODEL", "claude-haiku-4-5")
SIGNAL_EXPLAINER_LOOP_SECONDS = int(os.environ.get("SIGNAL_EXPLAINER_LOOP_SECONDS", "600"))
# How many unexplained events to annotate per sweep - deliberately small so a
# sudden backlog (e.g. after enabling this for the first time, or a burst of
# real signals) doesn't fire a large batch of Claude calls in one tick.
SIGNAL_EXPLAINER_BATCH_SIZE = int(os.environ.get("SIGNAL_EXPLAINER_BATCH_SIZE", "5"))

# --- Premarket Note (app.services.premarket_note) ---
# AI-synthesized daily trading plan built from GIFT NIFTY, US market closes,
# prior-day pivot/CPR levels, PCR/OI/max-pain, breadth, and the latest news
# headlines - the two overnight-gap inputs (GIFT NIFTY, US markets) aren't
# available through Kite Connect at all (neither is an NSE/BSE/MCX
# instrument), so they're scraped from public pages (see
# premarket_note.fetch_gift_nifty/fetch_us_markets) rather than fabricated -
# same "degrade to unavailable, never fake a number" posture as Sensex/Gold/
# Crude in market_overview.py. Opus 5 (not Haiku, unlike market_regime_ai/
# signal_explainer) - this runs once a day, not every few minutes, so the
# per-call cost difference is negligible, and synthesizing several disparate
# real data streams into a coherent plan is a genuinely harder reasoning task
# than those two features' simple structured classifications.
PREMARKET_NOTE_MODEL = os.environ.get("PREMARKET_NOTE_MODEL", "claude-opus-5")
# IST, "HH:MM" - auto-generates once per day at/after this time (well before
# the 09:15 open), then caches for the rest of the day. The "Regenerate"
# button on the tab (POST /api/premarket-note/regenerate) forces a fresh note
# at any time regardless of this gate - useful if GIFT NIFTY/US markets move
# meaningfully between this time and the actual open.
PREMARKET_NOTE_GENERATE_TIME = os.environ.get("PREMARKET_NOTE_GENERATE_TIME", "08:45")
# How often the background loop checks whether it's time to auto-generate -
# NOT how often the note itself refreshes (that's once/day, see above).
PREMARKET_NOTE_LOOP_SECONDS = int(os.environ.get("PREMARKET_NOTE_LOOP_SECONDS", "300"))
PREMARKET_NOTE_NEWS_ITEMS = int(os.environ.get("PREMARKET_NOTE_NEWS_ITEMS", "8"))

# --- EOD Summary (app.services.eod_summary) ---
# AI-synthesized end-of-day recap: what happened today (real trades/P&L
# across every strategy), why orders did or didn't fire (grounded in each
# strategy's own real skip-reason counts, never speculation), and concrete
# improvement suggestions - built from the same real event logs/pnl_report
# normalization already used elsewhere in the dashboard, not fabricated
# commentary. Opus 5 (not Haiku) - same reasoning as PREMARKET_NOTE_MODEL:
# runs once a day, and synthesizing a full day's real activity into a
# coherent recap is a harder reasoning task than the periodic simple
# classifications market_regime_ai/signal_explainer do.
EOD_SUMMARY_MODEL = os.environ.get("EOD_SUMMARY_MODEL", "claude-opus-5")
# IST, "HH:MM" - after market close (15:30) AND after option_history_capture
# (OPTION_HISTORY_CAPTURE_TIME, 15:35) has captured today's option candles,
# so this reflects a fully-settled day rather than one still mid-close.
EOD_SUMMARY_GENERATE_TIME = os.environ.get("EOD_SUMMARY_GENERATE_TIME", "15:40")
EOD_SUMMARY_LOOP_SECONDS = int(os.environ.get("EOD_SUMMARY_LOOP_SECONDS", "300"))
