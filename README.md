# Polymarket Copybot

Monitors Polymarket's top 10 leaderboard traders using the Bullpen CLI and automatically copies their trades 24/7. Enforces risk limits, tracks individual trade outcomes (won/lost) with P&L, notifies via Telegram with color-coded alerts, and runs on a VPS managed by systemd.

---

## Prerequisites

- Polymarket account with USDC balance
- Bullpen CLI authenticated (`bullpen login`)
- Vultr VPS (Ubuntu 22.04, 1GB RAM) — or any Linux server
- Telegram bot token + chat ID

---

## Vultr VPS Setup (Step-by-Step)

### STEP 1 — Create your server

1. Go to https://my.vultr.com -> Deploy New Server
2. Choose: Cloud Compute -- Shared CPU
3. Location: pick closest to you
4. OS: Ubuntu 22.04 LTS x64
5. Plan: Regular Cloud Compute -> 1 vCPU, 1GB RAM, 25GB SSD (~$6/mo)
6. SSH Keys: Add your public key BEFORE deploying
7. Server hostname: `polymarket-bot`
8. Click Deploy

### STEP 2 — Get your SSH key

If you don't have one already:

```bash
ssh-keygen -t ed25519 -C "polymarket-bot"
cat ~/.ssh/id_ed25519.pub
```

Copy the output and paste it into Vultr SSH Keys section.

### STEP 3 — First SSH login (as root)

```bash
ssh root@YOUR_SERVER_IP
```

### STEP 4 — Run server setup script

```bash
curl -fsSL https://raw.githubusercontent.com/YOUR_USERNAME/polymarket-copybot/main/scripts/setup_server.sh | bash
```

This installs Python 3.11, Node.js, Bullpen CLI, sets up UFW + fail2ban, creates a `copybot` user, and disables root SSH.

### STEP 5 — Reconnect as copybot user

```bash
# Exit root session, then:
ssh copybot@YOUR_SERVER_IP
```

> Root SSH is now disabled for security.

### STEP 6 — Authenticate Bullpen CLI

```bash
bullpen login
# Follow the prompts — stores credentials in ~/.bullpen/config.toml
```

### STEP 7 — One-time USDC approval

```bash
bullpen polymarket approve --yes
# Required once to allow trading — gasless, no MATIC needed
```

### STEP 8 — Create a Telegram Bot

1. Open Telegram -> search @BotFather
2. Send `/newbot` -> follow prompts -> copy the API token
3. Send `/start` to your new bot
4. Get your chat ID: visit `https://api.telegram.org/bot{YOUR_TOKEN}/getUpdates` after sending your bot a message -- find `"chat":{"id":XXXXXXX}`

