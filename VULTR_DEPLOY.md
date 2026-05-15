# Polymarket Copybot — Full Vultr Deployment Guide

**Scenario:** Your trading funds already live in your Polymarket account (USDC on Polygon, held by your Polymarket proxy wallet). You already have a MetaMask that is the "owner" of that proxy wallet. You want this bot running 24/7 on a Vultr VPS, copying the top 10 Polymarket leaderboard traders.

This guide is the single source of truth. Follow it top-to-bottom. Every command is copy-paste ready.

---

## Table of contents

0. [What this bot does, in one paragraph](#0-what-this-bot-does-in-one-paragraph)
1. [Pre-flight checklist (before touching any server)](#1-pre-flight-checklist)
2. [Create a Telegram bot and get your chat ID](#2-create-a-telegram-bot-and-get-your-chat-id)
3. [Create the Vultr server](#3-create-the-vultr-server)
4. [First SSH + harden the server](#4-first-ssh--harden-the-server)
5. [Install Node, Python, Bullpen CLI](#5-install-node-python-bullpen-cli)
6. [Log into Bullpen on the server (the critical step)](#6-log-into-bullpen-on-the-server-the-critical-step)
7. [Verify your Polymarket funds are visible to the CLI](#7-verify-your-polymarket-funds-are-visible-to-the-cli)
8. [Link your MetaMask wallet to the Bullpen-managed wallet](#8-link-your-metamask-wallet-to-the-bullpen-managed-wallet)
9. [Deploy the bot code](#9-deploy-the-bot-code)
10. [Configure the .env file](#10-configure-the-env-file)
11. [First dry-run (zero risk)](#11-first-dry-run-zero-risk)
12. [Install the systemd service for 24/7](#12-install-the-systemd-service-for-247)
13. [Expose the web dashboard securely](#13-expose-the-web-dashboard-securely)
14. [Day-1 through day-7 monitoring plan](#14-day-1-through-day-7-monitoring-plan)
15. [Going live: flipping DRY_RUN off](#15-going-live-flipping-dry_run-off)
16. [Known capabilities — what it does and does NOT do](#16-known-capabilities)
17. [Troubleshooting playbook](#17-troubleshooting-playbook)
18. [Daily / weekly / monthly operator tasks](#18-operator-tasks)

---

## 0. What this bot does, in one paragraph

Every 5 seconds the bot pulls Polymarket's public leaderboard via Bullpen CLI, picks the top 10 traders, and polls each wallet's activity feed. When a top trader opens a new position (BUY), the bot copies it with a fixed $10 position (configurable) using `bullpen polymarket buy`. It stores every copied trade in a SQLite database, tracks whether each one won or lost once the market resolves, computes cumulative P&L, sends colour-coded Telegram alerts, and exposes a web dashboard. A drawdown auto-pause kicks in if total P&L goes below -X% of peak equity. You can pause/resume/toggle dry-run from Telegram.

---

## 1. Pre-flight checklist

You need the following BEFORE you start:

- [ ] A Vultr account with a saved payment method (credit card / PayPal)
- [ ] Your MetaMask seed phrase backed up somewhere safe (you will NOT type it into the server — just making sure you have it)
- [ ] Your Polymarket proxy wallet address handy (open polymarket.com → top-right avatar → "Deposit" → the address shown is the proxy wallet)
- [ ] Your Polymarket account already has USDC on Polygon (you said yes — verify the balance at polymarket.com/portfolio)
- [ ] A phone with Telegram installed
- [ ] 30–60 minutes of uninterrupted time
- [ ] An SSH keypair on your Mac (we'll generate one in step 4 if you don't have one)

**Critical expectation-setting:** The Bullpen CLI uses its *own* Turnkey-managed wallet under the hood. Your Polymarket proxy wallet (which is owned by your MetaMask EOA) is a *different* wallet from the one Bullpen auto-creates when you run `bullpen login`. Step 8 explains how to reconcile this — you have two legitimate options.

---

## 2. Create a Telegram bot and get your chat ID

### 2.1 Create the bot

1. Open Telegram, search for **@BotFather**, start a chat.
2. Send `/newbot`.
3. Pick a name (e.g. `Mohit Polymarket Copybot`).
4. Pick a username ending in `bot` (e.g. `mohit_polymarket_copybot`).
5. BotFather replies with an HTTP API token like `1234567890:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`. **Save this.** This is your `TELEGRAM_BOT_TOKEN`.
6. Send `/setprivacy` → select your new bot → choose **Disable**. (Lets it read commands you send it.)

### 2.2 Get your chat ID

1. In Telegram, search for your brand-new bot and send it any message (e.g. "hello"). This is required — the bot must have received at least one message from you before it can see your chat.
2. On your Mac, run:
   ```bash
   curl -s "https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates" | python3 -m json.tool
   ```
3. Look for `"chat":{"id": 123456789, ...}`. That integer is your `TELEGRAM_CHAT_ID`. **Save it.**

### 2.3 Pick a command secret

Invent a random string like `x7k2q9p4` — this is your `TELEGRAM_COMMAND_SECRET`. It's used so that `/pause_x7k2q9p4` works but `/pause` alone doesn't — small protection in case someone else spams your bot.

You now have three secrets to save locally:
```
TELEGRAM_BOT_TOKEN=1234567890:AAH…
TELEGRAM_CHAT_ID=123456789
TELEGRAM_COMMAND_SECRET=x7k2q9p4
```

---

## 3. Create the Vultr server

1. Log into https://my.vultr.com
2. Click **Deploy +** → **Deploy New Server**
3. **Server type:** Cloud Compute — Shared CPU (cheapest, plenty for this bot)
4. **Location:** Pick one close to you *and* close to Polymarket's API. **New York (NJ)** or **Miami** are good — Polymarket is US-based.
5. **Image:** Ubuntu → **22.04 LTS x64**
6. **Plan:** $6/month — 1 vCPU, 1 GB RAM, 25 GB SSD, 1 TB bandwidth. This is enough.
7. **Additional features:**
   - ✅ Enable IPv6
   - ✅ Enable Auto Backups (+$1.20/month — worth it; lets you roll back if SQLite DB corrupts)
   - ❌ DDoS protection (not needed)
8. **SSH Keys:** We'll add one in a moment. For now click **New** and paste your public key:
   - On your Mac, run `cat ~/.ssh/id_ed25519.pub` (or `id_rsa.pub`). If the file doesn't exist, generate one first: `ssh-keygen -t ed25519 -C "vultr-copybot"` (press Enter for all defaults, set a passphrase if you want).
   - Copy the single-line output and paste it into Vultr's "SSH Key" box.
   - Label it `mac-laptop`.
9. **Hostname:** `copybot-vultr`
10. **Label:** `copybot-vultr`
11. Click **Deploy Now**.
12. Wait 60 seconds for provisioning. The server overview page will show an **IP address** — copy it. We'll call it `$SERVER_IP` from now on.

Total cost: **$7.20/month** ($6 server + $1.20 backups).

---

## 4. First SSH + harden the server

From your Mac:

```bash
# First login as root
ssh root@$SERVER_IP
# Accept fingerprint when prompted. You should land in a root shell.
```

Paste this entire block into the root shell (it's safe — read through first if you want):

```bash
# 4.1 — Update the system
apt update && apt upgrade -y

# 4.2 — Create a non-root user called 'copybot'
adduser --disabled-password --gecos "" copybot
usermod -aG sudo copybot

# 4.3 — Copy your SSH key to the new user
mkdir -p /home/copybot/.ssh
cp /root/.ssh/authorized_keys /home/copybot/.ssh/authorized_keys
chown -R copybot:copybot /home/copybot/.ssh
chmod 700 /home/copybot/.ssh
chmod 600 /home/copybot/.ssh/authorized_keys

# 4.4 — Allow copybot to sudo without a password (we'll still control via SSH key)
echo "copybot ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/copybot
chmod 440 /etc/sudoers.d/copybot

# 4.5 — Disable root SSH + password login
sed -i 's/^#\?PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config
sed -i 's/^#\?PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
systemctl restart ssh

# 4.6 — Firewall: only SSH (22) from anywhere, everything else blocked
apt install -y ufw
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw --force enable

# 4.7 — Fail2ban (ban bruteforce SSH attempts)
apt install -y fail2ban
systemctl enable --now fail2ban

# 4.8 — Auto security updates
apt install -y unattended-upgrades
dpkg-reconfigure -f noninteractive unattended-upgrades

# 4.9 — Install basic tools
apt install -y git curl build-essential python3 python3-venv python3-pip tmux htop jq sqlite3
```

Then log out and log back in as `copybot`:

```bash
exit
ssh copybot@$SERVER_IP
```

From here on, every command runs as `copybot`.

---

## 5. Install Node, Python, Bullpen CLI

Bullpen is distributed as an npm package, so you need Node 20+.

```bash
# 5.1 — Install Node 20 via NodeSource
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs
node --version   # should print v20.x.x
npm --version

# 5.2 — Install Bullpen CLI globally
sudo npm install -g @bullpenfi/cli@latest
bullpen --version   # should print 0.1.42 or higher

# 5.3 — Sanity: public command (no auth) should work
bullpen polymarket data leaderboard --output json --limit 3 | jq '.[0]'
```

If step 5.3 returns a JSON object with `rank: 1`, the CLI is installed and can reach Polymarket. Good.

---

## 6. Log into Bullpen on the server (the critical step)

The Bullpen CLI uses RFC 8628 device auth: the server prints a code and a URL, you open that URL in your laptop browser, type the code, and the server's CLI picks up the authenticated session. No keys ever leave your laptop.

**Important: run this inside a tmux session** so that if your SSH connection drops mid-flow, the login process survives:

```bash
tmux new -s bullpen-login
bullpen login
```

You will see output like:

```
Saving credentials to ~/.bullpen/credentials.json.
  Your login code:  XXXX-XXXX
  Open this URL to sign in:
  https://app.bullpen.fi/device
```

1. On your laptop, open https://app.bullpen.fi/device.
2. Sign in to Bullpen with Google / email / whatever you used before (or create a Bullpen account — it's free).
3. Type the 8-character code from the server into the box.
4. **Very important:** when the browser asks you to "create / link a Polymarket wallet", say **yes** and go all the way through. Do NOT close the tab early. This is what went wrong last time — the login completed but the Polymarket wallet association never happened, and every authenticated CLI call hung forever because `polymarket_address` was `null` in `credentials.json`.
5. Wait for the terminal on the server to print `Login successful` and return you to a prompt.

Detach the tmux session with `Ctrl+b` then `d`. Your shell returns to normal. (If you need to reattach later: `tmux attach -t bullpen-login`.)

### 6.1 Verify the credentials file is complete

```bash
python3 -c "
import json
d = json.load(open('/home/copybot/.bullpen/credentials.json'))
print('polymarket_address:', d.get('polymarket_address'))
print('polygon_signing_address:', d.get('polygon_signing_address'))
print('turnkey_wallet_id present:', bool(d.get('turnkey_wallet_id')))
print('access_token length:', len(d.get('access_token') or ''))
"
```

**Expected:**
- `polymarket_address` must be a `0x…` address, NOT `None`.
- `polygon_signing_address` must be a `0x…` address.
- `turnkey_wallet_id present: True`
- `access_token length` > 100

If `polymarket_address` is still `None` after a clean login, the login did not complete the Polymarket onboarding step. Run `bullpen logout` and redo step 6, being very careful to click through every browser prompt this time.

---

## 7. Verify your Polymarket funds are visible to the CLI

```bash
bullpen status
bullpen portfolio balances --output json | jq
bullpen polymarket positions --output json | jq
```

**Expected:** `bullpen status` shows `Logged in`, and the balances call returns real JSON (not a hang). If these calls hang for more than 20 seconds, step 6 did not complete properly — see troubleshooting.

### 7.1 Read the balance output carefully — this is where the "two wallets" issue becomes concrete

`bullpen portfolio balances` shows the USDC balance of **the wallet Bullpen created for you** (the Turnkey-managed polymarket_address). If you deposited USDC via MetaMask into your *original* Polymarket proxy wallet, that money is on a different address and will NOT show up here.

```bash
# The wallet Bullpen controls (this is the one the bot will trade with):
BULLPEN_PM_ADDR=$(python3 -c "import json; print(json.load(open('/home/copybot/.bullpen/credentials.json'))['polymarket_address'])")
echo "Bullpen-managed Polymarket wallet: $BULLPEN_PM_ADDR"

# Your existing Polymarket proxy wallet (the one you already funded):
# Get this from polymarket.com → avatar → Deposit → the 0x… address shown
echo "Your existing Polymarket wallet: 0xYOUR_EXISTING_ADDR"
```

If they are different (very likely), proceed to step 8. If by some luck they're the same, skip step 8.

---

## 8. Link your MetaMask wallet to the Bullpen-managed wallet

You have **two options**. Pick one.

### Option A (recommended for you) — Move funds from your existing Polymarket wallet to the Bullpen-managed Polymarket wallet

This is a one-time on-chain transfer. Both addresses live on Polygon.

1. Open MetaMask on your laptop.
2. Make sure MetaMask is on **Polygon** network. (If not: Settings → Networks → Add → Polygon, RPC https://polygon-rpc.com, chain ID 137, symbol MATIC, explorer https://polygonscan.com.)
3. Your MetaMask EOA address needs a tiny amount of MATIC for gas (~$0.50 worth is fine). If you don't have any, buy some via MetaMask's built-in buy feature or any exchange and send to your MetaMask Polygon address.
4. **The tricky part:** your USDC isn't in MetaMask directly — it's in your Polymarket proxy wallet which is *controlled* by your MetaMask. You need to withdraw from Polymarket first.
   - Go to https://polymarket.com → avatar top-right → **Withdraw**.
   - Destination address: `$BULLPEN_PM_ADDR` (the one from step 7.1).
   - Network: Polygon.
   - Amount: the amount you want the bot to trade with. I suggest starting with **$50–$100** total, not all of it.
   - Confirm in MetaMask.
   - Wait ~30 seconds for the tx to confirm.
5. Back on the server:
   ```bash
   bullpen portfolio balances --output json | jq '.[] | select(.chain=="polymarket" or .chain=="polygon")'
   ```
   You should now see your USDC in the Bullpen-managed wallet.

**Why this route?** It keeps your existing Polymarket account untouched (you can still trade on it manually from the web app), and it sandboxes the bot: the bot can only ever lose the amount you transferred to the Bullpen-managed wallet. If the bot misbehaves, you don't lose your whole bankroll.

### Option B (advanced) — Import your MetaMask mnemonic into Bullpen

Bullpen has a mode where it can sign with your existing key instead of creating its own Turnkey wallet. This would let the bot trade directly out of your existing Polymarket proxy wallet. **I do not recommend this** for a copybot because:
- You'd be putting your MetaMask seed phrase onto a $6/month VPS.
- One server compromise = total wallet compromise.
- The existing Bullpen CLI device-auth flow doesn't support this cleanly without `bullpen wallet import`, which is experimental.

If you still want to go this route, contact Bullpen support in their Discord — I will not guide you through putting your seed on a VPS.

### 8.1 Fund a tiny bit of MATIC for gas into the Bullpen wallet

The Bullpen-managed wallet needs a little MATIC (native token) to pay Polygon gas on trades. Send ~$1 worth of MATIC to `$BULLPEN_PM_ADDR` from any exchange that supports Polygon withdrawals (Coinbase, Kraken, Binance, or from MetaMask).

### 8.2 Approve Polymarket contracts for trading

The first time the bot tries to sell, Polymarket needs ERC-1155 approvals on the Bullpen wallet. Set them up now:

```bash
bullpen polymarket approve --yes
```

This should complete in 10–30 seconds. If it says "already approved", great — you're done.

### 8.3 Preflight check

```bash
bullpen polymarket preflight
```

All green checkmarks = ready to trade.

---

## 9. Deploy the bot code

### 9.1 Copy the project from your Mac to the server

On your Mac, from the `Downloads` directory:

```bash
# Tar everything except junk
cd /Users/mohitbalani/Downloads
tar --exclude='polymarket-copybot/venv' \
    --exclude='polymarket-copybot/__pycache__' \
    --exclude='polymarket-copybot/data/state.db' \
    --exclude='polymarket-copybot/logs/*.log' \
    -czf /tmp/copybot.tar.gz polymarket-copybot

# Copy to server
scp /tmp/copybot.tar.gz copybot@$SERVER_IP:/home/copybot/
```

On the server:

```bash
cd /home/copybot
tar -xzf copybot.tar.gz
rm copybot.tar.gz
ls polymarket-copybot/
```

You should see `bot.py`, `config.py`, `state.py`, `leaderboard.py`, `tracker.py`, `filters.py`, `portfolio.py`, `executor.py`, `notifier.py`, `telegram_bot.py`, `dashboard.py`, `copybot.service`, `requirements.txt`, `VULTR_DEPLOY.md`, etc.

### 9.2 Install Python dependencies in a venv

```bash
cd /home/copybot/polymarket-copybot
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
# The requirements.txt only has python-dotenv and requests. Those are small and quick.
```

### 9.3 Create data / logs directories

```bash
mkdir -p data logs
chmod 700 data logs
```

---

## 10. Configure the .env file

```bash
cd /home/copybot/polymarket-copybot
cp .env .env.backup 2>/dev/null || true   # backup placeholder if present
nano .env
```

Paste this, then edit the placeholder values:

```ini
# ── Telegram (required) ───────────────────────────────────────
TELEGRAM_BOT_TOKEN=1234567890:AAH-paste-real-token-here
TELEGRAM_CHAT_ID=123456789
TELEGRAM_COMMAND_SECRET=x7k2q9p4

# ── Leaderboard ───────────────────────────────────────────────
TOP_N_TRADERS=10
LEADERBOARD_PERIOD=all

# ── Polling ───────────────────────────────────────────────────
POLL_INTERVAL_SECONDS=10
RATE_LIMIT_BACKOFF_SECONDS=60
RESOLUTION_CHECK_INTERVAL=300

# ── Trade sizing — START SMALL ────────────────────────────────
FIXED_TRADE_USD=5.00
MAX_TRADE_USD=25.00

# ── Trade filters ─────────────────────────────────────────────
MAX_MARKET_PRICE=0.90
COPY_SELLS=true

# ── Risk: drawdown auto-pause ─────────────────────────────────
DRAWDOWN_PAUSE_PCT=15.0
STARTING_PORTFOLIO_USD=0

# ── Execution ─────────────────────────────────────────────────
# DRY_RUN=true means "log what I would have done, don't actually trade"
# Keep this true for at least 48 hours of paper trading before flipping.
DRY_RUN=true

# ── Paths ─────────────────────────────────────────────────────
STATE_DB=./data/state.db
LOG_FILE=./logs/copybot.log
```

Save (Ctrl+O, Enter, Ctrl+X) and lock down permissions:

```bash
chmod 600 .env
```

### Why these specific numbers (for a ~$100 starting bankroll)

| Setting | Value | Reasoning |
|---|---|---|
| `FIXED_TRADE_USD=5` | 5% of bankroll per trade | Lets you absorb 20 losing trades in a row before going broke |
| `MAX_TRADE_USD=25` | Hard cap in case of bug | Even a misconfigured whale sizer can't blow up one trade |
| `POLL_INTERVAL_SECONDS=10` | Moderate | Balances freshness vs rate limits. Bullpen's free tier hits limits at ~5s polling |
| `MAX_MARKET_PRICE=0.90` | Skip near-resolved | Don't pay 94¢ for a 97¢ outcome, bad R:R |
| `DRAWDOWN_PAUSE_PCT=15` | Pause if -15% from peak | Forces you to review before throwing more good money after bad |
| `DRY_RUN=true` | Paper trading | Always start here |

---

## 11. First dry-run (zero risk)

### 11.1 One-shot cycle to validate config

```bash
cd /home/copybot/polymarket-copybot
source venv/bin/activate
python3 bot.py --dry-run --once 2>&1 | tee logs/first_run.log
```

**What you should see in the log** (takes ~15–30 seconds):

1. `=== Configuration Summary ===` with your values
2. `Fetched 10 traders from leaderboard`
3. `Portfolio snapshot: $XX.XX`
4. `Checking N traders for new activity`
5. `[DRY RUN] Would BUY $5 of "..." on market ...` OR `No new trades to copy` (if none of the top 10 traded in the last polling window)
6. `Telegram ping: status report sent` (check your phone — you should see a message from your bot)

**If step 6 doesn't happen:**
- The bot token or chat ID is wrong. Run the `getUpdates` curl from step 2.2 again.

**If steps 2 or 3 hang forever:**
- The Bullpen login didn't fully complete. Redo step 6 and step 7.

**If you see `rate limit exceeded`:**
- Increase `POLL_INTERVAL_SECONDS` to 15 or 20 and retry.

### 11.2 Run for 5 minutes in the foreground

```bash
python3 bot.py --dry-run 2>&1 | tee -a logs/foreground.log
```

Let it run 5 minutes, watch the output, then Ctrl+C.

On Telegram, try the commands:

| Command | What it does |
|---|---|
| `/status_x7k2q9p4` | Prints current equity, #trades today, win rate |
| `/pnl_x7k2q9p4` | P&L breakdown (today, 7d, all-time) |
| `/pause_x7k2q9p4` | Stops opening new trades (open ones keep tracking) |
| `/resume_x7k2q9p4` | Re-enables trading |
| `/dryrun_on_x7k2q9p4` | Force dry-run on |
| `/dryrun_off_x7k2q9p4` | Disable dry-run (DON'T DO THIS YET) |

If all commands work → move on.

---

## 12. Install the systemd service for 24/7

The project ships `copybot.service`. Copy it into systemd:

```bash
sudo cp /home/copybot/polymarket-copybot/copybot.service /etc/systemd/system/copybot.service
sudo systemctl daemon-reload
sudo systemctl enable copybot
sudo systemctl start copybot

# Confirm it's running
sudo systemctl status copybot --no-pager
```

You should see `active (running)`. If it says `failed`, check logs:

```bash
sudo journalctl -u copybot -n 100 --no-pager
```

### 12.1 Useful service commands

```bash
sudo systemctl status copybot           # current state
sudo systemctl restart copybot          # bounce the bot (e.g. after .env edit)
sudo systemctl stop copybot             # halt
sudo systemctl start copybot            # start
sudo journalctl -u copybot -f           # live tail logs
sudo journalctl -u copybot --since "1 hour ago"   # recent history
```

The `Restart=always` directive means if the bot crashes for any reason, systemd restarts it 30 seconds later. Combined with auto-updates and fail2ban, this setup is genuinely 24/7.

---

## 13. Expose the web dashboard securely

The dashboard runs on port 3456. We do NOT want to expose port 3456 to the public internet. Instead, tunnel it through SSH.

### 13.1 Enable the dashboard on the bot

Edit the systemd unit's `ExecStart` line to add `--dashboard`:

```bash
sudo nano /etc/systemd/system/copybot.service
```

Change:
```
ExecStart=/home/copybot/polymarket-copybot/venv/bin/python bot.py
```
to:
```
ExecStart=/home/copybot/polymarket-copybot/venv/bin/python bot.py --dashboard
```

Save, then:
```bash
sudo systemctl daemon-reload
sudo systemctl restart copybot
```

### 13.2 View the dashboard from your Mac via SSH tunnel

On your Mac (not the server):

```bash
ssh -N -L 3456:localhost:3456 copybot@$SERVER_IP
```

Leave that terminal running. Then open http://localhost:3456 in your browser. You'll see the whales tab, live feed tab, and my-trades tab with all the won/lost colour coding.

When you're done looking, Ctrl+C the SSH tunnel. Port 3456 is never reachable from the public internet, which is the whole point.

---

## 14. Day-1 through day-7 monitoring plan

### Day 0 (today): dry-run goes live

- Set `DRY_RUN=true` in `.env`, restart service.
- Send yourself a Telegram `/status_` ping every few hours to confirm heartbeat.
- Let it run overnight.

### Day 1: first review

- Open the dashboard via SSH tunnel.
- Look at the **Live Feed** tab: did the top 10 traders do anything in the last 24h?
- Look at the **My Trades** tab: how many trades did the bot *think* it would have made?
- Check the P&L section: paper P&L after 24h.
- Is the bot actually catching trades, or is the top 10 quiet? If quiet, consider widening to top 20 (`TOP_N_TRADERS=20`).

### Day 2–3: tune

- If the bot opened 0 dry-run trades, something is wrong with your filters (probably `MAX_MARKET_PRICE=0.90` is filtering too much if whales chase high-probability trades) — lower to 0.85 or bump filter logic.
- If the bot opened 50 trades in a day, it's too aggressive — increase `POLL_INTERVAL_SECONDS`, narrow leaderboard, or add a minimum trade size.

### Day 4–7: profitability check

By end of day 7 you want to answer this question: **"If I had been live, would this bot have made or lost money?"**

Open the dashboard or run:
```bash
sqlite3 /home/copybot/polymarket-copybot/data/state.db '
SELECT
  COUNT(*) AS total_trades,
  SUM(CASE WHEN result="won" THEN 1 ELSE 0 END) AS wins,
  SUM(CASE WHEN result="lost" THEN 1 ELSE 0 END) AS losses,
  SUM(CASE WHEN result="open" THEN 1 ELSE 0 END) AS open,
  ROUND(SUM(pnl_usd), 2) AS total_pnl
FROM copied_positions;
'
```

**Thresholds:**
- **> 55% win rate AND positive P&L** → bot is plausibly profitable. Consider going live with small size.
- **45–55% win rate, small +/- P&L** → noise. Run another 7 days.
- **< 45% win rate OR negative P&L** → the top 10 leaderboard traders aren't a good copy source right now. Do not go live. Consider switching to smart-money feed (`bullpen polymarket data smart-money`) as the signal source.

**Why 7 days minimum:** Polymarket markets have high variance. One hot week can look like skill when it's luck. Seven days with 20+ trades gives you a minimally trustworthy sample.

---

## 15. Going live: flipping DRY_RUN off

ONLY after the 7-day dry-run review shows positive numbers:

```bash
nano /home/copybot/polymarket-copybot/.env
# change DRY_RUN=true to DRY_RUN=false
# save

sudo systemctl restart copybot
sudo journalctl -u copybot -f
```

Watch the first real trade happen. You should see `[LIVE] BUY ... tx_hash=0x…` in the log, and a colour-coded Telegram alert on your phone.

After the first successful real trade, walk away. Resist the urge to micro-manage.

---

## 16. Known capabilities

### What this bot CAN do

✅ Pull the top 10 Polymarket leaderboard traders every cycle (via Bullpen public API)
✅ Monitor each top trader's on-chain activity feed
✅ Detect new BUY and SELL trades in near real-time (5–15 s lag)
✅ Copy BUYs with a fixed USD size (`FIXED_TRADE_USD`)
✅ Copy SELLs when the bot already holds the corresponding position (if `COPY_SELLS=true`)
✅ Skip trades above a price threshold (avoid paying 95¢ for a 97¢ outcome)
✅ Skip duplicate trades (deduped by transaction hash)
✅ Hard cap on any single trade (`MAX_TRADE_USD`)
✅ Auto-pause if drawdown exceeds `DRAWDOWN_PAUSE_PCT` from peak equity
✅ Detect market resolution automatically and mark positions won/lost
✅ Track per-trade P&L and cumulative P&L in SQLite
✅ Send colour-coded Telegram alerts on every trade, every resolution, and daily P&L summary
✅ Remote-control via Telegram commands (pause, resume, status, dry-run toggle)
✅ Web dashboard with whales tab, live feed, my-trades tab
✅ Survive crashes via systemd restart
✅ Survive reboots (systemd enabled at boot)

### What this bot does NOT do

❌ It does **not** chase orderbook depth — it sends market-like orders at the best ask. Big fills on thin markets can slip.
❌ It does **not** respect slippage tolerance — if a market suddenly moves 10% in the 2 seconds between detection and execution, it still fills.
❌ It does **not** do limit orders or sophisticated entries.
❌ It does **not** hedge or short — Polymarket's "no" outcome is a separate position the bot would buy, not a short.
❌ It does **not** recompute leader ranks mid-cycle — leaderboard is refreshed every cycle but traders that drop out are only stopped from being copied on the next cycle.
❌ It does **not** verify the leader's intent — if trader #1 accidentally fat-fingers a $50k trade, the bot copies the direction.
❌ It does **not** withdraw profits automatically. You have to manually sell positions and withdraw.
❌ It does **not** do tax reporting.
❌ It does **not** protect against Bullpen API outages beyond a 60-second backoff and restart.
❌ It is **not** a substitute for understanding the markets you're trading.

### Failure modes you should know about

| Failure | Impact | Mitigation |
|---|---|---|
| Bullpen CLI crashes / API outage | Bot stops trading, restarts via systemd | Acceptable — wait it out |
| SQLite DB corrupts | Lose trade history, open positions still on Polymarket | Vultr auto-backups; also `sqlite3 data/state.db .backup weekly.db` |
| `polymarket_address` goes null after re-login | All auth calls hang | Don't re-login unless necessary; if you must, verify step 6.1 every time |
| MATIC balance hits zero | Trades fail (no gas) | Bot sends Telegram alert; top up manually |
| A top trader turns out to be a wash-trader pumping their own position | You buy the dump | Use the 7-day dry-run to filter out such traders; manually remove via dashboard |
| Polymarket changes API | Bot breaks silently | Run `bullpen upgrade` weekly; check logs daily |
| Leader posts a huge trade, bot copies at $5, leader exits profitably at $50k | Bot only captures its $5 upside | By design. Raise `FIXED_TRADE_USD` if you trust the signal |

---

## 17. Troubleshooting playbook

### Symptom: `bullpen portfolio balances` hangs with no output

**Cause:** `polymarket_address` is `None` in `~/.bullpen/credentials.json` (incomplete login).

**Fix:**
```bash
bullpen logout
tmux new -s relogin
bullpen login
# Complete THE ENTIRE browser flow including the Polymarket wallet linking step
# Verify:
python3 -c "import json; print(json.load(open('/home/copybot/.bullpen/credentials.json')).get('polymarket_address'))"
# Should print 0x…, not None
```

### Symptom: bot started, no Telegram messages arriving

1. Is the token right? `curl -s "https://api.telegram.org/bot<TOKEN>/getMe"` should return JSON with your bot's info.
2. Is the chat ID right? `curl -s "https://api.telegram.org/bot<TOKEN>/getUpdates"` — send a new message to the bot first.
3. Check the log: `sudo journalctl -u copybot --since "10 min ago" | grep -i telegram`

### Symptom: `rate limit exceeded` or 429 errors

```bash
nano .env
# Increase POLL_INTERVAL_SECONDS from 10 to 20
sudo systemctl restart copybot
```

### Symptom: bot copies trades but none ever resolve to won/lost

- Check `RESOLUTION_CHECK_INTERVAL` — default 300s (5 min). The bot only polls price data every 5 minutes for resolution.
- Resolution detection uses `last_price >= 0.99` for "won" and `<= 0.01` for "lost". If Polymarket's price data lags, this can be delayed by up to an hour.

### Symptom: service fails to start

```bash
sudo systemctl status copybot
sudo journalctl -u copybot -n 200 --no-pager
```

Most common causes:
1. `.env` has a syntax error (missing quote, stray space around `=`)
2. Venv path in the `.service` file doesn't match
3. `working_directory` in the `.service` file doesn't match where you extracted

### Symptom: dashboard shows all zeros

- Make sure you added `--dashboard` to the systemd `ExecStart` (step 13.1).
- The bot has to actually run at least one cycle before the DB has anything. Wait 2 minutes.

### Nuclear option: wipe and start over

```bash
sudo systemctl stop copybot
cd /home/copybot/polymarket-copybot
rm -f data/state.db
sudo systemctl start copybot
```

This wipes trade history but keeps Bullpen credentials. Use it if the DB ever gets weird.

---

## 18. Operator tasks

### Daily (30 seconds)

- Open Telegram, send `/status_<secret>`. Confirm heartbeat, win rate, equity.

### Weekly (5 minutes)

- SSH in, `sudo journalctl -u copybot --since "7 days ago" | grep -iE "error|warn"` — check for recurring errors.
- Open the dashboard via SSH tunnel, look at the trade history.
- Check MATIC balance on the Bullpen wallet — top up if < $0.50.
- `sudo apt update && sudo apt upgrade -y` — system patches.
- `sudo npm install -g @bullpenfi/cli@latest` — CLI patches.
- `bullpen status` — confirm session is still valid (sessions last 30 days, auto-refresh).

### Monthly

- Pull profits manually: open Polymarket via the Bullpen wallet's private key in MetaMask or use `bullpen polymarket withdraw`.
- Review the 30-day P&L. Retune trade size based on bankroll growth/shrinkage (Kelly-ish: never risk more than ~5% of current bankroll per trade).
- Re-login to Bullpen if the session is about to expire (`bullpen status` shows session expiration).

### If you go on vacation

- `/pause_<secret>` from Telegram — bot stops opening new trades but keeps tracking old ones.
- Check in once a day via `/status_<secret>` to confirm it's alive.
- On return, `/resume_<secret>`.

### If things go really wrong

- `/pause_<secret>` first.
- SSH in, `sudo systemctl stop copybot`.
- Open Polymarket in a browser via your MetaMask to manually manage positions.
- Debug offline.

---

## Appendix A: quick reference card

```
# SSH in
ssh copybot@$SERVER_IP

# Live log tail
sudo journalctl -u copybot -f

# Restart bot
sudo systemctl restart copybot

# Dashboard tunnel (run on Mac)
ssh -N -L 3456:localhost:3456 copybot@$SERVER_IP
# then http://localhost:3456

# Edit config, then restart
nano /home/copybot/polymarket-copybot/.env && sudo systemctl restart copybot

# DB query: P&L summary
sqlite3 /home/copybot/polymarket-copybot/data/state.db 'SELECT result, COUNT(*), ROUND(SUM(pnl_usd),2) FROM copied_positions GROUP BY result;'

# Emergency pause (in Telegram)
/pause_x7k2q9p4
```

## Appendix B: cost summary

| Item | Cost |
|---|---|
| Vultr Cloud Compute $6 plan | $6.00/month |
| Vultr auto-backups | $1.20/month |
| Telegram | free |
| Bullpen CLI | free (alpha) |
| Trading gas (Polygon MATIC) | ~$0.01–$0.10 per trade |
| **Total infra** | **~$7.20/month** |

## Appendix C: what "done" looks like

You know you've finished this guide when all of the following are true:

- [ ] `sudo systemctl status copybot` shows `active (running)`
- [ ] `/status_<secret>` on Telegram returns a message within 2 seconds
- [ ] Dashboard loads at http://localhost:3456 via SSH tunnel
- [ ] `bullpen portfolio balances` returns real JSON (no hang)
- [ ] USDC balance > 0 on the Bullpen-managed Polymarket wallet
- [ ] MATIC balance > $0.50 on the same wallet
- [ ] `polymarket preflight` returns all green
- [ ] The bot has run for at least 7 days in `DRY_RUN=true` with positive paper P&L before flipping to live

Good luck. Start small. Stay paused when in doubt.
