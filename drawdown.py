"""
drawdown.py — Tracks portfolio value, auto-pause on drawdown.
"""

import logging
from config import cfg
import state

log = logging.getLogger("copybot.drawdown")

# Lazy import to avoid circular dependency
_notifier = None


def _get_notifier():
    global _notifier
    if _notifier is None:
        import notifier
        _notifier = notifier
    return _notifier


def record_portfolio_snapshot(total_usd: float):
    """Save snapshot and update peak."""
    state.save_portfolio_snapshot(total_usd)

    peak_str = state.get_bot_state("peak_portfolio_usd")
    peak = float(peak_str) if peak_str else 0.0

    if total_usd > peak:
        state.set_bot_state("peak_portfolio_usd", str(total_usd))


def check_drawdown(current_usd: float) -> tuple[bool, float]:
    """
    Returns (should_pause, drawdown_pct).
    """
    peak_str = state.get_bot_state("peak_portfolio_usd")
    if not peak_str:
        return False, 0.0

    peak = float(peak_str)
    if peak <= 0:
        return False, 0.0

    drawdown_pct = ((peak - current_usd) / peak) * 100
    should_pause = drawdown_pct >= cfg.DRAWDOWN_PAUSE_PCT
    return should_pause, drawdown_pct


def maybe_auto_pause(current_usd: float):
    """Check drawdown and auto-pause if threshold exceeded.

    In dry-run mode, drawdown is logged but the bot is NOT paused —
    pausing paper trading just stops data collection for no benefit.
    The drawdown % still shows on the dashboard and daily summary.
    In live mode the bot pauses and alerts as before.
    """
    should_pause, pct = check_drawdown(current_usd)
    if not should_pause:
        return

    peak_str = state.get_bot_state("peak_portfolio_usd")
    peak = float(peak_str) if peak_str else current_usd

    if cfg.DRY_RUN:
        log.warning(
            f"DRAWDOWN {pct:.1f}% (peak ${peak:.2f} -> ${current_usd:.2f}) "
            f"[dry-run: not pausing]"
        )
        return

    already_paused = state.get_bot_state("paused")
    if already_paused == "true":
        return

    state.set_bot_state("paused", "true")
    log.warning(f"AUTO-PAUSE: Drawdown {pct:.1f}% (peak ${peak:.2f} -> ${current_usd:.2f})")
    _get_notifier().send_auto_pause(pct, peak, current_usd)
