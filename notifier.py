"""
notifier.py — Telegram alerts + daily P&L + win/loss color coding.

All messages via Telegram Bot API (plain HTTP with requests, no SDK).
Trades are color-coded:
  - Green (won/profit)
  - Red (lost/negative)
  - Blue (open/pending)

Notification levels (cfg.NOTIFY_LEVEL):
  - "critical" (default): only high-signal alerts are sent to Telegram —
    trade failures, drawdown pause, losing resolutions, daily P&L,
    heartbeat, startup/shutdown, unhandled bot errors. Every successful
    buy, successful sell, and skip is logged but NOT pushed to Telegram,
    so your phone doesn't buzz on every copied trade.
  - "all": also push per-trade copied/sold/skipped notifications (noisy).

To change at runtime set NOTIFY_LEVEL=all in .env and restart.
"""

import time
import logging
import requests
from config import cfg
import state

log = logging.getLogger("copybot.notifier")

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


def _verbose() -> bool:
    """Return True if non-critical notifications should be pushed."""
    return getattr(cfg, "NOTIFY_LEVEL", "critical") == "all"


def send(text: str, parse_mode: str = "HTML"):
    """Send a Telegram message (critical — always sent)."""
    if not cfg.TELEGRAM_BOT_TOKEN or not cfg.TELEGRAM_CHAT_ID:
        log.warning("Telegram not configured — message not sent")
        return

    url = TELEGRAM_API.format(token=cfg.TELEGRAM_BOT_TOKEN)
    payload = {
        "chat_id": cfg.TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": parse_mode,
    }
    try:
        resp = requests.post(url, json=payload, timeout=10)
        if resp.status_code != 200:
            log.error(f"Telegram send failed ({resp.status_code}): {resp.text[:200]}")
    except Exception as e:
        log.error(f"Telegram send error: {e}")


def _addr_short(addr: str) -> str:
    if len(addr) > 10:
        return f"{addr[:6]}...{addr[-4:]}"
    return addr


def _pnl_color(pnl: float) -> str:
    """Return color emoji based on P&L."""
    if pnl > 0:
        return "\U0001f7e2"  # Green circle
    elif pnl < 0:
        return "\U0001f534"  # Red circle
    return "\u26aa"  # White circle


def _result_badge(result: str) -> str:
    """Return colored badge for trade result."""
    badges = {
        "won": "\U0001f7e2 WON",
        "lost": "\U0001f534 LOST",
        "open": "\U0001f535 OPEN",
        "partial": "\U0001f7e1 PARTIAL",
    }
    return badges.get(result, "\u2753 UNKNOWN")


def send_trade_copied(candidate, result: dict):
    """Send trade-copied notification (verbose only)."""
    if not _verbose():
        # Still log locally so the dashboard / log file show it — just
        # don't push to Telegram.
        log.debug(
            f"[verbose-muted] TRADE COPIED {candidate.side} "
            f"{candidate.outcome} on {candidate.market_slug}"
        )
        return
    mode = "DRY RUN" if result.get("dry_run") else "LIVE"
    text = (
        f"\u2705 <b>TRADE COPIED</b>\n"
        f"Market: {candidate.market_slug}\n"
        f"Side: BUY {candidate.outcome} @ {candidate.price*100:.0f}\u00a2\n"
        f"Size: ${result.get('shares', 0) * candidate.price:.2f}\n"
        f"Leader: {_addr_short(candidate.leader_addr)} (Rank #{candidate.leader_rank})\n"
        f"Order: {result.get('order_id', 'N/A')}\n"
        f"Mode: <b>{mode}</b>"
    )
    send(text)


