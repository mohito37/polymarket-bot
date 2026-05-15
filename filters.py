"""
filters.py — Pre-trade filters (price cap, sell checks).

Uses `polymarket clob midpoint <TOKEN_ID>` (direct CLOB, no JWT) for the
current market price. The candidate carries the token_id from the leader's
activity feed, so we can query midpoint without resolving slug→token first.

Verified shape: {"mid": "0.505"}
"""

import logging
import time as _time
from leaderboard import _run_bullpen, RateLimitError
from config import cfg
import state

log = logging.getLogger("copybot.filters")

# Per-process midpoint cache. Multiple leaders frequently trade the same
# market in a single batch, so caching dedupes those redundant CLOB calls
# and protects us from Bullpen's burst-rate limiter. TTL is short (one
# cycle) so we still see fresh prices on the next poll.
_MIDPOINT_CACHE: dict[str, tuple[float, float]] = {}
_MIDPOINT_TTL = 30.0  # seconds


def _get_midpoint(token_id: str) -> float | None:
    """Query CLOB midpoint price for a token id. Returns None on failure.

    Cached per token_id for _MIDPOINT_TTL seconds — important because
    multiple leaders' trades on the same market would otherwise trigger
    one midpoint call each, bursting Bullpen's rate limiter.
    """
    if not token_id:
        return None

    now = _time.time()
    cached = _MIDPOINT_CACHE.get(token_id)
    if cached is not None and (now - cached[1]) < _MIDPOINT_TTL:
        return cached[0]

    try:
        data = _run_bullpen([
            "polymarket", "clob", "midpoint",
            token_id,
            "--output", "json",
        ], timeout=15)
    except RateLimitError:
        raise
    except Exception as e:
        log.debug(f"midpoint fetch failed for token {token_id[:12]}...: {e}")
        return None

    if isinstance(data, dict):
        mid = data.get("mid") or data.get("midpoint") or data.get("price")
        if mid is None:
            return None
        try:
            value = float(mid)
            _MIDPOINT_CACHE[token_id] = (value, now)
            # Bound cache size to avoid unbounded growth
            if len(_MIDPOINT_CACHE) > 500:
                # Drop oldest half
                oldest = sorted(_MIDPOINT_CACHE.items(), key=lambda kv: kv[1][1])
                for k, _ in oldest[: len(oldest) // 2]:
                    _MIDPOINT_CACHE.pop(k, None)
            return value
        except (ValueError, TypeError):
            return None
    return None


def passes_filters(candidate) -> tuple[bool, str]:
    """
    Returns (passes: bool, reason: str).

    Checks in order:
    1. If sell and COPY_SELLS disabled → skip
    2. If sell: check we hold this position → skip if not
    3. If buy: check leader's fill price < MAX_MARKET_PRICE → skip if above

    Rate-limit note: We deliberately do NOT call `polymarket clob midpoint`
    for every candidate. Bullpen aggressively rate-limits bursts of CLOB
    queries, and a recovery cycle can deliver 20+ trade candidates at once.
    The leader's fill price is at most ~100s old (round-robin polling lag)
    and is good enough for the coarse "is this >0.9 already?" sanity cap.
    The CLOB market-order itself fills against the live book, so we never
    actually trade above the current ask regardless.
    """
    # 1. Sell filter
    if candidate.side == "sell" and not cfg.COPY_SELLS:
        return False, "copy_sells_disabled"

    # 2. Sell — must hold position
    if candidate.side == "sell":
        pos = state.get_open_position(candidate.market_slug, candidate.outcome)
        if pos is None:
            return False, "no_position_to_sell"
        return True, "ok"

    # 3. Buy — price cap filter (uses leader's fill price; no API call)
    if candidate.side == "buy":
        leader_price = candidate.price
        if leader_price > cfg.MAX_MARKET_PRICE:
            return False, f"price_too_high ({leader_price:.2f} > {cfg.MAX_MARKET_PRICE})"

        # 4. Buy — projected shares check (skip if too few shares)
        limit_price = min(leader_price + cfg.BUY_PRICE_BUFFER, 0.99)
        projected_shares = cfg.FIXED_TRADE_USD / max(limit_price, 0.01)
        if projected_shares < cfg.MIN_SHARES_TO_BUY:
            return False, (
                f"projected_shares_too_low ({projected_shares:.1f} < "
                f"{cfg.MIN_SHARES_TO_BUY} at limit {limit_price:.2f})"
            )

    return True, "ok"
