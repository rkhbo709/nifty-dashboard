import os

# app.config reads these at import time; set dummy values before any test
# module imports app.* so import doesn't blow up with a KeyError.
os.environ.setdefault("KITE_API_KEY", "test_api_key")
os.environ.setdefault("KITE_API_SECRET", "test_api_secret")
os.environ.setdefault("KITE_REDIRECT_URL", "http://127.0.0.1:8080/kite/callback")
os.environ.setdefault("GCP_PROJECT_ID", "test-project")
os.environ.setdefault("DASHBOARD_PASSWORD", "test_password")
os.environ.setdefault("SESSION_SECRET", "test_session_secret")

import pytest


@pytest.fixture(autouse=True)
def _default_risk_control_mocks(request, monkeypatch):
    """Every strategy's entry-check/finalize-close function now consults
    app.services.risk_control (see config.RISK_CONTROL_CONSECUTIVE_LOSS_LIMIT)
    - default every test to "not paused" / "no-op check" so tests that
    predate this feature don't need their own boilerplate just to avoid a
    real Firestore call. Skipped for test_risk_control.py itself, which
    exercises the real entries_paused()/check_and_pause_on_losing_streak()
    implementation these mocks would otherwise shadow."""
    if request.node.fspath.basename == "test_risk_control.py":
        return
    from app.services import risk_control
    monkeypatch.setattr(risk_control, "entries_paused", lambda: False)
    monkeypatch.setattr(risk_control, "check_and_pause_on_losing_streak", lambda: None)