def send_sell_result(candidate, result: dict):
    """Send sell notification with P&L and win/loss color.

    In "critical" mode, all individual sell notifications are muted —
    they appear in the daily P&L summary instead.  Only "all" mode
    pushes per-sell alerts.
    """
    pnl = result.get("pnl_usd", 0)
    trade_result = result.get("result", "partial")

    if not _verbose():
        log.debug(
            f"[verbose-muted] POSITION CLOSED pnl=${pnl:+.2f} "
            f"on {candidate.market_slug}"
        )
        return

    badge = _result_badge(trade_result)
    color = _pnl_color(pnl)
    mode = "DRY RUN" if result.get("dry_run") else "LIVE"

    text = (
        f"{color} <b>POSITION CLOSED — {badge}</b>\n"
        f"Market: {candidate.market_slug}\n"
        f"Side: SELL {candidate.outcome}\n"
        f"Shares: {result.get('shares_sold', 0):.4f}\n"
        f"Entry: ${result.get('entry_usd', 0):.2f}\n"
        f"Proceeds: ${result.get('proceeds', 0):.2f}\n"
        f"P&L: <b>${pnl:+.2f}</b>\n"
        f"Leader: {_addr_short(candidate.leader_addr)}\n"
        f"Mode: <b>{mode}</b>"
    )
    send(text)


def send_trade_result(candidate, result: dict):
    """Route to the right notification based on trade type."""
    if not result.get("success"):
        # Failures are always critical.
        send_trade_failed(candidate, result)
        return

    if candidate.side == "buy":
        send_trade_copied(candidate, result)
    else:
        send_sell_result(candidate, result)


def send_skipped(candidate, reason: str):
    """Send skip notification (verbose only)."""
    if not _verbose():
        log.debug(
            f"[verbose-muted] SKIP {candidate.side} {candidate.outcome} "
            f"on {candidate.market_slug}: {reason}"
        )
        return
    text = (
        f"\u23ed\ufe0f <b>TRADE SKIPPED</b>\n"
        f"Market: {candidate.market_slug}\n"
        f"Side: {candidate.side.upper()} {candidate.outcome}\n"
        f"Reason: {reason}\n"
        f"Leader: {_addr_short(candidate.leader_addr)}"
    )
    send(text)


_recent_failures: dict[str, float] = {}  # slug -> last_notified_ts
_FAILURE_COOLDOWN = 300.0  # only re-notify same market after 5 min


def send_trade_failed(candidate, result: dict):
    """Trade failure notification — rate-limited per market.

    Logs every failure, but only pushes to Telegram once per market per
    5 minutes to avoid notification spam from repeated retries.
    """
    from html import escape
    import time as _time

    error_msg = escape(str(result.get("error", "unknown")))
    slug = getattr(candidate, "market_slug", "unknown")

    # Always log locally
    log.warning(
        f"TRADE FAILED: {slug} {getattr(candidate, 'side', '?')} "
        f"{getattr(candidate, 'outcome', '?')} — {error_msg}"
    )

    # Rate-limit Telegram notifications per market
    now = _time.time()
    last = _recent_failures.get(slug, 0)
    if now - last < _FAILURE_COOLDOWN:
        return
    _recent_failures[slug] = now

    # Evict stale entries
    if len(_recent_failures) > 100:
        cutoff = now - _FAILURE_COOLDOWN
        stale = [k for k, v in _recent_failures.items() if v < cutoff]
        for k in stale:
            _recent_failures.pop(k, None)

    text = (
        f"\u274c <b>TRADE FAILED</b>\n"
        f"Market: {slug}\n"
        f"Side: {getattr(candidate, 'side', '?').upper()} "
        f"{getattr(candidate, 'outcome', '?')}\n"
        f"Error: {error_msg}\n"
        f"Exit code: {result.get('exit_code', '?')}"
    )
    send(text)


def send_auto_pause(pct: float, peak: float, current: float):
    text = (
        f"\u23f8\ufe0f <b>BOT AUTO-PAUSED</b>\n"
        f"Drawdown: {pct:.1f}% from peak\n"
        f"Peak: ${peak:.2f} \u2192 Now: ${current:.2f}\n"
        f"Send /resume_{cfg.TELEGRAM_COMMAND_SECRET} to restart"
    )
    send(text)


