# Polymarket Copybot — The "Explain Like I'm 5" Guide

---

## What Does This Bot Actually Do?

Imagine the best poker players in the world sit at a public table, and everyone can see their cards. That's Polymarket — every trade is public on the blockchain.

This bot:
1. **Watches** the top 10 most profitable traders on Polymarket (the "whales")
2. **When a whale buys** something, the bot automatically buys the same thing with your money
3. **When the market resolves**, the bot checks if you won or lost, colors it green or red, and keeps a running score
4. **Sends you Telegram messages** every time something happens, so you know what's going on even when you're not looking

**The idea**: if the best traders are right more than they're wrong, copying them should make money over time. The bot tracks every single trade so you can see the proof.

---

## Before You Start — Is This Actually Profitable?

**IMPORTANT**: Don't deploy with real money until you prove it works. Here's how:

### Step 1: Run in Paper Mode First (Fake Money)

The bot has a "dry run" mode that does everything *except* spend real money. It tracks what *would have happened* if you copied every trade. Run this for **at least 1-2 weeks** before risking real money.

### Step 2: Look at the Numbers

After a week of paper trading, check your dashboard or send `/pnl_{SECRET}` to Telegram. You want to see:

| Metric | What it means | Good sign | Bad sign |
|---|---|---|---|
| **Win Rate** | % of trades that made money | Above 55% | Below 45% |
| **Total P&L** | Total profit minus losses | Green / positive | Red / negative |
| **Total Profit** | Sum of all winning trades | Growing | Flat |
| **Total Loss** | Sum of all losing trades | Smaller than profit | Bigger than profit |
| **Won / Lost** | Count of wins vs losses | More green than red | More red than green |

### Step 3: The Reality Check

- A **60% win rate** with $10 trades means: for every 10 trades, you win 6 ($60) and lose 4 ($40) = **+$20 profit**
- A **50% win rate** means you're breaking even (minus fees) = probably not worth it
- A **40% win rate** means you're losing money = turn it off

### Step 4: When to Go Live

Only switch to real money when:
- [ ] Paper trading for 1+ weeks
- [ ] Win rate consistently above 55%
- [ ] Total P&L is positive
- [ ] You're comfortable losing the amount in `FIXED_TRADE_USD`

---

## The Full Setup — Step by Step

### PHASE 1: Get Your Accounts Ready (15 minutes)

#### Step 1.1 — Polymarket Account

1. Go to https://polymarket.com
2. Click "Sign Up" or "Connect Wallet"
3. Connect your **MetaMask wallet**
   - If you don't have MetaMask: install it from https://metamask.io
   - Create a wallet, write down your seed phrase, keep it SAFE
4. Polymarket will create a "proxy wallet" for you — this is the trading wallet
5. **Deposit USDC**:
   - You need USDC (a dollar-pegged stablecoin)
   - If you have USDC on Ethereum: Polymarket will bridge it to Polygon for you automatically
   - If you don't have USDC: buy some on Coinbase/Binance, withdraw as USDC on Polygon network to your MetaMask address, then deposit to Polymarket
   - **Start with $50-100** for testing. Don't go crazy.

#### Step 1.2 — Telegram Bot

1. Open Telegram on your phone
2. Search for **@BotFather** (it has a blue checkmark)
3. Send it the message: `/newbot`
4. It'll ask for a name → type something like `My Polymarket Bot`
5. It'll ask for a username → type something like `mypolybot_123_bot` (must end in `bot`)
6. **BotFather gives you a token** that looks like: `7123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx`
7. **SAVE THIS TOKEN** — copy it somewhere safe

Now get your chat ID:
1. Send your new bot any message (like "hello")
2. Open this URL in your browser (replace YOUR_TOKEN with the actual token):
   ```
   https://api.telegram.org/botYOUR_TOKEN/getUpdates
   ```
3. Look for `"chat":{"id":123456789}` — that number is your **chat ID**
4. **SAVE THIS CHAT ID**

Pick a **command secret** — this is a password so only YOU can control the bot via Telegram. Something like: `mybot2026`

#### Step 1.3 — Install Bullpen CLI (on your computer)

