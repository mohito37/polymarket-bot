#!/usr/bin/env python3
"""
dashboard.py — Web dashboard for Polymarket Copybot.

Standalone HTTP server (port 3456) that reads from the SQLite state DB
and provides a real-time dashboard with:
  - Portfolio overview with sim balance, exposure, drawdown
  - Open positions with live P&L
  - Full trade history with per-trade detail
  - Whale leaderboard with per-whale performance
  - Live whale activity feed
  - Bot controls (pause/resume/dry-run toggle)
  - Auto-refresh every 5s with visual freshness indicator
"""

import json
import os
import sys
import time
import sqlite3
import threading
import subprocess
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse
from pathlib import Path
from datetime import datetime, timezone

# Ensure working directory is the project root (where .env lives)
_project_dir = Path(__file__).resolve().parent
os.chdir(_project_dir)
sys.path.insert(0, str(_project_dir))

from config import cfg

DB_PATH = Path(cfg.STATE_DB)
PORT = 3456


def _db():
    conn = sqlite3.connect(
        str(DB_PATH),
        check_same_thread=False,
        timeout=10.0,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _get_bot_state(conn, key):
    row = conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def _get_stats(conn, since_ts=0, dry_run=None):
    where = "copied_at >= ?"
    params = [since_ts]
    if dry_run is not None:
        where += " AND dry_run = ?"
        params.append(dry_run)

    rows = conn.execute(
        f"""SELECT result, COUNT(*) as cnt, SUM(pnl_usd) as total_pnl
           FROM copied_positions WHERE {where} GROUP BY result""",
        params,
    ).fetchall()
    stats = {"won": 0, "lost": 0, "open": 0, "partial": 0,
             "won_pnl": 0.0, "lost_pnl": 0.0, "total_pnl": 0.0, "total_trades": 0}
    for r in rows:
        result = r["result"]
        cnt = r["cnt"]
        pnl = r["total_pnl"] or 0.0
        stats[result] = cnt
        stats["total_trades"] += cnt
        stats["total_pnl"] += pnl
        if result == "won":
            stats["won_pnl"] = pnl
        elif result == "lost":
            stats["lost_pnl"] = pnl
    total_decided = stats["won"] + stats["lost"]
    stats["win_rate"] = (stats["won"] / total_decided * 100) if total_decided > 0 else 0
    return stats


# ── API Endpoints ──────────────────────────────────────────

def api_status():
    conn = _db()
    # LIVE-ONLY view: every aggregate filters dry_run=0 so paper trades from the
    # earlier DRY_RUN phase don't pollute real-money P&L.
    stats = _get_stats(conn, dry_run=0)
    now_utc = datetime.now(timezone.utc)
    midnight = now_utc.replace(hour=0, minute=0, second=0, microsecond=0)
    today_stats = _get_stats(conn, int(midnight.timestamp()), dry_run=0)
    live_stats = _get_stats(conn, dry_run=0)
    paper_stats = _get_stats(conn, dry_run=1)  # retained for API back-compat
    live_today = _get_stats(conn, int(midnight.timestamp()), dry_run=0)
    paper_today = _get_stats(conn, int(midnight.timestamp()), dry_run=1)  # retained

    paused = _get_bot_state(conn, "paused") == "true"
    peak = float(_get_bot_state(conn, "peak_portfolio_usd") or "0")
    sim_balance_raw = _get_bot_state(conn, "simulated_usdc_balance")
    try:
        sim_balance = float(sim_balance_raw) if sim_balance_raw is not None else None
    except (TypeError, ValueError):
        sim_balance = None

    open_positions = conn.execute(
        "SELECT * FROM copied_positions WHERE dry_run = 0 AND closed_at IS NULL AND resolved_at IS NULL ORDER BY copied_at DESC"
    ).fetchall()
    total_exposure = sum(r["entry_usd"] for r in open_positions)

    # In live mode, read real on-chain USDC balance.
    # In dry-run mode, use sim balance from bot_state.
    if cfg.DRY_RUN:
        effective_cash = sim_balance if sim_balance is not None else 0.0
    else:
        try:
            from portfolio import get_usdc_balance
            effective_cash = get_usdc_balance()
        except Exception:
            effective_cash = 0.0
    total_portfolio_value = effective_cash + total_exposure

    # Starting capital for ROI calc
    starting = getattr(cfg, "SIMULATED_STARTING_USD", 50.0) if cfg.DRY_RUN else 0.0

    conn.close()
    max_open_exposure = getattr(cfg, "MAX_OPEN_EXPOSURE_USD", 0.0) or 0.0
    return {
        "tracking": not paused,
        "paused": paused,
        "paperMode": cfg.DRY_RUN,
        "totalExposure": total_exposure,
        "maxExposure": cfg.MAX_TRADE_USD,
        "maxOpenExposure": max_open_exposure,
        "copyTradeSize": cfg.FIXED_TRADE_USD,
        "balance": effective_cash,
        "simBalance": sim_balance,
        "effectiveBalance": effective_cash,
        "totalPortfolioValue": total_portfolio_value,
        "startingCapital": starting,
        "peak": peak,
        "drawdownPct": ((peak - total_portfolio_value) / peak * 100) if peak > 0 else 0,
        "pollInterval": cfg.POLL_INTERVAL_SECONDS,
        "openPositions": len(open_positions),
        "stats": stats,
        "todayStats": today_stats,
        "liveStats": live_stats,
        "paperStats": paper_stats,
        "liveTodayStats": live_today,
        "paperTodayStats": paper_today,
        "serverTime": int(time.time()),
    }


def api_positions():
    """Return all open positions with detailed info."""
    conn = _db()
    rows = conn.execute(
        """SELECT cp.*, fw.username, fw.rank as leader_rank
           FROM copied_positions cp
           LEFT JOIN followed_wallets fw ON cp.leader_addr = fw.address
           WHERE cp.dry_run = 0 AND cp.closed_at IS NULL AND cp.resolved_at IS NULL
           ORDER BY cp.copied_at DESC"""
    ).fetchall()
    now = int(time.time())
    result = []
    for r in rows:
        d = dict(r)
        d["duration_seconds"] = now - d["copied_at"]
        d["leader_name"] = d.get("username") or ""
        result.append(d)
    conn.close()
    return result


def api_whales():
    conn = _db()
    whales = [dict(r) for r in conn.execute("SELECT * FROM followed_wallets ORDER BY rank ASC").fetchall()]
    result = []
    for w in whales:
        addr = w["address"]
        copied = conn.execute(
            "SELECT COUNT(*) as cnt FROM copied_positions WHERE leader_addr = ? AND dry_run = 0", (addr,)
        ).fetchone()["cnt"]
        wstats = conn.execute(
            """SELECT result, COUNT(*) as cnt, SUM(pnl_usd) as pnl
               FROM copied_positions WHERE leader_addr = ? AND dry_run = 0 GROUP BY result""",
            (addr,)
        ).fetchall()
        won = lost = open_count = 0
        pnl = 0.0
        for s in wstats:
            if s["result"] == "won":
                won = s["cnt"]
            elif s["result"] == "lost":
                lost = s["cnt"]
            elif s["result"] == "open":
                open_count = s["cnt"]
            pnl += s["pnl"] or 0
        wr = (won / (won + lost) * 100) if (won + lost) > 0 else 0
        result.append({
            "address": addr,
            "rank": w["rank"],
            "name": w.get("username") or f"Whale #{w['rank']}",
            "tradesCopied": copied,
            "won": won,
            "lost": lost,
            "open": open_count,
            "winRate": wr,
            "pnl": pnl,
        })
    conn.close()
    return result


def api_feed():
    conn = _db()
    trades = conn.execute(
        "SELECT * FROM seen_trades ORDER BY seen_at DESC LIMIT 100"
    ).fetchall()
    result = []
    for t in trades:
        copied = conn.execute(
            "SELECT id, result, pnl_usd FROM copied_positions WHERE market_slug = ? AND leader_addr = ? AND dry_run = 0 LIMIT 1",
            (t["market_slug"], t["leader_addr"])
        ).fetchone()
        copy_status = "skipped"
        trade_result = None
        trade_pnl = None
        if copied:
            copy_status = "copied"
            trade_result = copied["result"]
            trade_pnl = copied["pnl_usd"]
        result.append({
            "tradeId": t["trade_id"],
            "leaderAddr": t["leader_addr"],
            "marketSlug": t["market_slug"],
            "outcome": t["outcome"],
            "side": t["side"],
            "price": t["price"],
            "amountUsd": t["amount_usd"],
            "seenAt": t["seen_at"],
            "copyStatus": copy_status,
            "result": trade_result,
            "pnl": trade_pnl,
        })
    conn.close()
    return result


def api_trades():
    """Return ALL copied positions (open + closed), newest first."""
    conn = _db()
    trades = conn.execute(
        """SELECT cp.*, fw.username as leader_name, fw.rank as leader_rank
           FROM copied_positions cp
           LEFT JOIN followed_wallets fw ON cp.leader_addr = fw.address
           WHERE cp.dry_run = 0
           ORDER BY cp.copied_at DESC
           LIMIT 200"""
    ).fetchall()
    now = int(time.time())
    result = []
    for t in trades:
        d = dict(t)
        d["leader_name"] = d.get("leader_name") or ""
        if d["closed_at"]:
            d["duration_seconds"] = d["closed_at"] - d["copied_at"]
        elif d["resolved_at"]:
            d["duration_seconds"] = d["resolved_at"] - d["copied_at"]
        else:
            d["duration_seconds"] = now - d["copied_at"]
        result.append(d)
    conn.close()
    return result


def api_toggle_pause():
    conn = _db()
    current = _get_bot_state(conn, "paused")
    new_val = "false" if current == "true" else "true"
    conn.execute("INSERT OR REPLACE INTO bot_state (key, value) VALUES ('paused', ?)", (new_val,))
    conn.commit()
    conn.close()
    return {"paused": new_val == "true"}


def api_toggle_dryrun():
    cfg.DRY_RUN = not cfg.DRY_RUN
    return {"dryRun": cfg.DRY_RUN}


def api_refresh_leaderboard():
    try:
        result = subprocess.run(
            ["bullpen", "polymarket", "data", "leaderboard",
             "--period", cfg.LEADERBOARD_PERIOD,
             "--limit", str(cfg.TOP_N_TRADERS),
             "--output", "json"],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode != 0:
            return {"ok": False, "error": result.stderr.strip()[:200]}
        data = json.loads(result.stdout)
        conn = _db()
        conn.execute("DELETE FROM followed_wallets")
        for i, entry in enumerate(data):
            addr = entry.get("address", "")
            rank = entry.get("rank", i + 1)
            username = entry.get("username", "")
            if addr:
                conn.execute(
                    "INSERT OR REPLACE INTO followed_wallets (address, rank, username, followed_at) VALUES (?, ?, ?, ?)",
                    (addr, rank, username, int(time.time()))
                )
                try:
                    subprocess.run(
                        ["bullpen", "tracker", "follow", addr],
                        capture_output=True, timeout=15
                    )
                except Exception:
                    pass
        conn.commit()
        count = conn.execute("SELECT COUNT(*) as c FROM followed_wallets").fetchone()["c"]
        conn.close()
        return {"ok": True, "count": count}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def api_remove_whale(address):
    conn = _db()
    conn.execute("DELETE FROM followed_wallets WHERE address = ?", (address,))
    conn.commit()
    conn.close()
    try:
        subprocess.run(["bullpen", "tracker", "unfollow", address],
                        capture_output=True, timeout=15)
    except Exception:
        pass
    return {"ok": True}


# ── HTML Dashboard ───────────────────────────────────────────

HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Polymarket Copybot</title>
<style>
:root {
  --bg: #0a0e14; --bg2: #12161e; --bg3: #1a1f2b; --border: #262d3a;
  --text: #e1e4ea; --text2: #8b94a6; --text3: #555e70;
  --green: #00d26a; --green-bg: #0a2e1a; --red: #ff4757; --red-bg: #2e0a14;
  --blue: #3b82f6; --blue-bg: #0a1a2e; --yellow: #f0b429; --yellow-bg: #2e2a0a;
  --purple: #a78bfa; --cyan: #22d3ee;
  --radius: 10px; --radius-sm: 6px;
}
* { box-sizing: border-box; margin: 0; padding: 0 }
body { font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
  background: var(--bg); color: var(--text); min-height: 100vh }
.container { max-width: 1440px; margin: 0 auto; padding: 16px 20px }

/* ── Paper banner ── */
.paper-banner { background: linear-gradient(135deg, #f0b429 0%, #e09100 100%); color: #000;
  text-align: center; padding: 8px; font-weight: 700; font-size: 12px; letter-spacing: 1px }

/* ── Header ── */
.header { display: flex; justify-content: space-between; align-items: center; padding: 16px 0 12px;
  border-bottom: 1px solid var(--border); margin-bottom: 16px }
.header-left h1 { font-size: 20px; font-weight: 700; letter-spacing: -0.3px }
.header-left h1 span { color: var(--blue) }
.status-row { display: flex; align-items: center; gap: 12px; margin-top: 4px }
.status-dot { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0 }
.status-dot.on { background: var(--green); box-shadow: 0 0 8px var(--green) }
.status-dot.off { background: var(--red); box-shadow: 0 0 8px var(--red) }
.status-dot.on { animation: pulse 2s infinite }
@keyframes pulse { 0%,100%{opacity:1} 50%{opacity:.4} }
.status-text { font-size: 12px; color: var(--text2) }
.updated-text { font-size: 11px; color: var(--text3) }
.controls { display: flex; gap: 8px; align-items: center }
.btn { padding: 8px 16px; border-radius: var(--radius-sm); border: 1px solid var(--border);
  background: var(--bg3); color: var(--text); font-size: 12px; font-weight: 600;
  cursor: pointer; transition: all .15s; white-space: nowrap }
.btn:hover { background: var(--border); transform: translateY(-1px) }
.btn.green { background: #0d6e3a; border-color: #15803d; color: #fff }
.btn.green:hover { background: #15803d }
.btn.red { background: #991b1b; border-color: #dc2626; color: #fff }
.btn.red:hover { background: #dc2626 }
.btn.blue { background: #1d4ed8; border-color: #2563eb; color: #fff }
.btn.sm { padding: 4px 10px; font-size: 10px }

/* ── Metric Cards ── */
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 10px; margin-bottom: 16px }
.metric { background: var(--bg2); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 14px 16px; position: relative; overflow: hidden }
.metric::before { content: ''; position: absolute; top: 0; left: 0; right: 0; height: 2px }
.metric.g::before { background: var(--green) } .metric.r::before { background: var(--red) }
.metric.b::before { background: var(--blue) } .metric.y::before { background: var(--yellow) }
.metric.p::before { background: var(--purple) }
.metric-label { font-size: 10px; color: var(--text2); text-transform: uppercase;
  letter-spacing: .8px; margin-bottom: 4px; font-weight: 600 }
.metric-value { font-size: 22px; font-weight: 800; letter-spacing: -0.5px }
.metric-sub { font-size: 10px; color: var(--text3); margin-top: 2px }
.green { color: var(--green) } .red { color: var(--red) } .blue { color: var(--blue) }
.yellow { color: var(--yellow) } .purple { color: var(--purple) } .cyan { color: var(--cyan) }
.white { color: var(--text) } .dim { color: var(--text2) }

/* ── Progress bar ── */
.progress { height: 4px; background: var(--border); border-radius: 2px; margin-top: 8px; overflow: hidden }
.progress-fill { height: 100%; border-radius: 2px; transition: width .6s ease }
.progress-fill.g { background: var(--green) } .progress-fill.r { background: var(--red) }
.progress-fill.y { background: var(--yellow) } .progress-fill.b { background: var(--blue) }

/* ── P&L Row ── */
.pnl-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 16px }
.pnl-card { background: var(--bg2); border: 1px solid var(--border); border-radius: var(--radius);
  padding: 14px; text-align: center }
.pnl-label { font-size: 10px; color: var(--text2); text-transform: uppercase; letter-spacing: .6px;
  font-weight: 600 }
.pnl-value { font-size: 20px; font-weight: 800; margin-top: 4px; letter-spacing: -0.3px }
.pnl-detail { font-size: 10px; color: var(--text3); margin-top: 4px }

/* ── Tabs ── */
.tabs { display: flex; gap: 0; border-bottom: 2px solid var(--border); margin-bottom: 0 }
.tab { padding: 10px 20px; font-size: 13px; font-weight: 600; color: var(--text3);
  cursor: pointer; border-bottom: 2px solid transparent; margin-bottom: -2px; transition: all .15s;
  user-select: none }
.tab:hover { color: var(--text2) }
.tab.active { color: var(--blue); border-bottom-color: var(--blue) }
.tab .count { font-size: 10px; background: var(--bg3); padding: 1px 6px; border-radius: 8px;
  margin-left: 6px; color: var(--text2); font-weight: 700 }
.tab.active .count { background: var(--blue-bg); color: var(--blue) }
.tab-panel { display: none; padding-top: 12px }
.tab-panel.active { display: block }

/* ── Tables ── */
.tbl { width: 100%; border-collapse: collapse; font-size: 12px }
.tbl th { text-align: left; color: var(--text3); font-weight: 700; padding: 8px 10px;
  border-bottom: 1px solid var(--border); font-size: 10px; text-transform: uppercase;
  letter-spacing: .6px; white-space: nowrap; position: sticky; top: 0; background: var(--bg) }
.tbl td { padding: 10px; border-bottom: 1px solid rgba(38,45,58,.5); vertical-align: middle }
.tbl tr { transition: background .1s }
.tbl tr:hover td { background: var(--bg2) }
.tbl tr.new-flash td { animation: flash 1.5s ease }
@keyframes flash { 0%{background:#1a2e1a} 100%{background:transparent} }

/* Row result borders */
.tbl tr.row-won { border-left: 3px solid var(--green) }
.tbl tr.row-lost { border-left: 3px solid var(--red) }
.tbl tr.row-open { border-left: 3px solid var(--blue) }

/* ── Badges ── */
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 10px;
  font-weight: 700; letter-spacing: .3px }
.badge.won { background: var(--green-bg); color: var(--green) }
.badge.lost { background: var(--red-bg); color: var(--red) }
.badge.open { background: var(--blue-bg); color: var(--blue) }
.badge.partial { background: var(--yellow-bg); color: var(--yellow) }
.badge.buy { background: var(--green-bg); color: var(--green) }
.badge.sell { background: var(--red-bg); color: var(--red) }
.badge.copied { background: var(--blue-bg); color: var(--blue) }
.badge.skipped { background: var(--bg3); color: var(--text3) }
.badge.paper { background: var(--yellow-bg); color: var(--yellow) }

/* ── Misc ── */
.mono { font-family: 'JetBrains Mono', 'Fira Code', monospace; font-size: 11px; color: var(--text2) }
.whale-link { color: var(--blue); font-weight: 600; text-decoration: none }
.whale-link:hover { text-decoration: underline }
.market-name { max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  font-weight: 500 }
.empty { color: var(--text3); text-align: center; padding: 40px; font-size: 13px }
.pnl-pos { color: var(--green); font-weight: 700 }
.pnl-neg { color: var(--red); font-weight: 700 }
.pnl-zero { color: var(--text3); font-weight: 700 }
.toast { position: fixed; bottom: 20px; right: 20px; padding: 12px 20px; border-radius: var(--radius);
  font-size: 12px; font-weight: 600; z-index: 200; transform: translateY(80px); opacity: 0;
  transition: all .3s; backdrop-filter: blur(8px) }
.toast.show { transform: translateY(0); opacity: 1 }
.toast.success { background: rgba(0,210,106,.15); border: 1px solid var(--green); color: var(--green) }
.toast.error { background: rgba(255,71,87,.15); border: 1px solid var(--red); color: var(--red) }
.spinner { display: inline-block; width: 14px; height: 14px; border: 2px solid var(--border);
  border-top-color: var(--blue); border-radius: 50%; animation: spin .6s linear infinite;
  vertical-align: middle; margin-left: 6px }
@keyframes spin { to{transform:rotate(360deg)} }

/* Win rate bar */
.wr-bar { display: flex; height: 6px; border-radius: 3px; overflow: hidden; background: var(--border);
  width: 100%; margin-top: 6px }
.wr-w { background: var(--green); height: 100%; transition: width .5s }
.wr-l { background: var(--red); height: 100%; transition: width .5s }

/* Duration pill */
.dur { color: var(--text3); font-size: 10px }

/* Responsive */
@media (max-width: 768px) {
  .header { flex-direction: column; align-items: flex-start; gap: 10px }
  .metrics { grid-template-columns: repeat(2, 1fr) }
  .pnl-grid { grid-template-columns: repeat(2, 1fr) }
  .market-name { max-width: 120px }
  .tab { padding: 8px 12px; font-size: 11px }
}
@media (max-width: 480px) {
  .metrics { grid-template-columns: 1fr 1fr }
  .pnl-grid { grid-template-columns: 1fr 1fr }
}

/* Scrollable table wrapper */
.table-wrap { overflow-x: auto; max-height: 600px; overflow-y: auto }
</style>
</head>
<body>

<div class="paper-banner" id="paper-banner" style="display:none">
  PAPER TRADING MODE &mdash; Simulated trades, no real money at risk
</div>

<div class="container">

<!-- Header -->
<div class="header">
  <div class="header-left">
    <h1>Polymarket <span>Copybot</span></h1>
    <div class="status-row">
      <div class="status-dot" id="status-dot"></div>
      <span class="status-text" id="status-text">Connecting...</span>
      <span class="updated-text" id="updated-text"></span>
    </div>
  </div>
  <div class="controls">
    <button class="btn" onclick="refreshLeaderboard()" id="refresh-btn">Refresh Whales</button>
    <button class="btn" id="dryrun-btn" onclick="toggleDryRun()">Paper</button>
    <button class="btn green" id="toggle-btn" onclick="togglePause()">Pause</button>
  </div>
</div>

<!-- Metric Cards -->
<div class="metrics">
  <div class="metric g">
    <div class="metric-label">Available Cash</div>
    <div class="metric-value green" id="m-cash">$0.00</div>
    <div class="metric-sub" id="m-cash-sub">sim balance</div>
  </div>
  <div class="metric b">
    <div class="metric-label">Portfolio Value</div>
    <div class="metric-value blue" id="m-portfolio">$0.00</div>
    <div class="metric-sub" id="m-portfolio-sub">cash + positions</div>
  </div>
  <div class="metric y">
    <div class="metric-label">Open Exposure</div>
    <div class="metric-value yellow" id="m-exposure">$0.00</div>
    <div class="metric-sub" id="m-exp-sub">0 positions</div>
    <div class="progress"><div class="progress-fill y" id="exp-bar" style="width:0%"></div></div>
  </div>
  <div class="metric p">
    <div class="metric-label">Drawdown</div>
    <div class="metric-value" id="m-drawdown">0.0%</div>
    <div class="metric-sub" id="m-dd-sub">peak: $0</div>
    <div class="progress"><div class="progress-fill r" id="dd-bar" style="width:0%"></div></div>
  </div>
  <div class="metric g">
    <div class="metric-label">Win Rate</div>
    <div class="metric-value" id="m-winrate">&mdash;</div>
    <div class="wr-bar"><div class="wr-w" id="wr-w"></div><div class="wr-l" id="wr-l"></div></div>
    <div class="metric-sub" id="m-wr-sub">0W / 0L</div>
  </div>
  <div class="metric b">
    <div class="metric-label">Trade Size</div>
    <div class="metric-value blue" id="m-tradesize">$5</div>
    <div class="metric-sub" id="m-ts-sub">per copy</div>
  </div>
</div>

<!-- P&L Summary (live trades only — paper/dry-run history is hidden) -->
<div class="pnl-grid">
  <div class="pnl-card" style="border-left:3px solid var(--green)">
    <div class="pnl-label">Total P&L (Real Money)</div>
    <div class="pnl-value" id="pnl-live">$0.00</div>
    <div class="pnl-detail" id="pnl-live-detail">0 trades</div>
  </div>
  <div class="pnl-card" style="border-left:3px solid var(--blue)">
    <div class="pnl-label">Today</div>
    <div class="pnl-value" id="pnl-live-today">$0.00</div>
    <div class="pnl-detail" id="pnl-live-today-detail">0W / 0L</div>
  </div>
  <div class="pnl-card">
    <div class="pnl-label">All-time Net</div>
    <div class="pnl-value" id="pnl-net">$0.00</div>
    <div class="pnl-detail" id="pnl-net-detail">live trades</div>
  </div>
  <div class="pnl-card">
    <div class="pnl-label">Today (Net)</div>
    <div class="pnl-value" id="pnl-today">$0.00</div>
    <div class="pnl-detail" id="pnl-today-detail">0W / 0L today</div>
  </div>
  <!-- Paper cards intentionally hidden — set pnl-paper / pnl-paper-today /
       pnl-paper-detail / pnl-paper-today-detail with display:none stubs so
       any JS lookup by id is still safe -->
  <span id="pnl-paper" style="display:none">$0.00</span>
  <span id="pnl-paper-detail" style="display:none"></span>
  <span id="pnl-paper-today" style="display:none">$0.00</span>
  <span id="pnl-paper-today-detail" style="display:none"></span>
</div>

<!-- Tabs -->
<div class="tabs">
  <div class="tab active" data-tab="positions">Open Positions <span class="count" id="tab-pos-count">0</span></div>
  <div class="tab" data-tab="history">Trade History <span class="count" id="tab-hist-count">0</span></div>
  <div class="tab" data-tab="whales">Whales <span class="count" id="tab-whale-count">0</span></div>
  <div class="tab" data-tab="feed">Activity Feed</div>
</div>

<!-- Positions Tab -->
<div class="tab-panel active" id="panel-positions">
  <div class="table-wrap">
    <table class="tbl">
      <thead><tr>
        <th>Market</th><th>Outcome</th><th>Side</th><th>Entry $</th><th>Entry Price</th>
        <th>Shares</th><th>Leader</th><th>Opened</th><th>Duration</th>
      </tr></thead>
      <tbody id="positions-body"><tr><td colspan="9" class="empty">No open positions</td></tr></tbody>
    </table>
  </div>
</div>

<!-- History Tab -->
<div class="tab-panel" id="panel-history">
  <div class="table-wrap">
    <table class="tbl">
      <thead><tr>
        <th>Time</th><th>Market</th><th>Outcome</th><th>Entry $</th><th>Entry Price</th>
        <th>Shares</th><th>Close $</th><th>P&L</th><th>Result</th><th>Leader</th><th>Duration</th>
      </tr></thead>
      <tbody id="history-body"><tr><td colspan="11" class="empty">No trades yet</td></tr></tbody>
    </table>
  </div>
</div>

<!-- Whales Tab -->
<div class="tab-panel" id="panel-whales">
  <div class="table-wrap">
    <table class="tbl">
      <thead><tr>
        <th>Rank</th><th>Name</th><th>Address</th><th>Copied</th><th>Open</th>
        <th>Won</th><th>Lost</th><th>Win Rate</th><th>P&L</th><th></th>
      </tr></thead>
      <tbody id="whales-body"><tr><td colspan="10" class="empty">Loading whales...</td></tr></tbody>
    </table>
  </div>
</div>

<!-- Feed Tab -->
<div class="tab-panel" id="panel-feed">
  <div class="table-wrap">
    <table class="tbl">
      <thead><tr>
        <th>Time</th><th>Leader</th><th>Market</th><th>Side</th><th>Outcome</th>
        <th>Price</th><th>Amount</th><th>Copied?</th><th>Result</th><th>P&L</th>
      </tr></thead>
      <tbody id="feed-body"><tr><td colspan="10" class="empty">Waiting for activity...</td></tr></tbody>
    </table>
  </div>
</div>

</div><!-- /container -->
<div class="toast" id="toast"></div>

<script>
/* ── Helpers ── */
const $ = id => document.getElementById(id);
const esc = s => { const d=document.createElement('div'); d.textContent=s||''; return d.innerHTML };
const short = a => a&&a.length>12 ? a.slice(0,6)+'\u2026'+a.slice(-4) : (a||'');
const fmtUsd = v => '$'+Math.abs(v||0).toFixed(2);
const fmtPnl = v => {
  if(v==null||v===undefined) return '<span class="dim">\u2014</span>';
  const c = v>0?'pnl-pos':v<0?'pnl-neg':'pnl-zero';
  return `<span class="${c}">${v>=0?'+':''}\$${Math.abs(v).toFixed(2)}</span>`;
};
const badge = (text, cls) => text ? `<span class="badge ${cls||text}">${text.toUpperCase()}</span>` : '';

function fmtTime(ts) {
  if(!ts) return '';
  const d = new Date(ts*1000);
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  if(sameDay) return d.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'});
  return d.toLocaleDateString([], {month:'short',day:'numeric'}) + ' ' +
         d.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
}

function fmtDuration(sec) {
  if(!sec || sec < 0) return '';
  if(sec < 60) return sec+'s';
  if(sec < 3600) return Math.floor(sec/60)+'m';
  if(sec < 86400) return Math.floor(sec/3600)+'h '+Math.floor((sec%3600)/60)+'m';
  return Math.floor(sec/86400)+'d '+Math.floor((sec%86400)/3600)+'h';
}

function fmtSlug(slug) {
  // Convert slug to readable name
  return (slug||'').replace(/-/g, ' ').replace(/\b\w/g, c => c.toUpperCase()).slice(0, 40);
}

function pnlColor(v) { return v > 0 ? 'var(--green)' : v < 0 ? 'var(--red)' : 'var(--text3)' }

/* ── Tab switching ── */
document.querySelectorAll('.tab').forEach(tab => {
  tab.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.tab-panel').forEach(c => c.classList.remove('active'));
    tab.classList.add('active');
    $('panel-' + tab.dataset.tab).classList.add('active');
  });
});

/* ── State tracking for flash ── */
let prevTradeIds = new Set();
let prevPosIds = new Set();
let lastRefresh = 0;

/* ── Main refresh ── */
async function refresh() {
  try {
    const [sR, pR, tR, wR, fR] = await Promise.all([
      fetch('/api/status'), fetch('/api/positions'), fetch('/api/trades'),
      fetch('/api/whales'), fetch('/api/feed')
    ]);
    const status = await sR.json();
    const positions = await pR.json();
    const trades = await tR.json();
    const whales = await wR.json();
    const feed = await fR.json();

    lastRefresh = Date.now();

    // ── Paper banner ──
    $('paper-banner').style.display = status.paperMode ? 'block' : 'none';

    // ── Status ──
    const dot = $('status-dot');
    const stxt = $('status-text');
    const btn = $('toggle-btn');
    if (status.paused) {
      dot.className = 'status-dot off';
      stxt.textContent = 'Bot paused';
      btn.textContent = 'Resume'; btn.className = 'btn green';
    } else {
      dot.className = 'status-dot on';
      stxt.textContent = `Tracking ${whales.length} whales \u00b7 polling every ${status.pollInterval}s`;
      btn.textContent = 'Pause'; btn.className = 'btn red';
    }
    const drBtn = $('dryrun-btn');
    drBtn.textContent = status.paperMode ? 'Go Live' : 'Go Paper';
    drBtn.className = status.paperMode ? 'btn blue' : 'btn red';

    // ── Metric cards ──
    const cash = status.effectiveBalance || 0;
    const portfolio = status.totalPortfolioValue || 0;
    const exposure = status.totalExposure || 0;
    const dd = status.drawdownPct || 0;
    const peak = status.peak || 0;
    const st = status.stats;

    $('m-cash').textContent = '$' + cash.toFixed(2);
    $('m-cash-sub').textContent = status.paperMode ? 'simulated' : 'on-chain USDC';
    $('m-portfolio').textContent = '$' + portfolio.toFixed(2);
    const starting = status.startingCapital || 0;
    const roi = starting > 0 ? ((portfolio - starting) / starting * 100) : 0;
    $('m-portfolio-sub').textContent = starting > 0
      ? `${roi >= 0 ? '+' : ''}${roi.toFixed(1)}% ROI from $${starting.toFixed(0)}`
      : 'cash + positions';
    $('m-exposure').textContent = '$' + exposure.toFixed(2);
    $('m-exp-sub').textContent = `${status.openPositions} position${status.openPositions!==1?'s':''}`;

    // Exposure bar (relative to portfolio)
    const expPct = portfolio > 0 ? Math.min(100, exposure / portfolio * 100) : 0;
    $('exp-bar').style.width = expPct + '%';

    // Drawdown
    $('m-drawdown').textContent = dd.toFixed(1) + '%';
    $('m-drawdown').style.color = dd > 10 ? 'var(--red)' : dd > 5 ? 'var(--yellow)' : 'var(--green)';
    $('m-dd-sub').textContent = `peak: $${peak.toFixed(2)}`;
    $('dd-bar').style.width = Math.min(100, dd / 15 * 100) + '%';

    // Win rate
    const decided = st.won + st.lost;
    const wr = decided > 0 ? st.win_rate : 0;
    $('m-winrate').textContent = decided > 0 ? wr.toFixed(0) + '%' : '\u2014';
    $('m-winrate').style.color = wr >= 55 ? 'var(--green)' : wr >= 45 ? 'var(--yellow)' : wr > 0 ? 'var(--red)' : 'var(--text3)';
    $('wr-w').style.width = (decided > 0 ? st.won/decided*100 : 0) + '%';
    $('wr-l').style.width = (decided > 0 ? st.lost/decided*100 : 0) + '%';
    $('m-wr-sub').textContent = `${st.won}W / ${st.lost}L`;

    $('m-tradesize').textContent = '$' + status.copyTradeSize.toFixed(0);

    // ── P&L cards ──
    const ls = status.liveStats || {total_pnl:0,total_trades:0,won:0,lost:0,win_rate:0};
    const ps = status.paperStats || {total_pnl:0,total_trades:0,won:0,lost:0,win_rate:0};
    const lt = status.liveTodayStats || {total_pnl:0,total_trades:0,won:0,lost:0};
    const pt = status.paperTodayStats || {total_pnl:0,total_trades:0,won:0,lost:0};
    const ts = status.todayStats;

    // Live P&L
    $('pnl-live').textContent = `${ls.total_pnl>=0?'+':''}\$${Math.abs(ls.total_pnl).toFixed(2)}`;
    $('pnl-live').style.color = pnlColor(ls.total_pnl);
    $('pnl-live-detail').textContent = `${ls.total_trades} trades | ${ls.won}W ${ls.lost}L (${ls.win_rate.toFixed(0)}%)`;

    // Live Today
    $('pnl-live-today').textContent = `${lt.total_pnl>=0?'+':''}\$${Math.abs(lt.total_pnl).toFixed(2)}`;
    $('pnl-live-today').style.color = pnlColor(lt.total_pnl);
    $('pnl-live-today-detail').textContent = `${lt.won}W / ${lt.lost}L today`;

    // Paper P&L
    $('pnl-paper').textContent = `${ps.total_pnl>=0?'+':''}\$${Math.abs(ps.total_pnl).toFixed(2)}`;
    $('pnl-paper').style.color = pnlColor(ps.total_pnl);
    $('pnl-paper-detail').textContent = `${ps.total_trades} trades | ${ps.won}W ${ps.lost}L (${ps.win_rate.toFixed(0)}%)`;

    // Paper Today
    $('pnl-paper-today').textContent = `${pt.total_pnl>=0?'+':''}\$${Math.abs(pt.total_pnl).toFixed(2)}`;
    $('pnl-paper-today').style.color = pnlColor(pt.total_pnl);
    $('pnl-paper-today-detail').textContent = `${pt.won}W / ${pt.lost}L today`;

    // Combined
    $('pnl-net').textContent = `${st.total_pnl>=0?'+':''}\$${Math.abs(st.total_pnl).toFixed(2)}`;
    $('pnl-net').style.color = pnlColor(st.total_pnl);
    $('pnl-net-detail').textContent = `${st.total_trades} trades total`;

    $('pnl-today').textContent = `${ts.total_pnl>=0?'+':''}\$${Math.abs(ts.total_pnl).toFixed(2)}`;
    $('pnl-today').style.color = pnlColor(ts.total_pnl);
    $('pnl-today-detail').textContent = `${ts.won}W / ${ts.lost}L today`;

    // ── Tab counts ──
    $('tab-pos-count').textContent = positions.length;
    $('tab-hist-count').textContent = trades.length;
    $('tab-whale-count').textContent = whales.length;

    // ── Open Positions ──
    const pb = $('positions-body');
    if (!positions.length) {
      pb.innerHTML = '<tr><td colspan="9" class="empty">No open positions &mdash; waiting for copy signals</td></tr>';
    } else {
      const newPosIds = new Set(positions.map(p => p.id));
      pb.innerHTML = positions.map(p => {
        const isNew = !prevPosIds.has(p.id);
        const leaderLabel = p.leader_name ? esc(p.leader_name) : short(p.leader_addr);
        return `<tr class="row-open${isNew?' new-flash':''}">
          <td class="market-name" title="${esc(p.market_slug)}">${esc(fmtSlug(p.market_slug))}</td>
          <td><strong>${esc(p.outcome)}</strong></td>
          <td>${badge('buy','buy')}</td>
          <td>$${(p.entry_usd||0).toFixed(2)}</td>
          <td class="mono">${(p.entry_price||0).toFixed(4)}</td>
          <td class="mono">${(p.shares||0).toFixed(2)}</td>
          <td><span class="whale-link">${leaderLabel}</span></td>
          <td>${fmtTime(p.copied_at)}</td>
          <td class="dur">${fmtDuration(p.duration_seconds)}</td>
        </tr>`;
      }).join('');
      prevPosIds = newPosIds;
    }

    // ── Trade History ──
    const hb = $('history-body');
    if (!trades.length) {
      hb.innerHTML = '<tr><td colspan="11" class="empty">No trades recorded yet</td></tr>';
    } else {
      const newTradeIds = new Set(trades.map(t => t.id));
      hb.innerHTML = trades.map(t => {
        const isNew = !prevTradeIds.has(t.id);
        const rowCls = t.result === 'won' ? 'row-won' : t.result === 'lost' ? 'row-lost' : 'row-open';
        const leaderLabel = t.leader_name ? esc(t.leader_name) : short(t.leader_addr);
        const paperTag = t.dry_run ? ' <span class="badge paper">paper</span>' : '';
        return `<tr class="${rowCls}${isNew?' new-flash':''}">
          <td>${fmtTime(t.copied_at)}${paperTag}</td>
          <td class="market-name" title="${esc(t.market_slug)}">${esc(fmtSlug(t.market_slug))}</td>
          <td><strong>${esc(t.outcome)}</strong></td>
          <td>$${(t.entry_usd||0).toFixed(2)}</td>
          <td class="mono">${(t.entry_price||0).toFixed(4)}</td>
          <td class="mono">${(t.shares||0).toFixed(2)}</td>
          <td>${t.close_usd!=null ? '$'+t.close_usd.toFixed(2) : '<span class="dim">\u2014</span>'}</td>
          <td>${fmtPnl(t.result==='open'?null:t.pnl_usd)}</td>
          <td>${badge(t.result, t.result)}</td>
          <td><span class="whale-link">${leaderLabel}</span></td>
          <td class="dur">${fmtDuration(t.duration_seconds)}</td>
        </tr>`;
      }).join('');
      prevTradeIds = newTradeIds;
    }

    // ── Whales ──
    const wb = $('whales-body');
    if (!whales.length) {
      wb.innerHTML = '<tr><td colspan="10" class="empty">No whales tracked &mdash; click Refresh Whales</td></tr>';
    } else {
      wb.innerHTML = whales.map(w => {
        const pCls = w.pnl>0?'pnl-pos':w.pnl<0?'pnl-neg':'pnl-zero';
        const total = w.won + w.lost;
        const wrBar = total > 0
          ? `<div class="wr-bar" style="width:80px;display:inline-flex"><div class="wr-w" style="width:${w.won/total*100}%"></div><div class="wr-l" style="width:${w.lost/total*100}%"></div></div>`
          : '<span class="dim">\u2014</span>';
        return `<tr>
          <td><strong>#${w.rank}</strong></td>
          <td class="whale-link">${esc(w.name)}</td>
          <td class="mono">${short(w.address)}</td>
          <td>${w.tradesCopied}</td>
          <td class="blue">${w.open}</td>
          <td class="green">${w.won}</td>
          <td class="red">${w.lost}</td>
          <td>${w.winRate.toFixed(0)}% ${wrBar}</td>
          <td class="${pCls}">${w.pnl>=0?'+':''}\$${Math.abs(w.pnl).toFixed(2)}</td>
          <td><button class="btn sm red" onclick="removeWhale('${esc(w.address)}')">Remove</button></td>
        </tr>`;
      }).join('');
    }

    // ── Activity Feed ──
    const fb = $('feed-body');
    if (!feed.length) {
      fb.innerHTML = '<tr><td colspan="10" class="empty">No activity yet</td></tr>';
    } else {
      fb.innerHTML = feed.slice(0, 50).map(f => {
        return `<tr>
          <td>${fmtTime(f.seenAt)}</td>
          <td class="mono">${short(f.leaderAddr)}</td>
          <td class="market-name" title="${esc(f.marketSlug)}">${esc(fmtSlug(f.marketSlug))}</td>
          <td>${badge(f.side||'buy', f.side||'buy')}</td>
          <td><strong>${esc(f.outcome)}</strong></td>
          <td class="mono">$${(f.price||0).toFixed(4)}</td>
          <td>$${(f.amountUsd||0).toFixed(2)}</td>
          <td>${badge(f.copyStatus, f.copyStatus)}</td>
          <td>${f.result ? badge(f.result, f.result) : ''}</td>
          <td>${fmtPnl(f.pnl)}</td>
        </tr>`;
      }).join('');
    }

  } catch(e) { console.error('Refresh failed', e) }
}

/* ── Updated timer ── */
setInterval(() => {
  if(lastRefresh) {
    const ago = Math.round((Date.now() - lastRefresh)/1000);
    $('updated-text').textContent = `\u00b7 updated ${ago}s ago`;
  }
}, 1000);

/* ── Actions ── */
async function togglePause() {
  const res = await fetch('/api/toggle-pause',{method:'POST'});
  const data = await res.json();
  toast(data.paused?'Bot paused':'Bot resumed!','success');
  refresh();
}
async function toggleDryRun() {
  const res = await fetch('/api/toggle-dryrun',{method:'POST'});
  const data = await res.json();
  toast(data.dryRun?'Paper mode ON':'LIVE mode!', data.dryRun?'success':'error');
  refresh();
}
async function refreshLeaderboard() {
  $('refresh-btn').disabled = true;
  toast('Loading leaderboard...','success');
  try {
    const res = await fetch('/api/refresh-leaderboard',{method:'POST'});
    const data = await res.json();
    if(!data.ok) throw new Error(data.error);
    toast(`Loaded ${data.count} whales`,'success');
    refresh();
  } catch(e) { toast(e.message,'error') }
  $('refresh-btn').disabled = false;
}
async function removeWhale(addr) {
  await fetch('/api/remove-whale',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({address:addr})});
  toast('Whale removed','success');
  refresh();
}
function toast(msg,type) {
  const t=$('toast'); t.textContent=msg; t.className='toast '+type+' show';
  setTimeout(()=>{t.className='toast'},3500);
}

/* ── Start ── */
refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>"""


# ── HTTP Server ──────────────────────────────────────────────

class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _html(self, html):
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/":
                self._html(HTML)
            elif path == "/api/status":
                self._json(api_status())
            elif path == "/api/positions":
                self._json(api_positions())
            elif path == "/api/whales":
                self._json(api_whales())
            elif path == "/api/feed":
                self._json(api_feed())
            elif path == "/api/trades":
                self._json(api_trades())
            else:
                self.send_error(404)
        except Exception as e:
            self._json({"error": str(e)}, 500)

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            content_len = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(content_len)) if content_len > 0 else {}

            if path == "/api/toggle-pause":
                self._json(api_toggle_pause())
            elif path == "/api/toggle-dryrun":
                self._json(api_toggle_dryrun())
            elif path == "/api/refresh-leaderboard":
                self._json(api_refresh_leaderboard())
            elif path == "/api/remove-whale":
                self._json(api_remove_whale(body.get("address", "")))
            else:
                self.send_error(404)
        except Exception as e:
            self._json({"error": str(e)}, 500)


def run_dashboard():
    """Start the dashboard server (blocking)."""
    server = HTTPServer(("0.0.0.0", PORT), DashboardHandler)
    print(f"Dashboard running at http://localhost:{PORT}")
    server.serve_forever()


def start_dashboard_thread():
    """Start dashboard in a background thread (non-blocking)."""
    t = threading.Thread(target=run_dashboard, daemon=True)
    t.start()
    return t


if __name__ == "__main__":
    run_dashboard()
