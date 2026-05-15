"""
tracker.py — Polls each followed wallet's activity, dedupes, returns new
CopyCandidates.

Architecture (post-JWT-bug refactor):
  - Bullpen CLI's `tracker feed` requires the JWT auth path which is broken
    (the CLI's auto-refresh hangs once the JWT expires ~15 min after login).
  - Instead we call `bullpen polymarket activity --address ADDR` for each
    leader directly. This endpoint is PUBLIC (no JWT required) and returns
    the same trade history shape we need, including `transaction_hash` for
    stable deduplication and `asset` (token_id) for direct CLOB execution.

Verified JSON shape from `bullpen polymarket activity --address ADDR --type trade`:
  [
    {
      "proxy_wallet": "0x204f...",
      "timestamp": "2026-04-11T21:12:39+00:00",
      "condition_id": "0x1e95...",
      "type": "TRADE",
      "size": 29,
      "usdc_size": 15.66,
      "transaction_hash": "0x1f79...",
      "price": 0.54,
      "asset": "990710843038594694287791531385238479019692074417655181725707586380409647789",
      "side": "BUY",
      "outcome_index": 1,
      "title": "CA Boca Juniors vs. CA Independiente: Both Teams to Score",
      "slug": "arg-boc-ind-2026-04-11-btts",
      "outcome": "No"
    },
    ...
  ]
"""

import logging
import time as _time
from dataclasses import dataclass
from datetime import datetime, timezone
from leaderboard import _run_bullpen, RateLimitError
from config import cfg
import state

log = logging.getLogger("copybot.tracker")


@dataclass
class CopyCandidate:
    trade_id: str           # transaction_hash, stable across restarts
    leader_addr: str
    leader_rank: int
    leader_name: str
    market_slug: str
    market_title: str
    outcome: str            # human-readable outcome ("Yes" / "No" / "Cincinnati Reds")
    side: str               # 'buy' | 'sell'
    price: float            # leader's fill price
    amount_usd: float       # leader's USDC size
    timestamp: int          # unix epoch (UTC)
    token_id: str           # CLOB ERC-1155 token id (numeric string) for direct execution
    condition_id: str       # market condition id


def _parse_timestamp(ts_str: str) -> int:
    """Parse ISO 8601 / Bullpen timestamps to unix epoch (UTC)."""
    if not ts_str:
        return 0
    s = ts_str.strip()
    # Strip trailing " UTC" / " GMT"
    for suffix in (" UTC", " GMT"):
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
            try:
                dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
                return int(dt.replace(tzinfo=timezone.utc).timestamp())
            except Exception:
                break
    # ISO 8601
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except Exception:
        try:
            return int(float(s))
        except Exception:
            return 0


def _fetch_address_activity(addr: str, limit: int = 25) -> list[dict]:
    """Fetch recent trades for one address. Public endpoint, no JWT needed."""
    try:
        data = _run_bullpen([
            "polymarket", "activity",
            "--address", addr,
            "--type", "trade",
            "--limit", str(limit),
            "--output", "json",
        ])
    except RateLimitError:
        raise
    except Exception as e:
        log.warning(f"activity fetch failed for {addr[:10]}...: {e}")
        return []

    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        # Defensive: some endpoints wrap responses
        return data.get("activity") or data.get("data") or data.get("trades") or []
    return []


