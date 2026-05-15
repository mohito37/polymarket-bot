"""
exit_manager.py — Monitors open positions and triggers tiered exits.

Called once per main loop cycle. Checks every open position against the
current market price and fires exits in strict priority order:

  1. SAFETY EXIT  — price >= 0.97  -> sell 100% (pre-resolution lock-in)
  2. STOP LOSS    — price <= entry - SL_DROP_CENTS -> sell 100%
  3. TP2          — price >= TP2_PRICE -> sell TP2_PCT of original shares
  4. TP1          — price >= TP1_PRICE -> sell TP1_PCT of original shares

Each tranche fires at most once per position (tracked by _executed flags).
Uses a price cache with short TTL so we don't hammer the CLOB API when
multiple positions share the same token.
"""

import time
import logging
from config import cfg
from leaderboard import RateLimitError
import state
import executor
import notifier

log = logging.getLogger("copybot.exit_manager")

# ── Price Cache ─────────────────────────────────────────────
# Key: token_id -> (price, fetch_time)
# TTL: 10 seconds — fast enough for exit decisions, slow enough to
# avoid rate-limit issues with multiple open positions.
_price_cache: dict[str, tuple[float | None, float]] = {}
_PRICE_CACHE_TTL = 10.0
_PRICE_FAIL_TTL = 120.0  # cache failures longer to avoid spam on expired markets


