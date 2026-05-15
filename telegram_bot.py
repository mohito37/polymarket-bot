"""
telegram_bot.py — Inbound Telegram command handler (pause/resume/status/pnl).

Polls getUpdates with offset tracking. Called once per main loop cycle.
Security: only responds to messages from TELEGRAM_CHAT_ID with correct secret.
"""

import logging
import requests
from config import cfg
import state
import notifier

log = logging.getLogger("copybot.telegram_bot")

TELEGRAM_UPDATES_URL = "https://api.telegram.org/bot{token}/getUpdates"

_last_update_id = 0


def process_commands():
    """Poll for new Telegram commands and execute them."""
    global _last_update_id

    if not cfg.TELEGRAM_BOT_TOKEN or not cfg.TELEGRAM_CHAT_ID:
        return

    url = TELEGRAM_UPDATES_URL.format(token=cfg.TELEGRAM_BOT_TOKEN)
    params = {"offset": _last_update_id + 1, "timeout": 0, "limit": 10}

    try:
        resp = requests.get(url, params=params, timeout=5)
        if resp.status_code != 200:
            return
        data = resp.json()
    except Exception as e:
        log.debug(f"Telegram poll error: {e}")
        return

    if not data.get("ok"):
        return

    for update in data.get("result", []):
        update_id = update.get("update_id", 0)
        if update_id > _last_update_id:
            _last_update_id = update_id

        message = update.get("message", {})
        chat_id = str(message.get("chat", {}).get("id", ""))
        text = message.get("text", "").strip()

        # Security: only accept from configured chat
        if chat_id != str(cfg.TELEGRAM_CHAT_ID):
            log.debug(f"Ignoring message from unauthorized chat: {chat_id}")
            continue

        _handle_command(text)


def _handle_command(text: str):
    """Parse and execute a command."""
    secret = cfg.TELEGRAM_COMMAND_SECRET
    if not secret:
        log.warning("TELEGRAM_COMMAND_SECRET not set — ignoring commands")
        return

    text = text.strip()
    if not text.startswith("/"):
        return

    # Map commands to handlers
    commands = {
        f"/pause_{secret}": _cmd_pause,
        f"/resume_{secret}": _cmd_resume,
        f"/status_{secret}": _cmd_status,
        f"/positions_{secret}": _cmd_positions,
        f"/dryrun_on_{secret}": _cmd_dryrun_on,
        f"/dryrun_off_{secret}": _cmd_dryrun_off,
        f"/pnl_{secret}": _cmd_pnl,
    }

    handler = commands.get(text)
    if handler:
        log.info(f"Executing Telegram command: {text.split('_')[0]}_***")
        handler()
    else:
        log.debug(f"Unknown or unauthorized command: {text[:20]}...")


def _cmd_pause():
    state.set_bot_state("paused", "true")
    notifier.send("\u23f8\ufe0f <b>Bot PAUSED</b> via Telegram command.\nSend /resume_{} to resume.".format(
        cfg.TELEGRAM_COMMAND_SECRET
    ))
    log.info("Bot paused via Telegram command")


def _cmd_resume():
    state.set_bot_state("paused", "false")
    notifier.send("\u25b6\ufe0f <b>Bot RESUMED</b> via Telegram command.")
    log.info("Bot resumed via Telegram command")


def _cmd_status():
    notifier.send_status_report()


def _cmd_dryrun_on():
    cfg.DRY_RUN = True
    state.set_bot_state("dry_run_override", "true")
    notifier.send("\U0001f9ea <b>DRY RUN mode ON</b> — no real trades will execute.")
    log.info("Switched to DRY RUN mode via Telegram")


def _cmd_dryrun_off():
    cfg.DRY_RUN = False
    state.set_bot_state("dry_run_override", "false")
    notifier.send("\U0001f525 <b>LIVE mode ON</b> — real trades will execute!")
    log.info("Switched to LIVE mode via Telegram")


def _cmd_positions():
    notifier.send_position_summary()


def _cmd_pnl():
    notifier.send_daily_pnl()