def send_resolution(position: dict, result: str, pnl: float):
    """Send market resolution notification with color coding.

    In "critical" mode all individual resolutions (wins AND losses) are
    muted — they're rolled into the daily P&L summary instead. Only "all"
    mode pushes per-resolution alerts.
    """
    if not _verbose():
        log.debug(
            f"[verbose-muted] RESOLVED {result.upper()} pnl=${pnl:+.2f} "
            f"on {position.get('market_slug')}"
        )
        return
    badge = _result_badge(result)
    color = _pnl_color(pnl)
    text = (
        f"{color} <b>MARKET RESOLVED — {badge}</b>\n"
        f"Market: {position['market_slug']}\n"
        f"Outcome: {position['outcome']}\n"
        f"Entry: ${position['entry_usd']:.2f}\n"
        f"P&L: <b>${pnl:+.2f}</b>\n"
        f"Resolution: {position.get('resolution', 'N/A')}"
    )
    send(text)


def send_exit_alert(position: dict, tranche: str, result: dict):
    """Send exit tranche notification.

    TP exits are verbose-only (they're routine profit-taking).
    SL, safety exits, and failures are always critical.
    """
    tranche_labels = {
        "tp1": "\U0001f4b0 TP1 (35%)",
        "tp2": "\U0001f4b0 TP2 (35%)",
        "safety_exit": "\U0001f6e1 SAFETY EXIT (100%)",
        "sl": "\U0001f6a8 STOP LOSS (100%)",
        "leader_exit": "\U0001f3c3 LEADER EXIT",
    }
    label = tranche_labels.get(tranche, tranche.upper())

    shares_sold = result.get("shares_sold", 0)
    proceeds = result.get("proceeds", 0)
    price = result.get("price", 0)
    mode = "DRY RUN" if result.get("dry_run") else "LIVE"

    # TP1/TP2 are routine — only push in verbose mode
    is_critical = tranche in ("sl", "safety_exit")

    if not is_critical and not _verbose():
        log.debug(
            f"[verbose-muted] EXIT {tranche} on {position.get('market_slug')} "
            f"sold {shares_sold:.2f} shares @ {price:.4f}"
        )
        return

    color = "\U0001f7e2" if tranche.startswith("tp") or tranche == "safety_exit" else "\U0001f534"

    text = (
        f"{color} <b>EXIT — {label}</b>\n"
        f"Market: {position.get('market_slug', 'N/A')}\n"
        f"Outcome: {position.get('outcome', 'N/A')}\n"
        f"Entry: ${position.get('entry_usd', 0):.2f} @ {position.get('entry_price', 0):.2f}\n"
        f"Sold: {shares_sold:.2f} shares @ {price:.4f}\n"
        f"Proceeds: ${proceeds:.2f}\n"
        f"Mode: <b>{mode}</b>"
    )
    send(text)


def send_position_summary():
    """Send a summary of all open positions with current status."""
    positions = state.get_all_open_positions()
    if not positions:
        send("\U0001f4cb <b>No open positions</b>")
        return

    lines = [f"\U0001f4cb <b>OPEN POSITIONS ({len(positions)})</b>\n"]
    total_entry = 0.0

    for p in positions:
        remaining = p.get("shares_remaining") or p.get("shares", 0)
        original = p.get("shares", 0)
        entry_usd = p.get("entry_usd", 0)
        entry_price = p.get("entry_price", 0)
        total_entry += entry_usd

        # Tranche status indicators
        tp1 = "\u2705" if p.get("tp1_executed") else "\u2b1c"
        tp2 = "\u2705" if p.get("tp2_executed") else "\u2b1c"
        sl = "\U0001f534" if p.get("sl_executed") else "\u2b1c"

        lines.append(
            f"\u2022 <b>{p['market_slug'][:30]}</b>\n"
            f"  {p['outcome']} | {remaining:.1f}/{original:.1f} shares\n"
            f"  Entry: ${entry_usd:.2f} @ {entry_price:.2f}\n"
            f"  TP1:{tp1} TP2:{tp2} SL:{sl}"
        )

    lines.append(f"\n<b>Total exposure: ${total_entry:.2f}</b>")
    send("\n".join(lines))