def _get_current_price(token_id: str) -> float | None:
    """Fetch midpoint price for a token, using cache to avoid API spam.

    Caches successes for 10s and failures for 120s (expired markets with no
    CLOB book would otherwise trigger an API call every cycle).
    """
    if not token_id:
        return None

    now = time.time()
    cached = _price_cache.get(token_id)
    if cached is not None:
        val, ts = cached
        ttl = _PRICE_CACHE_TTL if val is not None else _PRICE_FAIL_TTL
        if (now - ts) < ttl:
            return val

    # Import here to avoid circular dependency at module level
    from filters import _get_midpoint

    price = _get_midpoint(token_id)
    _price_cache[token_id] = (price, now)
    # Bound cache size
    if len(_price_cache) > 200:
        oldest = sorted(_price_cache.items(), key=lambda kv: kv[1][1])
        for k, _ in oldest[: len(oldest) // 2]:
            _price_cache.pop(k, None)
    return price


def _resolve_token_id(position: dict) -> str | None:
    """Resolve token_id for a position.

    We need the token_id for both price queries and sell orders. It's stored
    in the seen_trades table (the original trade had it), but not directly on
    copied_positions. Look it up from the most recent seen trade matching
    this market + outcome.
    """
    conn = state._get_conn()
    row = conn.execute(
        """SELECT st.trade_id FROM seen_trades st
           WHERE st.market_slug = ? AND st.outcome = ?
           ORDER BY st.seen_at DESC LIMIT 1""",
        (position["market_slug"], position["outcome"])
    ).fetchone()
    if row:
        # The trade_id is the transaction_hash. We need the token_id (asset).
        # Unfortunately seen_trades doesn't store token_id. Let's check if
        # there's an order_id on the position we can use.
        pass

    # Fallback: query Bullpen for the token_id via price endpoint
    try:
        from leaderboard import _run_bullpen
        price_data = _run_bullpen([
            "polymarket", "price",
            position["market_slug"],
            "--output", "json"
        ])
        outcomes = price_data.get("outcomes") or []
        for o in outcomes:
            if (o.get("outcome") or "").lower() == position["outcome"].lower():
                token = o.get("token_id") or o.get("asset") or o.get("token")
                if token:
                    return str(token)
    except RateLimitError:
        raise
    except Exception as e:
        log.debug(f"Token ID lookup failed for {position['market_slug']}: {e}")

    return None


# Token ID cache — slug+outcome -> token_id. These don't change, so we
# cache aggressively (no TTL needed, just evict on size).
_token_id_cache: dict[str, str | None] = {}
_token_id_fail_ts: dict[str, float] = {}  # cache_key -> last_failure_time
_TOKEN_ID_FAIL_TTL = 300.0  # 5 min before retrying a failed lookup


def _get_token_id(position: dict) -> str | None:
    """Get token_id for a position, with aggressive caching.

    New positions store token_id directly (added in the migration).
    For legacy positions without it, falls back to API lookup.
    """
    # Fast path: token_id stored on the position itself
    stored = position.get("token_id")
    if stored:
        return stored

    cache_key = f"{position['market_slug']}::{position['outcome']}"
    if cache_key in _token_id_cache:
        return _token_id_cache[cache_key]

    # Don't retry failed lookups too often (expired markets)
    fail_ts = _token_id_fail_ts.get(cache_key)
    if fail_ts and (time.time() - fail_ts) < _TOKEN_ID_FAIL_TTL:
        return None

    token_id = _resolve_token_id(position)
    if token_id:
        _token_id_cache[cache_key] = token_id
        _token_id_fail_ts.pop(cache_key, None)
        if len(_token_id_cache) > 500:
            keys = list(_token_id_cache.keys())
            for k in keys[: len(keys) // 2]:
                _token_id_cache.pop(k, None)
    else:
        _token_id_fail_ts[cache_key] = time.time()
    return token_id


# ── Exit Logic ──────────────────────────────────────────────

def check_all_positions():
    """Check all open positions for exit conditions.

    Called once per main loop cycle. Processes exits in priority order.
    Rate-limit errors propagate up to the main loop's backoff handler.

    Skips positions whose dry_run flag doesn't match the current mode:
      - In LIVE mode (DRY_RUN=False): only check live positions (dry_run=0)
      - In DRY_RUN mode (DRY_RUN=True):  only check paper positions (dry_run=1)
    This prevents live sell commands from firing on paper-only positions.
    """
    # Respect bot pause — don't trigger exits while paused
    paused = state.get_bot_state("paused")
    if paused == "true":
        return

    positions = state.get_all_open_positions()
    if not positions:
        return

    # Filter to positions matching current mode
    expected_dry_run = 1 if cfg.DRY_RUN else 0
    for pos in positions:
        if pos.get("dry_run", 0) != expected_dry_run:
            continue
        try:
            _check_position_exits(pos)
        except RateLimitError:
            raise
        except Exception as e:
            log.warning(
                f"Exit check failed for pos#{pos['id']} "
                f"({pos['market_slug']}): {e}"
            )


def _check_position_exits(pos: dict):
    """Check a single position for exit conditions."""
    remaining = pos.get("shares_remaining") or pos.get("shares") or 0
    if remaining <= 0:
        return

    entry_price = pos.get("entry_price")
    if not entry_price or entry_price <= 0:
        # GTC order may not have filled yet — skip until we have an entry price
        log.debug(f"Pos#{pos['id']} has no entry_price, skipping exit check")
        return

    # Get token_id for this position
    token_id = _get_token_id(pos)
    if not token_id:
        log.debug(f"Could not resolve token_id for pos#{pos['id']} ({pos['market_slug']})")
        return

    # Get current price (returns cached None for expired markets — no log spam)
    current_price = _get_current_price(token_id)
    if current_price is None:
        return

    # ── Priority 1: SAFETY EXIT (price >= 0.97) ───────────────
    if not pos.get("safety_exit_executed") and current_price >= cfg.SAFETY_EXIT_PRICE:
        _execute_exit(pos, remaining, "safety_exit", current_price, token_id)
        return  # Safety exit sells everything, no further checks

    # ── Priority 2: STOP LOSS (price <= entry - SL_DROP_CENTS) ─
    sl_trigger = entry_price - cfg.SL_DROP_CENTS
    if not pos.get("sl_executed") and current_price <= sl_trigger:
        _execute_exit(pos, remaining, "sl", current_price, token_id)
        return  # Stop loss sells everything

    # ── Priority 3: TP2 (price >= TP2_PRICE) ───────────────────
    if not pos.get("tp2_executed") and current_price >= cfg.TP2_PRICE:
        shares_to_sell = pos["shares"] * cfg.TP2_PCT
        shares_to_sell = min(shares_to_sell, remaining)
        if shares_to_sell >= cfg.MIN_SHARES_TO_SELL:
            _execute_exit(pos, shares_to_sell, "tp2", current_price, token_id)
            return

    # ── Priority 4: TP1 (price >= TP1_PRICE) ───────────────────
    if not pos.get("tp1_executed") and current_price >= cfg.TP1_PRICE:
        shares_to_sell = pos["shares"] * cfg.TP1_PCT
        shares_to_sell = min(shares_to_sell, remaining)
        if shares_to_sell >= cfg.MIN_SHARES_TO_SELL:
            _execute_exit(pos, shares_to_sell, "tp1", current_price, token_id)
            return


def _execute_exit(
    pos: dict,
    shares_to_sell: float,
    tranche: str,
    current_price: float,
    token_id: str,
):
    """Execute an exit tranche and send notifications."""
    log.info(
        f"EXIT TRIGGERED: {tranche.upper()} on pos#{pos['id']} "
        f"({pos['market_slug']} {pos['outcome']}) — "
        f"price={current_price:.4f}, selling {shares_to_sell:.4f} shares"
    )

    result = executor.execute_tranche_sell(
        position=pos,
        shares_to_sell=shares_to_sell,
        tranche=tranche,
        current_price=current_price,
        token_id=token_id,
    )

    if result.get("success"):
        notifier.send_exit_alert(pos, tranche, result)
    else:
        log.warning(
            f"Exit {tranche} FAILED for pos#{pos['id']}: "
            f"{result.get('error', 'unknown')}"
        )
