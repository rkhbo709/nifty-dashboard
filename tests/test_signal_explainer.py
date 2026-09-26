import anthropic

from app.services import signal_explainer


class _FakeTextBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeResponse:
    def __init__(self, text, stop_reason="end_turn"):
        self.stop_reason = stop_reason
        self.content = [_FakeTextBlock(text)]


class _FakeMessages:
    def __init__(self, response=None, raise_exc=None):
        self._response = response
        self._raise_exc = raise_exc

    def create(self, **kwargs):
        if self._raise_exc:
            raise self._raise_exc
        return self._response


class _FakeAnthropicClient:
    def __init__(self, messages):
        self.messages = messages


_EVENT = {"id": "e1", "event": "entry_skipped", "reason": "signal_stale", "detail": "Signal is older than 10.0 minutes"}


# --- _explain ---

def test_explain_parses_valid_response(monkeypatch):
    response = _FakeResponse('{"explanation": "Skipped because the signal was too old by the time it was processed."}')
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))

    result = signal_explainer._explain(_EVENT)

    assert result == "Skipped because the signal was too old by the time it was processed."


def test_explain_none_on_refusal(monkeypatch):
    response = _FakeResponse("", stop_reason="refusal")
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(response)))

    assert signal_explainer._explain(_EVENT) is None


def test_explain_none_on_exception(monkeypatch):
    monkeypatch.setattr(anthropic, "Anthropic", lambda api_key=None: _FakeAnthropicClient(_FakeMessages(raise_exc=RuntimeError("boom"))))

    assert signal_explainer._explain(_EVENT) is None


# --- _tick ---

def test_tick_noop_when_no_api_key(monkeypatch):
    monkeypatch.setattr(signal_explainer, "ANTHROPIC_API_KEY", None)
    called = []
    monkeypatch.setattr(signal_explainer.state_store, "get_strategy_signals", lambda limit: called.append(1))

    signal_explainer._tick()

    assert called == []


def test_tick_explains_only_unexplained_events(monkeypatch):
    monkeypatch.setattr(signal_explainer, "ANTHROPIC_API_KEY", "sk-test")
    events = [
        {"id": "e1", "event": "entry", "ai_explanation": "Already explained."},
        {"id": "e2", "event": "entry_skipped", "reason": "signal_stale"},
        {"id": "e3", "event": "exit", "reason": "stop_loss"},
    ]
    monkeypatch.setattr(signal_explainer.state_store, "get_strategy_signals", lambda limit: events)

    explained_calls = []
    monkeypatch.setattr(signal_explainer, "_explain", lambda event: explained_calls.append(event["id"]) or f"explanation for {event['id']}")

    saved = []
    monkeypatch.setattr(signal_explainer.state_store, "set_strategy_signal_explanation", lambda event_id, explanation: saved.append((event_id, explanation)))

    signal_explainer._tick()

    assert explained_calls == ["e2", "e3"]  # e1 already had an explanation, skipped
    assert saved == [("e2", "explanation for e2"), ("e3", "explanation for e3")]


def test_tick_respects_batch_size(monkeypatch):
    monkeypatch.setattr(signal_explainer, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(signal_explainer, "SIGNAL_EXPLAINER_BATCH_SIZE", 1)
    events = [{"id": "e1", "event": "entry"}, {"id": "e2", "event": "entry_skipped"}]
    monkeypatch.setattr(signal_explainer.state_store, "get_strategy_signals", lambda limit: events)

    explained_calls = []
    monkeypatch.setattr(signal_explainer, "_explain", lambda event: explained_calls.append(event["id"]) or "explanation")
    monkeypatch.setattr(signal_explainer.state_store, "set_strategy_signal_explanation", lambda event_id, explanation: None)

    signal_explainer._tick()

    assert explained_calls == ["e1"]


def test_tick_skips_saving_when_explain_returns_none(monkeypatch):
    monkeypatch.setattr(signal_explainer, "ANTHROPIC_API_KEY", "sk-test")
    events = [{"id": "e1", "event": "entry"}]
    monkeypatch.setattr(signal_explainer.state_store, "get_strategy_signals", lambda limit: events)
    monkeypatch.setattr(signal_explainer, "_explain", lambda event: None)

    saved = []
    monkeypatch.setattr(signal_explainer.state_store, "set_strategy_signal_explanation", lambda event_id, explanation: saved.append(1))

    signal_explainer._tick()

    assert saved == []