Open Terminal and run:

```bash
# If you have Homebrew (Mac):
brew install bullpenfi/tap/bullpen

# Or if you have Node.js:
npm install -g @bullpenfi/cli
```

Verify it works:
```bash
bullpen --version
# Should show something like: bullpen 0.1.36 (Alpha)
```

#### Step 1.4 — Log into Bullpen

```bash
bullpen login
```

This opens a browser window. Log in, authorize it. Done.

Check it worked:
```bash
bullpen status
# Should show: Status: Logged in
```

#### Step 1.5 — Approve Trading

```bash
bullpen polymarket approve --yes
```

This is a one-time permission that lets the bot sell shares. Costs nothing.

#### Step 1.6 — Verify Everything

Run these three commands. All three must return data (not errors):

```bash
# Check your balance
bullpen portfolio balances --output json

# Check the leaderboard works
bullpen polymarket data leaderboard --output json --limit 3

# Check your positions
bullpen polymarket positions --output json
```

If all three work → you're ready. If any fail → fix that first.

---

### PHASE 2: Test Locally on Your Computer (10 minutes)

#### Step 2.1 — Get the Bot Code

```bash
cd ~/Downloads/polymarket-copybot
```

(The code is already there from when we built it.)

#### Step 2.2 — Set Up Your .env File

```bash
cp .env.example .env
```

Now edit the `.env` file. Open it in any text editor and fill in:

```dotenv
TELEGRAM_BOT_TOKEN=7123456789:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TELEGRAM_CHAT_ID=123456789
TELEGRAM_COMMAND_SECRET=mybot2026

FIXED_TRADE_USD=10.00
MAX_TRADE_USD=50.00
DRY_RUN=true
POLL_INTERVAL_SECONDS=60
DRAWDOWN_PAUSE_PCT=10.0
```

**Key settings explained:**
- `FIXED_TRADE_USD=10.00` → Each copied trade risks $10
- `MAX_TRADE_USD=50.00` → No single trade can ever exceed $50 (safety cap)
- `DRY_RUN=true` → **Paper mode — NO real money used** (change to `false` when ready)
- `POLL_INTERVAL_SECONDS=60` → Check for new trades every 60 seconds
- `DRAWDOWN_PAUSE_PCT=10.0` → Auto-stop if you lose 10% of your peak balance

#### Step 2.3 — Install Python Dependencies

```bash
pip3 install -r requirements.txt
```

#### Step 2.4 — Run One Test Cycle

```bash
python3 bot.py --dry-run --once
```

**What you should see:**
- Config summary prints to screen
- "Copybot started" message
- Leaderboard loads (follows top 10 wallets)
- Checks for new trades
- Exits after one cycle

**Check your Telegram** — you should have received a startup message. If you did, it's working!

#### Step 2.5 — Test the Dashboard

```bash
python3 dashboard.py
```

Open http://localhost:3456 in your browser. You should see the dashboard with real whale names from the leaderboard.

Press `Ctrl+C` to stop.

---

### PHASE 3: Deploy on Vultr Server (30 minutes)

Why a server? Because you want the bot running 24/7 even when your laptop is closed.

#### Step 3.1 — Get an SSH Key

On your Mac, open Terminal:

```bash
# Check if you already have one
ls ~/.ssh/id_ed25519.pub
```

If it says "No such file":
```bash
ssh-keygen -t ed25519 -C "polymarket-bot"
# Just press Enter for every question (default location, no passphrase is fine)
```

Copy your public key:
```bash
cat ~/.ssh/id_ed25519.pub
```

Select ALL the text that starts with `ssh-ed25519 ...` and copy it.

#### Step 3.2 — Create a Vultr Server

1. Go to https://my.vultr.com and create an account
2. Add a payment method (credit card)
3. Click **"Deploy +"** → **"Deploy New Server"**
4. Settings:
   - Choose Type: **Cloud Compute — Shared CPU**
   - Location: **Pick the closest city to you**
   - Image: **Ubuntu 22.04 LTS x64**
   - Plan: **Regular Cloud Compute → 1 vCPU, 1 GB RAM, 25 GB SSD** (should say ~$6/mo)