def get_new_trades() -> list[CopyCandidate]:
    """
    1. Poll a rotating subset of followed wallets each cycle (round-robin)
    2. Deduplicate against seen_trades table (by transaction_hash)
    3. Return list of CopyCandidate objects

    Round-robin polling: Bullpen aggressively rate-limits bursts of activity
    calls, so we only poll LEADERS_PER_CYCLE leaders per cycle and rotate
    through the full followed list. With 10 leaders @ 2/cycle and POLL=20s,
    each leader is polled every 100s (~1.7 min lag), well within an
    acceptable trade-copy delay.
    """
    followed = state.get_followed_wallets()
    if not followed:
        log.info("No followed wallets yet — skipping trade poll")
        return []

    last_ts_str = state.get_bot_state("last_trade_timestamp")
    if not last_ts_str:
        # Cold start: seed last_ts to "now" so we don't process the historical
        # batch returned by the first activity calls (could be 25 trades per
        # wallet × 10 wallets = 250 trades flooding the executor).
        now_ts = int(_time.time())
        state.set_bot_state("last_trade_timestamp", str(now_ts))
        log.info(f"Cold start — seeding last_trade_timestamp to {now_ts}, ignoring historical trades")
        return []
    last_ts = int(last_ts_str)

    # Round-robin: pick LEADERS_PER_CYCLE wallets starting from rotation cursor
    leaders_per_cycle = max(1, int(getattr(cfg, "LEADERS_PER_CYCLE", 2)))
    cursor_str = state.get_bot_state("rotation_cursor") or "0"
    try:
        cursor = int(cursor_str) % len(followed)
    except ValueError:
        cursor = 0

    batch = []
    for i in range(min(leaders_per_cycle, len(followed))):
        batch.append(followed[(cursor + i) % len(followed)])
    next_cursor = (cursor + leaders_per_cycle) % len(followed)
    state.set_bot_state("rotation_cursor", str(next_cursor))

    log.debug(
        f"Polling leaders {cursor}..{(cursor + len(batch) - 1) % len(followed)} "
        f"of {len(followed)}"
    )

    candidates: list[CopyCandidate] = []
    max_ts = last_ts

    for i, w in enumerate(batch):
        addr = w["address"]
        rank = w["rank"]
        username = w.get("username", "")

        # Spacing between per-leader calls. With 2 leaders/cycle and 1.5s
        # sleep, the activity burst takes ~1.5s and stays well under the
        # Bullpen rate-limit window.
        if i > 0:
            _time.sleep(1.5)

        try:
            trades = _fetch_address_activity(addr, limit=25)
        except RateLimitError:
            raise

        for trade in trades:
            if not isinstance(trade, dict):
                continue

            # Only TRADE type events (not REDEEM/MERGE/SPLIT/REWARD)
            ttype = (trade.get("type") or "").upper()
            if ttype and ttype != "TRADE":
                continue

            ts = _parse_timestamp(trade.get("timestamp") or "")
            if ts <= last_ts:
                continue

            trade_id = trade.get("transaction_hash") or trade.get("id") or ""
            if not trade_id:
                continue

            if state.is_trade_seen(trade_id):
                continue

            slug = trade.get("slug") or ""
            title = trade.get("title") or slug
            outcome = trade.get("outcome") or ""
            token_id = str(trade.get("asset") or "")
            condition_id = trade.get("condition_id") or ""
            side_raw = (trade.get("side") or "BUY").upper()
            side = "buy" if side_raw == "BUY" else "sell"
            price = float(trade.get("price") or 0)
            amount_usd = float(trade.get("usdc_size") or trade.get("size") or 0)

            if not slug or not token_id:
                # Can't trade without market slug + token id
                continue

            candidate = CopyCandidate(
                trade_id=trade_id,
                leader_addr=addr,
                leader_rank=rank,
                leader_name=username,
                market_slug=slug,
                market_title=title,
                outcome=outcome,
                side=side,
                price=price,
                amount_usd=amount_usd,
                timestamp=ts,
                token_id=token_id,
                condition_id=condition_id,
            )
            candidates.append(candidate)
            max_ts = max(max_ts, ts)

    # NOTE: We deliberately do NOT bump last_trade_timestamp here. The
    # bot main loop bumps it AFTER successfully processing each candidate
    # via state.mark_trade_seen(). Dedup is handled by seen_trades on
    # transaction_hash, and any deferred (capped) candidates will reappear
    # in the next poll of the same leader (round-robin keeps them in the
    # activity --limit window). This makes processing crash-safe and
    # deferral-friendly.

    if candidates:
        log.info(f"Found {len(candidates)} new trade(s) to evaluate from {len(followed)} leader(s)")
    return candidates
