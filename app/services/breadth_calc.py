def compute(price_pairs: dict, weights: dict = None, index_level: float = None) -> dict:
    """price_pairs: {symbol: (current_price, reference_price)}. reference_price
    is "previous close" for the 1d view, or a historical price N minutes back
    for intraday timeframes - the counting/contribution math is identical
    either way, only the reference source differs upstream.

    When weights + index_level are given, also returns each symbol's
    approximate point contribution to the index move, sorted descending."""
    advances = declines = unchanged = 0
    contributions = []

    for symbol, (current, reference) in price_pairs.items():
        if current > reference:
            advances += 1
        elif current < reference:
            declines += 1
        else:
            unchanged += 1

        if weights is not None and index_level is not None and reference and symbol in weights:
            pct_change = (current - reference) / reference * 100
            contribution_points = (weights[symbol] / 100) * index_level * (pct_change / 100)
            contributions.append({
                "symbol": symbol,
                "pct_change": pct_change,
                "weight_pct": weights[symbol],
                "contribution_points": contribution_points,
            })

    contributions.sort(key=lambda c: c["contribution_points"], reverse=True)

    # None means "undefined" (no decliners to divide by) rather than a
    # non-JSON-safe infinity - the frontend renders this as "-".
    ratio = advances / declines if declines else None

    return {
        "advances": advances,
        "declines": declines,
        "unchanged": unchanged,
        "total": advances + declines + unchanged,
        "advance_decline_ratio": ratio,
        "contributions": contributions,
    }
