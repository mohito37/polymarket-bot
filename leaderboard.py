"""
leaderboard.py — Fetches top N traders, auto follow/unfollow via bullpen CLI.

Verified JSON from: bullpen polymarket data leaderboard --output json --limit 10
Actual shape:
[
  {
    "rank": 1,
    "username": "Theo4",
    "address": "0x5668...",
    "volume": "43013258.51",
    "pnl": "22053933.75",
    "win_rate": null,
    "trades_count": null,
    "profile_image": "",
    "x_username": "",
    "verified": false
  },
  ...
]
"""

import json
import subprocess
import logging
from config import cfg
import state

log = logging.getLogger("copybot.leaderboard")


class RateLimitError(Exception):
    pass


def _run_bullpen(args: list[str], timeout: int = 30, parse_json: bool = True) -> dict | list | str:
    """Run a bullpen CLI subcommand.

    Set parse_json=False for write commands (tracker follow/unfollow,
    polymarket buy/sell --output text) that return plain text.
    """
    cmd = ["bullpen"] + args
    log.debug(f"Running: {' '.join(cmd)}")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        log.error(f"Timeout running: {' '.join(cmd)}")
        raise

    # Rate-limit detection: ONLY look at stderr, and only when the call
    # actually failed. We deliberately DO NOT scan stdout, because stdout
    # contains the JSON payload — and Polymarket transaction hashes / token
    # IDs are long random hex/decimal strings that frequently contain the
    # substring "429" purely by chance, which would otherwise produce
    # constant false-positive rate-limit errors on perfectly successful
    # responses.
    stderr_lc = result.stderr.lower()
    if result.returncode != 0:
        rl_trigger = None
        for needle in ("rate limit", "429 too many", "too many requests", " 429 ", "http 429"):
            if needle in stderr_lc:
                rl_trigger = needle
                break
        if rl_trigger:
            idx = stderr_lc.find(rl_trigger)
            snippet = stderr_lc[max(0, idx - 30): idx + 80].replace("\n", " ")
            raise RateLimitError(
                f"trigger='{rl_trigger}' snippet='...{snippet}...' cmd={' '.join(cmd)}"
            )

    if "not logged in" in stderr_lc:
        raise RuntimeError("Not logged in. Run: bullpen login")

    if result.returncode != 0:
        log.error(f"bullpen error (code {result.returncode}): {result.stderr.strip()}")
        raise RuntimeError(f"bullpen exited {result.returncode}: {result.stderr.strip()[:200]}")

    if not parse_json:
        return result.stdout.strip()

    # Strip any leading deprecation warnings or status messages that may have
    # leaked into stdout before the JSON payload.
    stdout = result.stdout.lstrip()
    if stdout and stdout[0] not in "{[":
        # Skip until first JSON-looking character
        for i, ch in enumerate(stdout):
            if ch in "{[":
                stdout = stdout[i:]
                break

    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        log.error(f"Failed to parse JSON from bullpen: {result.stdout[:200]}")
        raise


def refresh_leaderboard() -> list[dict]:
    """
    1. Fetch top N from the public leaderboard endpoint
    2. Update our local followed_wallets table
    3. Return current list of followed wallet dicts

    Note: We do NOT call `bullpen tracker follow/unfollow` because that
    requires the JWT auth path which is broken in Bullpen CLI 0.1.42.
    Instead we maintain the followed list in our local state DB and call
    `polymarket activity --address ADDR` directly per leader (public, no
    JWT required).
    """
    try:
        data = _run_bullpen([
            "polymarket", "data", "leaderboard",
            "--period", cfg.LEADERBOARD_PERIOD,
            "--limit", str(cfg.TOP_N_TRADERS),
            "--output", "json"
        ])
    except Exception as e:
        log.warning(f"Leaderboard fetch failed, keeping existing wallets: {e}")
        return state.get_followed_wallets()

    # Parse addresses from response
    new_wallets = {}
    for entry in data:
        addr = entry.get("address", "")
        rank = entry.get("rank", 0)
        username = entry.get("username", "")
        pnl = entry.get("pnl", "0")
        volume = entry.get("volume", "0")
        if addr:
            new_wallets[addr] = {
                "rank": rank,
                "username": username,
                "pnl": float(pnl) if pnl else 0,
                "volume": float(volume) if volume else 0,
            }

    if not new_wallets:
        log.warning("Leaderboard returned no wallets — keeping existing.")
        return state.get_followed_wallets()

    current = {w["address"] for w in state.get_followed_wallets()}
    new_set = set(new_wallets.keys())

    # Add new wallets to local state (no remote follow needed)
    to_add = new_set - current
    for addr in to_add:
        info = new_wallets[addr]
        state.add_followed_wallet(addr, info["rank"], info["username"])
        log.info(f"TRACKING: {info['username'] or addr[:10]}... (rank #{info['rank']})")

    # Remove wallets that dropped off the leaderboard
    to_remove = current - new_set
    for addr in to_remove:
        state.remove_followed_wallet(addr)
        log.info(f"UNTRACKED: {addr[:10]}... (dropped from top {cfg.TOP_N_TRADERS})")

    # Update ranks for existing wallets
    for addr in new_set & current:
        info = new_wallets[addr]
        state.add_followed_wallet(addr, info["rank"], info["username"])

    return state.get_followed_wallets()
