"""Read-only Dhan account view - Phase 1 only, no order placement. See
app.dhan_client for the auth/HTTP plumbing these call into."""
from app import dhan_client


def get_positions() -> list[dict]:
    return dhan_client.get("/v2/positions") or []


def get_holdings() -> list[dict]:
    return dhan_client.get("/v2/holdings") or []


def get_funds() -> dict:
    return dhan_client.get("/v2/fundlimit") or {}
