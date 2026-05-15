"""
config.py — Loads + validates .env, exposes a single `cfg` object.
"""

import os
import sys
import logging
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger("copybot.config")


class Config:
    def __init__(self):
        # ── Bullpen CLI ──────────────────────────────────────
        self.BULLPEN_CONFIG_PATH = os.getenv("BULLPEN_CONFIG_PATH", "~/.bullpen/config.toml")

        # ── Leaderboard ──────────────────────────────────────
        self.TOP_N_TRADERS = int(os.getenv("TOP_N_TRADERS", "10"))
        self.LEADERBOARD_PERIOD = os.getenv("LEADERBOARD_PERIOD", "all")

        # ── Polling ──────────────────────────────────────────
        self.POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "5"))
        self.RATE_LIMIT_BACKOFF_SECONDS = int(os.getenv("RATE_LIMIT_BACKOFF_SECONDS", "60"))
        # Round-robin leader polling: how many followed leaders to poll per
        # cycle (rotates through full list). Bullpen rate-limits aggressive
        # bursts, so 2/cycle keeps us well under any throttle. With POLL=20s
        # and 2 leaders/cycle, all 10 leaders are covered every 100s.
        self.LEADERS_PER_CYCLE = int(os.getenv("LEADERS_PER_CYCLE", "2"))
        # Cap how many trade candidates we will actually process in a single
        # cycle. After a backoff recovery, we can see 20+ accumulated trades
        # at once — and bursting 20 market-order calls at Bullpen would
        # trip the rate limiter immediately. Excess candidates are deferred
        # (left un-marked-seen) so they get picked up next cycle.
        self.MAX_CANDIDATES_PER_CYCLE = int(os.getenv("MAX_CANDIDATES_PER_CYCLE", "5"))

        # ── Trade Sizing ─────────────────────────────────────
        self.FIXED_TRADE_USD = float(os.getenv("FIXED_TRADE_USD", "5.00"))

        # ── Risk Limits ──────────────────────────────────────
        self.MAX_TRADE_USD = float(os.getenv("MAX_TRADE_USD", "10.00"))

        # ── BUY Execution ────────────────────────────────────
        self.BUY_ORDER_TYPE = os.getenv("BUY_ORDER_TYPE", "gtc").lower()
        self.BUY_PRICE_BUFFER = float(os.getenv("BUY_PRICE_BUFFER", "0.02"))
        self.MIN_SHARES_TO_BUY = int(os.getenv("MIN_SHARES_TO_BUY", "5"))

        # ── Safety Exit ──────────────────────────────────────
        self.SAFETY_EXIT_PRICE = float(os.getenv("SAFETY_EXIT_PRICE", "0.97"))

        # ── Take Profit Tranches ─────────────────────────────
        self.TP1_PRICE = float(os.getenv("TP1_PRICE", "0.65"))
        self.TP1_PCT = float(os.getenv("TP1_PCT", "0.35"))
        self.TP2_PRICE = float(os.getenv("TP2_PRICE", "0.82"))
        self.TP2_PCT = float(os.getenv("TP2_PCT", "0.35"))

        # ── Stop Loss ────────────────────────────────────────
        self.SL_DROP_CENTS = float(os.getenv("SL_DROP_CENTS", "0.15"))
        self.MIN_SHARES_TO_SELL = int(os.getenv("MIN_SHARES_TO_SELL", "5"))
        # Hard cap on total open dollar exposure across all positions.
        # Enforced in both dry-run and live mode. Set to 0 to disable.
        # Useful for leaving a reserve for sells that replenish capital.
        self.MAX_OPEN_EXPOSURE_USD = float(os.getenv("MAX_OPEN_EXPOSURE_USD", "0"))

        # ── Dry-Run Simulation ───────────────────────────────
        # In dry-run mode we simulate a real wallet instead of letting
        # positions pile up unbounded. Starts at this value and debits on
        # each simulated buy, credits on each simulated sell, so you get
        # an honest preview of what would happen in live mode.
        self.SIMULATED_STARTING_USD = float(os.getenv("SIMULATED_STARTING_USD", "50.00"))

        # ── Drawdown Auto-Pause ──────────────────────────────
        self.DRAWDOWN_PAUSE_PCT = float(os.getenv("DRAWDOWN_PAUSE_PCT", "10.0"))
        self.STARTING_PORTFOLIO_USD = float(os.getenv("STARTING_PORTFOLIO_USD", "0"))

        # ── Trade Filters ────────────────────────────────────
        self.MAX_MARKET_PRICE = float(os.getenv("MAX_MARKET_PRICE", "0.90"))
        self.COPY_SELLS = os.getenv("COPY_SELLS", "true").lower() == "true"

        # ── Execution ────────────────────────────────────────
        self.DRY_RUN = os.getenv("DRY_RUN", "false").lower() == "true"

        # ── Telegram ─────────────────────────────────────────
        self.TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
        self.TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
        self.TELEGRAM_COMMAND_SECRET = os.getenv("TELEGRAM_COMMAND_SECRET", "")
        # Notification verbosity. Options:
        #   "critical" (default) — only send alerts that actually need
        #     attention: trade failures, drawdown pause, losing resolutions,
        #     daily P&L summary, heartbeat, startup/shutdown, bot errors.
        #   "all" — also send every successful buy/sell/skip (high volume).
        self.NOTIFY_LEVEL = os.getenv("NOTIFY_LEVEL", "critical").lower().strip()
        if self.NOTIFY_LEVEL not in ("critical", "all"):
            self.NOTIFY_LEVEL = "critical"
        # Heartbeat cadence in cycles. With POLL=20s and 60 cycles that's
        # one heartbeat every 20 minutes. Tune via env for less/more.
        self.HEARTBEAT_EVERY_N_CYCLES = int(os.getenv("HEARTBEAT_EVERY_N_CYCLES", "180"))

        # ── Logging & State ──────────────────────────────────
        self.LOG_FILE = os.getenv("LOG_FILE", "./logs/copybot.log")
        self.STATE_DB = os.getenv("STATE_DB", "./data/state.db")

        # ── Resolution Polling ───────────────────────────────
        self.RESOLUTION_CHECK_INTERVAL = int(os.getenv("RESOLUTION_CHECK_INTERVAL", "300"))

    def validate(self):
        errors = []
        if not self.TELEGRAM_BOT_TOKEN:
            errors.append("TELEGRAM_BOT_TOKEN is required")
        if not self.TELEGRAM_CHAT_ID:
            errors.append("TELEGRAM_CHAT_ID is required")
        if errors:
            for e in errors:
                log.error(f"Config error: {e}")
            print(f"FATAL: Missing required config — {'; '.join(errors)}", file=sys.stderr)
            sys.exit(1)

    def log_summary(self):
        token_masked = f"...{self.TELEGRAM_BOT_TOKEN[-4:]}" if len(self.TELEGRAM_BOT_TOKEN) > 4 else "***"
        log.info("=== Configuration Summary ===")
        log.info(f"  Top N traders:      {self.TOP_N_TRADERS}")
        log.info(f"  Leaderboard period: {self.LEADERBOARD_PERIOD}")
        log.info(f"  Poll interval:      {self.POLL_INTERVAL_SECONDS}s")
        log.info(f"  Fixed trade USD:    ${self.FIXED_TRADE_USD:.2f}")
        log.info(f"  Max trade USD:      ${self.MAX_TRADE_USD:.2f}")
        if self.MAX_OPEN_EXPOSURE_USD > 0:
            log.info(f"  Max open exposure:  ${self.MAX_OPEN_EXPOSURE_USD:.2f}")
        else:
            log.info(f"  Max open exposure:  (uncapped — limited by wallet)")
        if self.DRY_RUN:
            log.info(f"  Sim starting USD:   ${self.SIMULATED_STARTING_USD:.2f}")
        log.info(f"  Buy order type:     {self.BUY_ORDER_TYPE}")
        log.info(f"  Buy price buffer:   {self.BUY_PRICE_BUFFER}")
        log.info(f"  Min shares buy:     {self.MIN_SHARES_TO_BUY}")
        log.info(f"  TP1:                {self.TP1_PRICE} ({self.TP1_PCT*100:.0f}%)")
        log.info(f"  TP2:                {self.TP2_PRICE} ({self.TP2_PCT*100:.0f}%)")
        log.info(f"  Stop loss drop:     {self.SL_DROP_CENTS}")
        log.info(f"  Safety exit:        {self.SAFETY_EXIT_PRICE}")
        log.info(f"  Min shares sell:    {self.MIN_SHARES_TO_SELL}")
        log.info(f"  Max market price:   {self.MAX_MARKET_PRICE}")
        log.info(f"  Copy sells:         {self.COPY_SELLS}")
        log.info(f"  Dry run:            {self.DRY_RUN}")
        log.info(f"  Drawdown pause:     {self.DRAWDOWN_PAUSE_PCT}%")
        log.info(f"  Telegram token:     {token_masked}")
        log.info(f"  Notify level:       {self.NOTIFY_LEVEL}")
        log.info(f"  Heartbeat every:    {self.HEARTBEAT_EVERY_N_CYCLES} cycles")
        log.info(f"  State DB:           {self.STATE_DB}")


cfg = Config()