5. **SSH Keys**: Click **"Add New"** → paste the key you copied in Step 3.1 → Save
6. Server Hostname: `polymarket-bot`
7. Click **"Deploy Now"**
8. Wait 1-2 minutes
9. Go to your server page and copy the **IP Address** (looks like `149.28.xx.xx`)

#### Step 3.3 — Connect to Your Server

```bash
ssh root@YOUR_IP_ADDRESS
# Type 'yes' when it asks about the fingerprint
```

You're now inside your server!

#### Step 3.4 — Set Up the Server

Run these commands one by one:

```bash
# Update the system
apt-get update && apt-get upgrade -y

# Install everything we need
apt-get install -y python3.11 python3.11-venv python3-pip git curl ufw fail2ban

# Install Node.js (needed for Bullpen)
curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
apt-get install -y nodejs

# Install Bullpen CLI
npm install -g @bullpenfi/cli

# Create a user for the bot (don't run as root!)
adduser --disabled-password --gecos "" copybot
usermod -aG sudo copybot

# Give the copybot user your SSH key
mkdir -p /home/copybot/.ssh
cp /root/.ssh/authorized_keys /home/copybot/.ssh/
chown -R copybot:copybot /home/copybot/.ssh

# Set up firewall (only allow SSH)
ufw default deny incoming
ufw default allow outgoing
ufw allow ssh
ufw --force enable

# Enable fail2ban (blocks brute-force attackers)
systemctl enable fail2ban && systemctl start fail2ban
```

Now **disconnect from root** and reconnect as the bot user:

```bash
exit
ssh copybot@YOUR_IP_ADDRESS
```

#### Step 3.5 — Log Bullpen in on the Server

```bash
bullpen login
```

It'll give you a URL and a code. Open the URL on your local computer's browser, enter the code, authorize.

Verify:
```bash
bullpen status
# Should say: Logged in
```

Approve trading:
```bash
bullpen polymarket approve --yes
```

#### Step 3.6 — Deploy the Bot

**Option A — Copy from your computer:**

On your LOCAL machine (not the server), run:
```bash
scp -r ~/Downloads/polymarket-copybot copybot@YOUR_IP_ADDRESS:~/polymarket-copybot
```

**Option B — If you pushed to GitHub:**
```bash
git clone https://github.com/YOUR_USERNAME/polymarket-copybot.git ~/polymarket-copybot
```

Then on the server:
```bash
cd ~/polymarket-copybot

# Create Python environment
python3.11 -m venv venv
./venv/bin/pip install -r requirements.txt

# Create needed folders
mkdir -p logs data

# Set up your config
cp .env.example .env
nano .env
```

Fill in the same values from Phase 2 Step 2.2. Save with `Ctrl+X`, then `Y`, then `Enter`.

#### Step 3.7 — Test on the Server

```bash
cd ~/polymarket-copybot
./venv/bin/python bot.py --dry-run --once
```

Check your Telegram — you should get a startup message. If yes, it works!

#### Step 3.8 — Install as a System Service (Runs Forever)

```bash
# Copy the service file
sudo cp copybot.service /etc/systemd/system/

# Tell the system about it
sudo systemctl daemon-reload

# Enable auto-start on boot
sudo systemctl enable copybot

# Start the bot!
sudo systemctl start copybot
```

Check it's running:
```bash
sudo systemctl status copybot
# Should say: active (running)
```

Watch the live logs:
```bash
sudo journalctl -u copybot -f
# Press Ctrl+C to stop watching
```

#### Step 3.9 — (Optional) Start the Dashboard on the Server

```bash
# Allow dashboard port through firewall
sudo ufw allow 3456/tcp

# Start dashboard in background
cd ~/polymarket-copybot
nohup ./venv/bin/python dashboard.py > /dev/null 2>&1 &
```

Now open `http://YOUR_IP_ADDRESS:3456` in your browser.

**Security warning**: This dashboard has no password. Anyone with your IP can see it. For safety, access it through an SSH tunnel instead:

```bash
# On your LOCAL machine:
ssh -L 3456:localhost:3456 copybot@YOUR_IP_ADDRESS
# Then open http://localhost:3456 in your browser
```