def _wr_bar(stats: dict) -> str:
    """Win-rate bar — shared by daily P&L and status."""
    decided = stats["won"] + stats["lost"]
    if decided == 0:
        return "\u2796" * 10 + " 0%"
    wr = stats["won"] / decided * 100
    filled = round(wr / 10)
    return "\U0001f7e2" * filled + "\U0001f534" * (10 - filled) + f" {wr:.0f}%"


def _stats_block(label: str, stats: dict) -> str:
    """Format a stats block (Today / All-Time / Paper / Live)."""
    if stats["total_trades"] == 0:
        return "<b>{}:</b>\n  No trades\n".format(label)
    open_str = "  \U0001f535 {} open".format(stats["open"]) if stats.get("open") else ""
    return (
        f"<b>{label}:</b>\n"
        f"  {stats['total_trades']} trades  |  "
        f"\U0001f7e2 {stats['won']}W  \U0001f534 {stats['lost']}L"
        f"{open_str}\n"
        f"  {_wr_bar(stats)}\n"
        f"  P&L: <b>${stats['total_pnl']:+.2f}</b>\n"
    )


def send_daily_pnl():
    """Send daily P&L report with portfolio summary, split by paper/live."""
    from datetime import datetime, timezone
    import portfolio

    today_stats = state.get_today_stats()
    all_stats = state.get_all_time_stats()
    paper_all = state.get_all_time_stats(dry_run=1)
    live_all = state.get_all_time_stats(dry_run=0)
    open_positions = state.get_all_open_positions()

    cash = portfolio.get_effective_balance()
    exposure = portfolio.get_open_exposure_usd()
    total_value = cash + exposure

    peak_str = state.get_bot_state("peak_portfolio_usd")
    peak = float(peak_str) if peak_str else total_value
    dd_pct = ((peak - total_value) / peak * 100) if peak > 0 else 0

    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    text = (
        f"\U0001f4ca <b>DAILY P&L — {date_str}</b>\n"
        f"{'=' * 28}\n\n"
        f"\U0001f4b0 <b>Portfolio</b>\n"
        f"  Cash: ${cash:.2f}\n"
        f"  Exposure: ${exposure:.2f} ({len(open_positions)} open)\n"
        f"  Total: <b>${total_value:.2f}</b>\n"
        f"  Peak: ${peak:.2f}  |  DD: {dd_pct:.1f}%\n\n"
        f"\U0001f4c8 {_stats_block('Today', today_stats)}\n"
    )

    # Show live P&L prominently if there are live trades
    if live_all["total_trades"] > 0:
        live_block = _stats_block("Live (Real Money)", live_all)
        text += "\U0001f4b5 " + live_block + "\n"

    # Show paper P&L separately if there are paper trades
    if paper_all["total_trades"] > 0:
        paper_block = _stats_block("Paper (Simulated)", paper_all)
        text += "\U0001f4dd " + paper_block + "\n"

    combined_block = _stats_block("All-Time (Combined)", all_stats)
    mode = "PAPER" if cfg.DRY_RUN else "LIVE"
    text += "\U0001f4c5 " + combined_block + "\n"
    text += f"Mode: <b>{mode}</b>"
    send(text)