### STEP 9 — Deploy the bot

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/YOUR_USERNAME/polymarket-copybot/main/scripts/deploy.sh)
```

### STEP 10 — Configure .env

```bash
nano /home/copybot/polymarket-copybot/.env
```

Fill in:
- `TELEGRAM_BOT_TOKEN=` — from BotFather
- `TELEGRAM_CHAT_ID=` — your personal chat ID
- `TELEGRAM_COMMAND_SECRET=` — make this something only you know
- `FIXED_TRADE_USD=10.00` — how much to copy per trade
- `MAX_TRADE_USD=50.00` — hard cap per single trade
- `DRAWDOWN_PAUSE_PCT=10.0` — auto-pause threshold

### STEP 11 — Test with dry run (DO THIS FIRST)

```bash
cd ~/polymarket-copybot
./venv/bin/python bot.py --dry-run --once
```

Should print one full cycle with no real trades executed. Check your Telegram -- you should get a startup message.

### STEP 12 — Start the live bot

```bash
sudo systemctl start copybot
sudo systemctl status copybot      # should show 'active (running)'
sudo journalctl -u copybot -f      # tail live logs
```

### STEP 13 — Verify it's working

Send your Telegram bot: `/status_{YOUR_SECRET}`

You should get back the current bot status within seconds, including win/loss record and P&L.

---

## Telegram Commands

| Command | What it does |
|---|---|
| `/status_{SECRET}` | Current status, balance, positions, drawdown, win/loss record |
| `/pause_{SECRET}` | Pause the bot (no new trades) |
| `/resume_{SECRET}` | Resume after pause or auto-pause |
| `/pnl_{SECRET}` | Get full P&L report with win/loss breakdown |
| `/dryrun_on_{SECRET}` | Switch to dry-run mode without restarting |
| `/dryrun_off_{SECRET}` | Switch back to live mode |

---

## Trade Tracking & P&L

Every trade is individually tracked with win/loss status:

- **Won** (green) — Position resolved in your favor, or sold at profit
- **Lost** (red) — Position resolved against you, or sold at loss
- **Open** (blue) — Position still active, awaiting resolution

### Telegram Notifications

All trade notifications are color-coded:
- Buy confirmations show entry details
- Sell/close notifications show P&L with green (profit) or red (loss) indicators
- Market resolution notifications automatically flag each position as won/lost
- Daily P&L reports include win rate bar chart and full breakdown

### What's tracked

- Individual trade P&L (entry cost vs. proceeds/resolution)
- Win/loss/open counts (today + all-time)
- Win rate percentage
- Cumulative profit and loss totals
- Recent trade history with color-coded results

---

## Risk Controls

- **Hard cap**: No single trade exceeds `MAX_TRADE_USD`
- **Auto-pause**: Bot pauses and alerts you when portfolio drops `DRAWDOWN_PAUSE_PCT`% from peak
- **Price filter**: Skips any market priced above 90 cents (near-resolved, no upside)
- **Deduplication**: Every trade ID is stored -- never double-copies the same trade
- **Balance check**: Rejects trades when USDC balance is too low

---

## Monitoring & Logs

- Live logs: `sudo journalctl -u copybot -f`
- Log files: `~/polymarket-copybot/logs/copybot.log` (rotated at 10MB, 7 backups)
- Systemd auto-restarts bot within 30 seconds of any crash
- Hourly heartbeat via Telegram with win/loss record
- Daily P&L report at midnight UTC

---

## Updating the Bot

```bash
cd ~/polymarket-copybot
git pull
./venv/bin/pip install -r requirements.txt
sudo systemctl restart copybot
```

---

## Project Structure

```
polymarket-copybot/
  bot.py                  # Main entry point + main loop
  config.py               # Loads + validates .env
  leaderboard.py          # Fetches top 10, auto follow/unfollow
  tracker.py              # Polls tracker trades, deduplicates
  executor.py             # Executes market buys/sells, tracks P&L
  portfolio.py            # Reads balances + positions
  risk.py                 # Enforces max $ per trade hard cap
  filters.py              # Pre-trade filters (>90c skip)
  state.py                # SQLite: seen trades, positions, win/loss stats
  notifier.py             # Telegram alerts, color-coded win/loss, daily P&L
  drawdown.py             # Tracks portfolio value, auto-pause logic
  telegram_bot.py         # Inbound Telegram command handler
  .env.example            # All required env vars with descriptions
  requirements.txt        # python-dotenv, requests
  copybot.service         # systemd unit file
  scripts/
    setup_server.sh       # Full Vultr server setup (run once as root)
    deploy.sh             # Pull latest + restart service
```

---

## Important Notes

- **Poll interval**: Default 5 seconds is aggressive. If you see rate-limit errors, increase `POLL_INTERVAL_SECONDS` to 60 or higher.
- **Step 0**: Before going live, run the bullpen CLI commands manually to verify JSON field names match the parser expectations. Each parser module has comments showing assumed field names.
- **Dry run first**: Always test with `--dry-run --once` before going live.
- **Market resolution**: The bot checks for market resolutions every 5 minutes (configurable via `RESOLUTION_CHECK_INTERVAL`) and automatically flags positions as won/lost.
