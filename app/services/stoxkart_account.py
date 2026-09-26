"""Read-only Stoxkart account view - Phase 1 only, no order placement. See
app.stoxkart_client for the auth/HTTP plumbing these call into.

Endpoint paths reverted 2026-08-30 to /portfolio/positions, /portfolio/
holdings, /funds - confirmed against Stoxkart's OFFICIAL published docs
(developers.stoxkart.com/api-documentation/portfolio and .../funds), which
take priority over the unofficial reference SDK's /portfolio/v1/position,
/portfolio/v1/holding, /fund/v1/fund-details guessed on 2026-08-25. The
official docs disagreed with that SDK on paths specifically, while
confirming it was right on the auth/HMAC/header details (see
stoxkart_client's module docstring) - the SDK isn't uniformly wrong, just
not authoritative where it conflicts with Stoxkart's own docs."""
from app import stoxkart_client


def get_positions() -> list[dict]:
    return stoxkart_client.get("/portfolio/positions") or []


def get_holdings() -> list[dict]:
    return stoxkart_client.get("/portfolio/holdings") or []


def get_funds() -> dict:
    return stoxkart_client.get("/funds") or {}