def send_heartbeat():
    """Send periodic heartbeat with portfolio snapshot, split paper/live."""
    import portfolio

    paused = state.get_bot_state("paused") == "true"
    live_stats = state.get_all_time_stats(dry_run=0)
    paper_stats = state.get_all_time_stats(dry_run=1)
    followed = state.get_followed_wallets()
    open_positions = state.get_all_open_positions()

    cash = portfolio.get_effective_balance()
    exposure = portfolio.get_open_exposure_usd()
    total_value = cash + exposure

    status = "\u23f8 PAUSED" if paused else "\u2705 RUNNING"
    from datetime import datetime, timezone
    time_str = datetime.now(timezone.utc).strftime("%H:%M UTC")

    text = (
        f"\U0001f493 <b>HEARTBEAT — {time_str}</b>\n"
        f"Status: {status}\n"
        f"Portfolio: ${total_value:.2f} (${cash:.2f} cash + ${exposure:.2f} exposure)\n"
        f"Open: {len(open_positions)} positions  |  Following: {len(followed)} whales\n"
    )
    if live_stats["total_trades"] > 0:
        text += (
            f"\U0001f4b5 Live: \U0001f7e2{live_stats['won']}W / \U0001f534{live_stats['lost']}L "
            f"({live_stats['win_rate']:.0f}% WR) "
            f"P&L: <b>${live_stats['total_pnl']:+.2f}</b>\n"
        )
    if paper_stats["total_trades"] > 0:
        text += (
            f"\U0001f4dd Paper: \U0001f7e2{paper_stats['won']}W / \U0001f534{paper_stats['lost']}L "
            f"({paper_stats['win_rate']:.0f}% WR) "
            f"P&L: ${paper_stats['total_pnl']:+.2f}\n"
        )
    send(text)


def send_status_report():
    """Send detailed status (triggered by /status command), split paper/live."""
    paused = state.get_bot_state("paused") == "true"
    today_stats = state.get_today_stats()
    live_all = state.get_all_time_stats(dry_run=0)
    paper_all = state.get_all_time_stats(dry_run=1)
    followed = state.get_followed_wallets()
    open_positions = state.get_all_open_positions()
    recent_trades = state.get_recent_closed_trades(5)

    balance = 0.0
    try:
        from portfolio import get_usdc_balance
        balance = get_usdc_balance()
    except Exception:
        pass

    peak_str = state.get_bot_state("peak_portfolio_usd")
    peak = float(peak_str) if peak_str else balance
    dd_pct = ((peak - balance) / peak * 100) if peak > 0 else 0

    status = "\u23f8 PAUSED" if paused else "\u2705 RUNNING"

    # Recent trades with color coding + paper/live tag
    recent_lines = []
    for t in recent_trades:
        badge = _result_badge(t["result"])
        pnl = t.get("pnl_usd", 0)
        tag = "\U0001f4dd" if t.get("dry_run") else "\U0001f4b5"
        recent_lines.append(
            f"  {tag} {badge} {t['market_slug'][:22]} ${pnl:+.2f}"
        )
    recent_str = "\n".join(recent_lines) if recent_lines else "  No closed trades yet"

    text = (
        f"\U0001f4cb <b>BOT STATUS</b>\n\n"
        f"Status: {status}\n"
        f"Mode: <b>{'DRY RUN' if cfg.DRY_RUN else 'LIVE'}</b>\n"
        f"Balance: ${balance:.2f}\n"
        f"Drawdown: {dd_pct:.1f}% from peak ${peak:.2f}\n"
        f"Following: {len(followed)} wallets\n"
        f"Open positions: {len(open_positions)}\n\n"
        f"\U0001f4c8 {_stats_block('Today', today_stats)}\n"
    )

    if live_all["total_trades"] > 0:
        text += f"\U0001f4b5 {_stats_block('Live (Real Money)', live_all)}\n"

    if paper_all["total_trades"] > 0:
        text += f"\U0001f4dd {_stats_block('Paper (Simulated)', paper_all)}\n"

    text += f"<b>Recent Trades:</b>\n{recent_str}"
    send(text)