---

### PHASE 4: Monitor and Control (Ongoing)

#### Telegram Commands

Send these messages to your bot in Telegram:

| You type | What happens |
|---|---|
| `/status_mybot2026` | Shows: running/paused, balance, positions, win rate, P&L |
| `/pnl_mybot2026` | Shows: full daily + all-time P&L with won/lost breakdown |
| `/pause_mybot2026` | Pauses the bot (no new trades) |
| `/resume_mybot2026` | Unpauses the bot |
| `/dryrun_on_mybot2026` | Switch to paper mode (no real money) |
| `/dryrun_off_mybot2026` | Switch to live mode (real money!) |

(Replace `mybot2026` with whatever you set as `TELEGRAM_COMMAND_SECRET`)

#### What the Color Codes Mean

In Telegram messages and the dashboard:

| Color | Meaning |
|---|---|
| 🟢 Green | **WON** — this trade made money |
| 🔴 Red | **LOST** — this trade lost money |
| 🔵 Blue | **OPEN** — still waiting for the market to resolve |
| 🟡 Yellow | **PARTIAL** — closed at break-even |

#### Reading the Dashboard

The dashboard at http://localhost:3456 shows:

- **Top row cards**: Balance, exposure, per-trade size, open positions, win/loss record, win rate, total P&L
- **P&L breakdown**: Today's P&L, total profit (green), total loss (red)
- **Tracked Whales tab**: The top 10 traders being copied, with per-whale win rate and P&L
- **Live Whale Feed tab**: Every trade the whales make, whether it was copied or skipped
- **My Trades tab**: Every trade YOUR bot made, with green/red/blue border showing win/loss/open, and exact P&L for each

---

### PHASE 5: Going Live (When You're Ready)

After 1-2 weeks of successful paper trading:

1. Check your stats: `/pnl_mybot2026` in Telegram
2. If win rate > 55% and total P&L is positive:

**Via Telegram** (easiest):
```
/dryrun_off_mybot2026
```

**Or via SSH**:
```bash
ssh copybot@YOUR_IP_ADDRESS
nano ~/polymarket-copybot/.env
# Change DRY_RUN=false
sudo systemctl restart copybot
```

**Start small!** Keep `FIXED_TRADE_USD=10.00` until you're confident. You can increase it later.

---

## Quick Reference Card

| Task | Command |
|---|---|
| Check if bot is running | `sudo systemctl status copybot` |
| Watch live logs | `sudo journalctl -u copybot -f` |
| Restart the bot | `sudo systemctl restart copybot` |
| Stop the bot | `sudo systemctl stop copybot` |
| Start the bot | `sudo systemctl start copybot` |
| Edit config | `nano ~/polymarket-copybot/.env` |
| Update bot code | `cd ~/polymarket-copybot && git pull && sudo systemctl restart copybot` |
| Re-login to Bullpen | `bullpen login` |
| Check Bullpen status | `bullpen status` |
| Check balance | `bullpen portfolio balances --output json` |
| Emergency stop | Send `/pause_mybot2026` in Telegram |

---

## Troubleshooting

**"Not logged in" errors**
→ Run `bullpen login` on the server, then `sudo systemctl restart copybot`

**"Rate limited" errors**
→ Increase `POLL_INTERVAL_SECONDS` in .env to 120 or 300, restart bot

**No Telegram messages**
→ Make sure you sent `/start` to your bot in Telegram first
→ Double-check `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in .env
→ Test: `curl "https://api.telegram.org/botYOUR_TOKEN/sendMessage?chat_id=YOUR_CHAT_ID&text=test"`

**Bot keeps restarting**
→ Check logs: `sudo journalctl -u copybot -n 50`

**Dashboard shows all zeros**
→ The bot needs to run at least one cycle to populate the database

---

## What Does This Cost?

| Item | Cost |
|---|---|
| Vultr server | ~$6/month |
| Bullpen CLI | Free |
| Telegram bot | Free |
| Trading fees | Built into Polymarket spreads |
| Your trading capital | Whatever you deposit (start with $50-100) |

**Total: $6/month + your trading capital.**
