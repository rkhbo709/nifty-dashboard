import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import sd_notify
from app.auth_gate import PasswordGateMiddleware
from app.routers import backtest, breadth, claude_strategy as claude_strategy_router, credit, dhan, eod_summary as eod_summary_router, future_strategy as future_strategy_router, intraday, login, market_overview, market_regime_ai as market_regime_ai_router, news, orb, orb_credit, orders, pcr, pnl, premarket_note as premarket_note_router, smc, stock_watchlist, stoxkart, stoxkart_credit, straddle, strategy, vwap_slope_strategy as vwap_slope_strategy_router
from app.services import (
    claude_strategy,
    eod_summary,
    future_strategy,
    intraday_history,
    market_data,
    market_regime_ai,
    news_feed,
    option_history_capture,
    orb_strategy,
    orb_credit_strategy,
    premarket_note,
    signal_explainer,
    smc_strategy,
    stock_watchlist as stock_watchlist_service,
    stoxkart_credit_strategy,
    stoxkart_market_data,
    straddle_strategy,
    value_swing,
    vwap_credit_strategy,
    vwap_slope_strategy,
    vwap_strategy,
)

_background_tasks: list[asyncio.Task] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    _background_tasks.append(asyncio.create_task(market_data.refresh_loop()))
    _background_tasks.append(asyncio.create_task(vwap_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(orb_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(orb_credit_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(smc_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(straddle_strategy.straddle_loop()))
    _background_tasks.append(asyncio.create_task(vwap_credit_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(intraday_history.sample_loop()))
    _background_tasks.append(asyncio.create_task(stock_watchlist_service.strategy_loop()))
    _background_tasks.append(asyncio.create_task(news_feed.refresh_loop()))
    _background_tasks.append(asyncio.create_task(value_swing.scan_loop()))
    _background_tasks.append(asyncio.create_task(option_history_capture.capture_loop()))
    _background_tasks.append(asyncio.create_task(market_regime_ai.refresh_loop()))
    _background_tasks.append(asyncio.create_task(future_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(vwap_slope_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(signal_explainer.refresh_loop()))
    _background_tasks.append(asyncio.create_task(premarket_note.refresh_loop()))
    _background_tasks.append(asyncio.create_task(eod_summary.refresh_loop()))
    _background_tasks.append(asyncio.create_task(claude_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(stoxkart_market_data.refresh_loop()))
    _background_tasks.append(asyncio.create_task(stoxkart_credit_strategy.strategy_loop()))
    _background_tasks.append(asyncio.create_task(sd_notify.watchdog_ping_loop()))
    sd_notify.ready()
    yield
    for task in _background_tasks:
        task.cancel()


app = FastAPI(lifespan=lifespan)
app.add_middleware(PasswordGateMiddleware)


@app.middleware("http")
async def _no_cache_static_assets(request, call_next):
    """Without this, browsers can keep serving a stale cached copy of one
    JS/CSS file after a deploy while other files on the same page update
    normally (no versioned filenames here to force a fresh fetch) - which
    has caused real bugs more than once: an old cached price-chart.js
    lacking a function a freshly-fetched backtest.js already called, and
    later a stale orb.js whose bottom-of-file wiring silently differed from
    what had actually been deployed, leaving refreshOrbStatus() never
    registered - "no-cache" (revalidate-before-use) turned out to still let
    a browser skip the round trip in some cases (a hard refresh was needed
    to actually fix it), so this uses "no-store" instead - never cache these
    at all, not just "ask before reusing" - to close that gap for good."""
    response = await call_next(request)
    path = request.url.path
    if path.startswith(("/js/", "/css/")) or path in ("/", "/index.html"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.include_router(login.router)
app.include_router(breadth.router)
app.include_router(pcr.router)
app.include_router(orders.router)
app.include_router(strategy.router)
app.include_router(backtest.router)
app.include_router(orb.router)
app.include_router(orb_credit.router)
app.include_router(smc.router)
app.include_router(straddle.router)
app.include_router(credit.router)
app.include_router(intraday.router)
app.include_router(pnl.router)
app.include_router(stock_watchlist.router)
app.include_router(market_overview.router)
app.include_router(market_regime_ai_router.router)
app.include_router(premarket_note_router.router)
app.include_router(eod_summary_router.router)
app.include_router(future_strategy_router.router)
app.include_router(vwap_slope_strategy_router.router)
app.include_router(stoxkart.router)
app.include_router(stoxkart_credit.router)
app.include_router(dhan.router)
app.include_router(claude_strategy_router.router)
app.include_router(news.router)


@app.get("/health")
def health():
    return {"status": "ok"}


app.mount("/", StaticFiles(directory="app/static", html=True), name="static")
