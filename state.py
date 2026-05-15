"""
state.py — SQLite persistence: seen trades, copied positions, win/loss tracking.
"""

import sqlite3
import time
import logging
from pathlib import Path
from config import cfg

log = logging.getLogger("copybot.state")

_conn: sqlite3.Connection | None = None


def _get_conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        db_path = Path(cfg.STATE_DB)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the dashboard runs in a daemon thread and
        #   may touch state.py helpers; sharing one conn across threads is
        #   safe here because all writes go through single-statement commits.
        # timeout=10: sqlite3's Python-side lock wait (covers driver-level
        #   contention before we even get to the C busy_handler).
        _conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            timeout=10.0,
        )
        _conn.row_factory = sqlite3.Row
        # WAL = concurrent readers + 1 writer. busy_timeout converts lock
        # contention into a short wait instead of an instant "database is
        # locked" error — absolutely required when the dashboard thread and
        # the main bot loop both write. synchronous=NORMAL is the standard
        # safe+fast setting for WAL.
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA busy_timeout=5000")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _init_tables(_conn)
    return _conn


def _init_tables(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS seen_trades (
            trade_id    TEXT PRIMARY KEY,
            leader_addr TEXT NOT NULL,
            market_slug TEXT NOT NULL,
            outcome     TEXT NOT NULL,
            side        TEXT NOT NULL,
            price       REAL,
            amount_usd  REAL,
            seen_at     INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS copied_positions (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            market_slug   TEXT NOT NULL,
            outcome       TEXT NOT NULL,
            shares        REAL NOT NULL,
            entry_price   REAL,
            entry_usd     REAL NOT NULL,
            order_id      TEXT,
            leader_addr   TEXT NOT NULL,
            copied_at     INTEGER NOT NULL,
            closed_at     INTEGER,
            close_usd     REAL,
            dry_run       INTEGER DEFAULT 0,
            -- Win/loss tracking fields
            result        TEXT DEFAULT 'open',   -- 'open' | 'won' | 'lost' | 'partial'
            pnl_usd       REAL DEFAULT 0.0,
            resolved_at   INTEGER,
            resolution    TEXT                    -- market resolution outcome string
        );

        CREATE TABLE IF NOT EXISTS followed_wallets (
            address       TEXT PRIMARY KEY,
            rank          INTEGER,
            username      TEXT DEFAULT '',
            followed_at   INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS portfolio_snapshots (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            total_usd     REAL NOT NULL,
            snapshot_at   INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS bot_state (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS exit_log (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            position_id   INTEGER NOT NULL,
            tranche       TEXT NOT NULL,
            shares_sold   REAL NOT NULL,
            price         REAL NOT NULL,
            proceeds_usd  REAL NOT NULL,
            executed_at   INTEGER NOT NULL,
            dry_run       INTEGER DEFAULT 0
        );
    """)
    conn.commit()
    _migrate_columns(conn)


def _migrate_columns(conn: sqlite3.Connection):
    """Add new tranche-tracking columns if they don't exist yet."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(copied_positions)").fetchall()}
    migrations = [
        ("shares_remaining",       "REAL"),
        ("tp1_executed",           "INTEGER DEFAULT 0"),
        ("tp2_executed",           "INTEGER DEFAULT 0"),
        ("safety_exit_executed",   "INTEGER DEFAULT 0"),
        ("sl_executed",            "INTEGER DEFAULT 0"),
        ("token_id",               "TEXT DEFAULT ''"),
    ]
    for col_name, col_type in migrations:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE copied_positions ADD COLUMN {col_name} {col_type}")
            log.info(f"Migrated: added column {col_name} to copied_positions")
    # Backfill shares_remaining for any rows where it's NULL
    conn.execute(
        "UPDATE copied_positions SET shares_remaining = shares "
        "WHERE shares_remaining IS NULL AND closed_at IS NULL"
    )
    conn.commit()


# ── Seen Trades ──────────────────────────────────────────────

def is_trade_seen(trade_id: str) -> bool:
    row = _get_conn().execute(
        "SELECT 1 FROM seen_trades WHERE trade_id = ?", (trade_id,)
    ).fetchone()
    return row is not None


def mark_trade_seen(trade):
    _get_conn().execute(
        """INSERT OR IGNORE INTO seen_trades
           (trade_id, leader_addr, market_slug, outcome, side, price, amount_usd, seen_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (trade.trade_id, trade.leader_addr, trade.market_slug,
         trade.outcome, trade.side, trade.price, trade.amount_usd, int(time.time()))
    )
    _get_conn().commit()


# ── Copied Positions ────────────────────────────────────────

def save_copied_position(position: dict):
    _get_conn().execute(
        """INSERT INTO copied_positions
           (market_slug, outcome, shares, entry_price, entry_usd, order_id,
            leader_addr, copied_at, dry_run, result, pnl_usd,
            shares_remaining, tp1_executed, tp2_executed,
            safety_exit_executed, sl_executed, token_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 0.0,
                   ?, 0, 0, 0, 0, ?)""",
        (position["market_slug"], position["outcome"], position["shares"],
         position["entry_price"], position["entry_usd"], position.get("order_id"),
         position["leader_addr"], int(time.time()), position.get("dry_run", 0),
         position["shares"],  # shares_remaining = shares (full position)
         position.get("token_id", ""))
    )
    _get_conn().commit()


def close_position(market_slug: str, outcome: str, close_usd: float):
    """Close a position and calculate P&L."""
    pos = get_open_position(market_slug, outcome)
    if pos is None:
        return
    pnl = close_usd - pos["entry_usd"]
    result = "won" if pnl > 0 else ("lost" if pnl < 0 else "partial")
    _get_conn().execute(
        """UPDATE copied_positions
           SET closed_at = ?, close_usd = ?, pnl_usd = ?, result = ?
           WHERE id = ?""",
        (int(time.time()), close_usd, pnl, result, pos["id"])
    )
    _get_conn().commit()


def get_open_position(market_slug: str, outcome: str) -> dict | None:
    row = _get_conn().execute(
        """SELECT * FROM copied_positions
           WHERE market_slug = ? AND outcome = ? AND closed_at IS NULL
           ORDER BY copied_at DESC LIMIT 1""",
        (market_slug, outcome)
    ).fetchone()
    return dict(row) if row else None


def get_all_open_positions() -> list[dict]:
    rows = _get_conn().execute(
        "SELECT * FROM copied_positions WHERE closed_at IS NULL ORDER BY copied_at DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def resolve_position(position_id: int, result: str, pnl_usd: float, resolution: str):
    """Mark a position as resolved by the market (won/lost).

    Also sets closed_at so the position leaves the open set and
    won't be re-processed by the resolution checker."""
    now = int(time.time())
    _get_conn().execute(
        """UPDATE copied_positions
           SET result = ?, pnl_usd = ?, resolved_at = ?, resolution = ?,
               closed_at = COALESCE(closed_at, ?)
           WHERE id = ?""",
        (result, pnl_usd, now, resolution, now, position_id)
    )
    _get_conn().commit()


# ── Win/Loss Stats ──────────────────────────────────────────

def get_trade_stats(since_ts: int = 0, dry_run: int | None = None) -> dict:
    """Return win/loss/open counts and total P&L since a given timestamp.

    Args:
        since_ts: only count positions created at or after this unix timestamp.
        dry_run:  None = all trades, 0 = live only, 1 = paper only.
    """
    conn = _get_conn()
    where = "copied_at >= ?"
    params: list = [since_ts]
    if dry_run is not None:
        where += " AND dry_run = ?"
        params.append(dry_run)

    rows = conn.execute(
        f"""SELECT result, COUNT(*) as cnt, SUM(pnl_usd) as total_pnl
           FROM copied_positions
           WHERE {where}
           GROUP BY result""",
        params,
    ).fetchall()

    stats = {
        "won": 0, "lost": 0, "open": 0, "partial": 0,
        "won_pnl": 0.0, "lost_pnl": 0.0, "total_pnl": 0.0,
        "total_trades": 0
    }
    for row in rows:
        r = row["result"]
        cnt = row["cnt"]
        pnl = row["total_pnl"] or 0.0
        stats[r] = cnt
        stats["total_trades"] += cnt
        stats["total_pnl"] += pnl
        if r == "won":
            stats["won_pnl"] = pnl
        elif r == "lost":
            stats["lost_pnl"] = pnl

    if stats["won"] + stats["lost"] > 0:
        stats["win_rate"] = stats["won"] / (stats["won"] + stats["lost"]) * 100
    else:
        stats["win_rate"] = 0.0

    return stats


def get_all_time_stats(dry_run: int | None = None) -> dict:
    return get_trade_stats(since_ts=0, dry_run=dry_run)


def get_today_stats(dry_run: int | None = None) -> dict:
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return get_trade_stats(since_ts=int(midnight.timestamp()), dry_run=dry_run)


def get_recent_closed_trades(limit: int = 10) -> list[dict]:
    """Return recently closed trades with win/loss info."""
    rows = _get_conn().execute(
        """SELECT * FROM copied_positions
           WHERE closed_at IS NOT NULL OR resolved_at IS NOT NULL
           ORDER BY COALESCE(resolved_at, closed_at) DESC
           LIMIT ?""",
        (limit,)
    ).fetchall()
    return [dict(r) for r in rows]


# ── Followed Wallets ────────────────────────────────────────

def get_followed_wallets() -> list[dict]:
    # Ordering by rank gives a stable, deterministic sequence so the
    # round-robin rotation cursor in tracker.get_new_trades() always
    # advances through the same sequence of leaders.
    rows = _get_conn().execute(
        "SELECT * FROM followed_wallets ORDER BY rank ASC"
    ).fetchall()
    return [dict(r) for r in rows]


def add_followed_wallet(address: str, rank: int, username: str = ""):
    _get_conn().execute(
        "INSERT OR REPLACE INTO followed_wallets (address, rank, username, followed_at) VALUES (?, ?, ?, ?)",
        (address, rank, username, int(time.time()))
    )
    _get_conn().commit()


def remove_followed_wallet(address: str):
    _get_conn().execute("DELETE FROM followed_wallets WHERE address = ?", (address,))
    _get_conn().commit()


# ── Portfolio Snapshots ─────────────────────────────────────

def save_portfolio_snapshot(total_usd: float):
    _get_conn().execute(
        "INSERT INTO portfolio_snapshots (total_usd, snapshot_at) VALUES (?, ?)",
        (total_usd, int(time.time()))
    )
    _get_conn().commit()


# ── Bot State KV ─────────────────────────────────────────────

def set_bot_state(key: str, value: str):
    _get_conn().execute(
        "INSERT OR REPLACE INTO bot_state (key, value) VALUES (?, ?)",
        (key, value)
    )
    _get_conn().commit()


def get_bot_state(key: str) -> str | None:
    row = _get_conn().execute(
        "SELECT value FROM bot_state WHERE key = ?", (key,)
    ).fetchone()
    return row["value"] if row else None


# ── Tranche Exit Tracking ──────────────────────────────────

def update_position_after_tranche_sell(
    position_id: int,
    shares_sold: float,
    tranche: str,
    proceeds_usd: float,
):
    """Update a position after a partial tranche sell.

    - Decrements shares_remaining
    - Sets the _executed flag for the tranche (tp1, tp2, safety_exit, sl)
    - Accumulates close_usd with partial proceeds
    - If shares_remaining <= 0, marks the position fully closed
    """
    conn = _get_conn()
    pos = conn.execute(
        "SELECT * FROM copied_positions WHERE id = ?", (position_id,)
    ).fetchone()
    if pos is None:
        log.warning(f"update_position_after_tranche_sell: position {position_id} not found")
        return

    pos = dict(pos)
    new_remaining = max(0.0, (pos.get("shares_remaining") or pos["shares"]) - shares_sold)
    old_close_usd = pos.get("close_usd") or 0.0
    new_close_usd = old_close_usd + proceeds_usd

    # Determine which flag to set
    flag_col = {
        "tp1": "tp1_executed",
        "tp2": "tp2_executed",
        "safety_exit": "safety_exit_executed",
        "sl": "sl_executed",
        "leader_exit": None,  # no dedicated flag
    }.get(tranche)

    # Build dynamic UPDATE
    sets = ["shares_remaining = ?", "close_usd = ?"]
    params: list = [new_remaining, new_close_usd]

    if flag_col:
        sets.append(f"{flag_col} = 1")

    # If fully closed
    if new_remaining <= 0:
        pnl = new_close_usd - pos["entry_usd"]
        result = "won" if pnl > 0 else ("lost" if pnl < 0 else "partial")
        sets.extend(["closed_at = ?", "pnl_usd = ?", "result = ?"])
        params.extend([int(time.time()), pnl, result])

    params.append(position_id)
    sql = f"UPDATE copied_positions SET {', '.join(sets)} WHERE id = ?"
    conn.execute(sql, params)
    conn.commit()

    log.info(
        f"Tranche {tranche} on pos#{position_id}: sold {shares_sold:.4f} shares, "
        f"remaining={new_remaining:.4f}, proceeds=${proceeds_usd:.2f}"
    )


def log_exit_event(
    position_id: int,
    tranche: str,
    shares_sold: float,
    price: float,
    proceeds_usd: float,
    dry_run: bool = False,
):
    """Record a row in exit_log for audit trail."""
    _get_conn().execute(
        """INSERT INTO exit_log
           (position_id, tranche, shares_sold, price, proceeds_usd, executed_at, dry_run)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (position_id, tranche, shares_sold, price, proceeds_usd,
         int(time.time()), 1 if dry_run else 0)
    )
    _get_conn().commit()
