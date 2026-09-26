"""Plain-English, one-sentence explanations for the VWAP strategy's own
event log (state_store.strategy_signals) - built to answer, straight from
the dashboard's own event log, the exact kind of "why didn't X fire"/"why
was this skipped/rejected" question that took a manual real-data
investigation script every time this session (e.g. the real 2026-07-28
09:46 touch+reject that failed only on volume, or the two entries that
day rejected for exceeding the lot-count safety cap).

Runs as a periodic SWEEP over the most recent logged events, annotating
whichever ones don't have an explanation yet - deliberately NOT called from
the strategy's own hot path (_enter_position/_check_for_entry_signal), so a
slow or failed Claude call can never add latency to real order placement.
Purely descriptive/informational, same posture as market_regime_ai - never
gates or changes any real strategy behavior, just annotates events that are
already logged with a plain-English "ai_explanation" field.
"""
import asyncio
import json
import logging

from app import state_store
from app.config import ANTHROPIC_API_KEY, SIGNAL_EXPLAINER_BATCH_SIZE, SIGNAL_EXPLAINER_LOOP_SECONDS, SIGNAL_EXPLAINER_MODEL

logger = logging.getLogger(__name__)

_EXPLANATION_SCHEMA = {
    "type": "object",
    "properties": {
        "explanation": {
            "type": "string",
            "description": (
                "ONE short, plain-English sentence explaining what happened and why - "
                "no jargon, as if explaining to someone who doesn't read code."
            ),
        },
    },
    "required": ["explanation"],
    "additionalProperties": False,
}


def _build_prompt(event: dict) -> str:
    # Feed the whole event as JSON rather than a hand-built field-by-field
    # prompt - Claude reads structured data directly fine, and this doesn't
    # need updating every time a new event shape or reason string is added
    # to the strategy's own logging (which has happened repeatedly this
    # session).
    return (
        "This is one real event from an automated NIFTY options trading bot's log "
        "(a signal entry, a skipped/rejected entry, or an exit). Explain in ONE short, "
        "plain-English sentence what happened and why - no jargon, as if explaining to "
        "someone who doesn't read code or know the strategy's internals.\n\n"
        f"Event:\n{json.dumps(event, default=str)}"
    )


def _explain(event: dict) -> str | None:
    import anthropic

    try:
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model=SIGNAL_EXPLAINER_MODEL,
            max_tokens=200,
            output_config={"format": {"type": "json_schema", "schema": _EXPLANATION_SCHEMA}},
            messages=[{"role": "user", "content": _build_prompt(event)}],
        )
        if response.stop_reason == "refusal":
            logger.warning("signal_explainer: explanation request refused")
            return None
        text = next(b.text for b in response.content if b.type == "text")
        return json.loads(text)["explanation"]
    except Exception:
        logger.exception("signal_explainer: explanation call failed")
        return None


def _tick() -> None:
    if not ANTHROPIC_API_KEY:
        return

    events = state_store.get_strategy_signals(limit=30)
    unexplained = [e for e in events if not e.get("ai_explanation")]
    for event in unexplained[:SIGNAL_EXPLAINER_BATCH_SIZE]:
        explanation = _explain(event)
        if explanation is None:
            continue
        state_store.set_strategy_signal_explanation(event["id"], explanation)


async def refresh_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(_tick)
        except Exception:
            logger.exception("signal_explainer tick failed")
        await asyncio.sleep(SIGNAL_EXPLAINER_LOOP_SECONDS)
