#!/usr/bin/env python3
"""
bot.py — Main entry point + main loop for Polymarket Copybot.

Monitors top leaderboard traders and copies their trades 24/7.
Tracks individual trade outcomes (won/lost) and reports P&L.
"""

import argparse
import signal
import sys
import time
import logging
import logging.handlers
from datetime import datetime, timezone
from pathlib import Path

from config import cfg
from leaderboard import refresh_leaderboard, RateLimitError
from portfolio import InsufficientFundsError
import tracker
import filters
import portfolio
import risk
import drawdown
import executor
import exit_manager
import state
import notifier
import telegram_bot


# ── Logging Setup ────────────────────────────────────────────

def setup_logging():
    log_path = Path(cfg.LOG_FILE)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(logging.DEBUG)

    # Rotating file handler — 10MB, 7 backups
    fh = logging.handlers.RotatingFileHandler(
        str(log_path), maxBytes=10 * 1024 * 1024, backupCount=7
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    ))
    root.addHandler(fh)

    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S"
    ))
    root.addHandler(ch)


log = logging.getLogger("copybot")


# ── Market Resolution Checker ────────────────────────────────

def check_market_resolutions():
    """
    Check if any open positions have had their markets resolved.
    Uses: bullpen polymarket activity --output json --type redeem
    and cross-references with our open positions.

    Verified activity JSON shape:
    {
      "proxy_wallet": "0x...",
      "timestamp": "2024-11-15T09:56:49+00:00",
      "type": "REDEEM",
      "size": 120469.38,
      "usdc_size": 120469.38,
      "title": "Which party wins 2024 US Presidential Election?",
      "slug": "which-party-will-win-...",
      "outcome": ""
    }
    """
    open_positions = state.get_all_open_positions()
    if not open_positions:
        return

    from leaderboard import _run_bullpen

    # Only check positions that match current mode (live vs paper)
    expected_dry_run = 1 if cfg.DRY_RUN else 0

    # Check each open position's market for resolution
    for pos in open_positions:
        # Skip positions from the wrong mode
        if pos.get("dry_run", 0) != expected_dry_run:
            continue
        # Defensive: skip positions already resolved (belt-and-suspenders
        # in case get_all_open_positions ever returns stale rows).
        if pos.get("resolved_at"):
            continue

        slug = pos["market_slug"]
        try:
            price_data = _run_bullpen([
                "polymarket", "price",
                slug,
                "--output", "json"
            ])
        except RateLimitError:
            raise
        except Exception:
            continue

        outcomes = price_data.get("outcomes") or []
        our_outcome = pos["outcome"]

        # Check if the market has resolved (price is 0 or 1)
        for o in outcomes:
            if o.get("outcome", "").lower() == our_outcome.lower():
                last_price = o.get("last_trade") or o.get("midpoint")
                if last_price is None:
                    continue

                last_price = float(last_price)

                # Market resolved in our favor (price = 1.0 or ~0.999)
                if last_price >= 0.99:
                    payout = pos["shares"]  # Each share worth $1
                    pnl = payout - pos["entry_usd"]
                    state.resolve_position(pos["id"], "won", pnl, our_outcome)
                    log.info(f"RESOLVED WON: {slug} | P&L: ${pnl:+.2f}")
                    # Credit sim wallet with the payout (won = shares * $1)
                    if cfg.DRY_RUN:
                        portfolio.credit_simulated_balance(payout)
                        log.info(f"  Sim wallet credited ${payout:.2f} (resolution win)")
                    notifier.send_resolution(
                        {**pos, "resolution": our_outcome}, "won", pnl
                    )
                    break

                # Market resolved against us (price = 0 or ~0.001)
                elif last_price <= 0.01:
                    pnl = -pos["entry_usd"]
                    state.resolve_position(pos["id"], "lost", pnl, f"NOT {our_outcome}")
                    log.info(f"RESOLVED LOST: {slug} | P&L: ${pnl:+.2f}")
                    # Lost = $0 payout, nothing to credit back
                    notifier.send_resolution(
                        {**pos, "resolution": f"NOT {our_outcome}"}, "lost", pnl
                    )
                    break


# ── Daily P&L Check ──────────────────────────────────────────

