from app.services import order_fill


class _FakeKiteHistory:
    def __init__(self, statuses):
        self.statuses = statuses  # one status per call to order_history
        self.calls = 0

    def order_history(self, order_id):
        status = self.statuses[min(self.calls, len(self.statuses) - 1)]
        self.calls += 1
        return [{"status": status}]


def test_wait_for_entry_fill_returns_true_on_first_check(monkeypatch):
    monkeypatch.setattr(order_fill.time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("should not sleep")))
    kite = _FakeKiteHistory(["COMPLETE"])
    assert order_fill.wait_for_entry_fill(kite, "ORD1", max_checks=5, check_interval_seconds=1) is True
    assert kite.calls == 1


def test_wait_for_entry_fill_returns_true_once_it_eventually_fills(monkeypatch):
    slept = []
    monkeypatch.setattr(order_fill.time, "sleep", lambda s: slept.append(s))
    kite = _FakeKiteHistory(["OPEN", "OPEN", "COMPLETE"])
    assert order_fill.wait_for_entry_fill(kite, "ORD1", max_checks=5, check_interval_seconds=1) is True
    assert kite.calls == 3
    assert slept == [1, 1]  # slept between the two failed checks before the fill


def test_wait_for_entry_fill_returns_false_when_it_never_fills(monkeypatch):
    slept = []
    monkeypatch.setattr(order_fill.time, "sleep", lambda s: slept.append(s))
    kite = _FakeKiteHistory(["OPEN"])
    assert order_fill.wait_for_entry_fill(kite, "ORD1", max_checks=3, check_interval_seconds=1) is False
    assert slept == [1, 1, 1]  # slept after every one of the max_checks attempts


def test_wait_for_entry_fill_treats_cancelled_as_not_filled(monkeypatch):
    monkeypatch.setattr(order_fill.time, "sleep", lambda s: None)
    kite = _FakeKiteHistory(["CANCELLED"])
    assert order_fill.wait_for_entry_fill(kite, "ORD1", max_checks=1, check_interval_seconds=1) is False
