"""
risk.py — Enforces per-trade cap, effective-balance check, open-exposure
cap, and pause gate.

"Effective balance" is the live USDC balance in live mode and the
simulated (paper) balance in dry-run mode, so dry-run wallets deplete
the same way a real wallet would.
"""

import logging
from config import cfg
from portfolio import get_effective_balance, get_open_exposure_usd
import state

log = logging.getLogger("copybot.risk")


def check_risk(candidate, trade_usd: float) -> tuple[bool, str, float]:
    """
    Returns (approved, reason, adjusted_usd).

    Checks (in order):
      1. trade_usd > MAX_TRADE_USD → cap to MAX_TRADE_USD
      2. Effective balance < adjusted_usd → reject (insufficient_funds)
      3. Open exposure + adjusted_usd > MAX_OPEN_EXPOSURE_USD → reject
         (skipped when MAX_OPEN_EXPOSURE_USD == 0)
      4. Bot is paused → reject
    """
    adjusted = trade_usd

    # 1. Per-trade hard cap
    if adjusted > cfg.MAX_TRADE_USD:
        log.warning(f"Trade ${adjusted:.2f} capped to ${cfg.MAX_TRADE_USD:.2f}")
        adjusted = cfg.MAX_TRADE_USD

    # 2. Effective-balance check (sim in dry-run, real in live)
    balance = get_effective_balance()
    if balance < adjusted:
        tag = "sim" if cfg.DRY_RUN else "real"
        return False, f"insufficient_funds ({tag} ${balance:.2f} < ${adjusted:.2f})", adjusted

    # 3. Open-exposure cap (optional)
    if cfg.MAX_OPEN_EXPOSURE_USD > 0:
        open_exposure = get_open_exposure_usd()
        if open_exposure + adjusted > cfg.MAX_OPEN_EXPOSURE_USD:
            return (
                False,
                f"max_open_exposure (${open_exposure:.2f} + ${adjusted:.2f} > ${cfg.MAX_OPEN_EXPOSURE_USD:.2f})",
                adjusted,
            )

    # 4. Paused check
    paused = state.get_bot_state("paused")
    if paused == "true":
        return False, "bot_paused", adjusted

    return True, "ok", adjusted