def check_and_send_daily_pnl():
    """Send daily P&L at midnight UTC (once per day)."""
    now = datetime.now(timezone.utc)
    if now.hour != 0:
        return

    today_str = now.strftime("%Y-%m-%d")
    last_pnl_date = state.get_bot_state("last_daily_pnl_date")
    if last_pnl_date == today_str:
        return

    state.set_bot_state("last_daily_pnl_date", today_str)
    notifier.send_daily_pnl()
    log.info("Daily P&L report sent")


# ── Graceful Shutdown ─────────────────────────────────────────

def handle_shutdown(sig, frame):
    log.info("Bot stopping cleanly (signal received)")
    notifier.send("\U0001f6d1 Copybot stopped cleanly.")
    sys.exit(0)


signal.signal(signal.SIGTERM, handle_shutdown)
signal.signal(signal.SIGINT, handle_shutdown)


# ── Main Loop ─────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Polymarket Copybot")
    parser.add_argument("--dry-run", action="store_true", help="Paper trading mode")
    parser.add_argument("--once", action="store_true", help="Run one cycle then exit")
    parser.add_argument("--dashboard", action="store_true", help="Also start the web dashboard")
    args = parser.parse_args()

    setup_logging()

    if args.dry_run:
        cfg.DRY_RUN = True

    cfg.validate()
    cfg.log_summary()

    # Optionally start dashboard in background
    if args.dashboard:
        try:
            from dashboard import start_dashboard_thread
            start_dashboard_thread()
            log.info("Dashboard started at http://localhost:3456")
        except Exception as e:
            log.warning(f"Could not start dashboard: {e}")

    log.info("=== Polymarket Copybot starting ===")
    log.info(f"Mode: {'DRY RUN' if cfg.DRY_RUN else 'LIVE'}")
    log.info(f"Poll interval: {cfg.POLL_INTERVAL_SECONDS}s")

    if cfg.POLL_INTERVAL_SECONDS < 10:
        log.warning(
            "Poll interval < 10s — high risk of rate limiting! "
            "Consider increasing POLL_INTERVAL_SECONDS."
        )

    notifier.send(
        f"\U0001f680 <b>Copybot started</b>\n"
        f"Mode: <b>{'DRY RUN' if cfg.DRY_RUN else 'LIVE'}</b>\n"
        f"Poll: every {cfg.POLL_INTERVAL_SECONDS}s\n"
        f"Tracking: top {cfg.TOP_N_TRADERS} traders"
    )

    # Seed the dry-run simulated wallet on first launch. In dry-run mode
    # this is the paper-trading bankroll that debits on every buy and
    # credits back on every sell — so the simulation mirrors live-mode
    # capital flow exactly (no more unbounded exposure).
    if cfg.DRY_RUN:
        sim_bal = portfolio.seed_simulated_balance_if_unset(cfg.SIMULATED_STARTING_USD)
        log.info(f"Dry-run simulated balance: ${sim_bal:.2f}")

    # Auto-detect starting portfolio if not set. IMPORTANT: only seed the
    # peak on very first launch. On subsequent restarts (after any loss)
    # the DB already has a peak; overwriting it would silently reset the
    # drawdown detector and effectively disable the auto-pause safeguard.
    if cfg.STARTING_PORTFOLIO_USD == 0:
        try:
            existing_peak = state.get_bot_state("peak_portfolio_usd")
            if not existing_peak:
                bal = portfolio.get_effective_balance()
                if bal > 0:
                    state.set_bot_state("peak_portfolio_usd", str(bal))
                    log.info(f"Auto-detected starting balance: ${bal:.2f}")
        except Exception:
            pass

    cycle = 0
    last_resolution_check = 0
    # Refresh leaderboard once per N cycles (not every cycle) — top 10 is
    # stable on a per-second basis. With POLL_INTERVAL=20s and N=30 that's
    # one leaderboard refresh every 10 minutes.
    LEADERBOARD_REFRESH_EVERY_N_CYCLES = 30

    while True:
        try:
            # 0. Check inbound Telegram commands
            telegram_bot.process_commands()

            # 1. Refresh leaderboard periodically (not every cycle)
            if cycle == 0 or cycle % LEADERBOARD_REFRESH_EVERY_N_CYCLES == 0:
                refresh_leaderboard()

            # 2. Snapshot portfolio value + check drawdown. We snapshot
            # the TOTAL portfolio value (cash + cost-basis of open
            # positions), not just cash, so that opening a position
            # doesn't register as a drawdown — only realized P&L does.
            # Works identically in dry-run (sim cash) and live (real cash).
            try:
                balance = portfolio.get_total_portfolio_value()
                drawdown.record_portfolio_snapshot(balance)
                drawdown.maybe_auto_pause(balance)
            except RateLimitError:
                raise
            except Exception as e:
                log.warning(f"Portfolio snapshot failed: {e}")
                balance = 0.0

            # 3a. Check exit conditions on all open positions
            try:
                exit_manager.check_all_positions()
            except RateLimitError:
                raise
            except Exception as e:
                log.warning(f"Exit manager check failed: {e}")

            # 3b. Check market resolutions periodically
            now_ts = int(time.time())
            if now_ts - last_resolution_check >= cfg.RESOLUTION_CHECK_INTERVAL:
                try:
                    check_market_resolutions()
                    last_resolution_check = now_ts
                except RateLimitError:
                    raise
                except Exception as e:
                    log.warning(f"Resolution check failed: {e}")

            # 4. Get new trades from followed wallets
            candidates = tracker.get_new_trades()

            # Cap candidates per cycle. Excess trades are simply deferred
            # to the next cycle (we don't mark them seen, so they re-appear
            # in the next get_new_trades() call). Sort oldest-first so we
            # process trades in the same chronological order the leader did.
            if len(candidates) > cfg.MAX_CANDIDATES_PER_CYCLE:
                candidates.sort(key=lambda c: c.timestamp)
                deferred = len(candidates) - cfg.MAX_CANDIDATES_PER_CYCLE
                candidates = candidates[: cfg.MAX_CANDIDATES_PER_CYCLE]
                log.info(
                    f"Capping at {cfg.MAX_CANDIDATES_PER_CYCLE} candidates this cycle "
                    f"({deferred} deferred to next cycle)"
                )

            # 5. Process each candidate. Spacing protects us from Bullpen's
            # burst rate limiter — each candidate may trigger one trade order.
            for c_idx, candidate in enumerate(candidates):
                if c_idx > 0:
                    time.sleep(0.5)

                state.mark_trade_seen(candidate)

                passes, reason = filters.passes_filters(candidate)
                if not passes:
                    log.info(f"SKIP {candidate.trade_id[:16]}: {reason}")
                    notifier.send_skipped(candidate, reason)
                    continue

                try:
                    trade_usd = portfolio.calculate_trade_usd()
                except InsufficientFundsError as e:
                    log.warning(f"Insufficient funds: {e}")
                    notifier.send_skipped(candidate, str(e))
                    continue

                approved, reason, trade_usd = risk.check_risk(candidate, trade_usd)
                if not approved:
                    log.info(f"RISK_BLOCK {candidate.trade_id[:16]}: {reason}")
                    notifier.send_skipped(candidate, reason)
                    continue

                if candidate.side == "buy":
                    result = executor.execute_buy(candidate, trade_usd)
                else:
                    result = executor.execute_leader_exit(candidate)

                notifier.send_trade_result(candidate, result)

            # 6. Heartbeat every N cycles (default 180 = ~1h @ POLL=20s)
            cycle += 1
            heartbeat_every = max(1, int(getattr(cfg, "HEARTBEAT_EVERY_N_CYCLES", 180)))
            if cycle % heartbeat_every == 0:
                notifier.send_heartbeat()

            # 7. Daily P&L at midnight UTC
            check_and_send_daily_pnl()

            if args.once:
                log.info("--once flag set, exiting after 1 cycle.")
                break

            time.sleep(cfg.POLL_INTERVAL_SECONDS)

        except RateLimitError as rle:
            log.warning(
                f"Rate limited [{rle}] — backing off {cfg.RATE_LIMIT_BACKOFF_SECONDS}s"
            )
            time.sleep(cfg.RATE_LIMIT_BACKOFF_SECONDS)

        except KeyboardInterrupt:
            handle_shutdown(None, None)

        except Exception as e:
            log.error(f"Unhandled error: {e}", exc_info=True)
            notifier.send(f"\u274c Bot error: {str(e)[:200]}")
            time.sleep(60)


if __name__ == "__main__":
    main()
