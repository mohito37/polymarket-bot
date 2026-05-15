"""
portfolio.py — Reads wallet USDC balance via direct Polygon RPC.

Architecture:
  - Bullpen's `portfolio balances` requires the JWT auth path (broken).
  - We instead query the wallet's USDC balance directly on Polygon via a
    public RPC. This is fast, free, and never depends on Bullpen.

USDC is the native USDC contract on Polygon (Circle):
  0x3c499c542cef5e3811e1192ce70d8cc03d5c3359

balanceOf(address) selector: 0x70a08231
"""

import json
import logging
import urllib.request
import urllib.error
from leaderboard import _run_bullpen, RateLimitError
from config import cfg
import state

log = logging.getLogger("copybot.portfolio")

# Key in bot_state where we stash the dry-run simulated USDC balance.
_SIM_BAL_KEY = "simulated_usdc_balance"

# Native USDC on Polygon (Circle, not the bridged USDC.e)
USDC_CONTRACT = "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359"
# eth_call selector for balanceOf(address)
BALANCE_OF_SELECTOR = "0x70a08231"

# Public Polygon RPC endpoints (try in order on failure)
POLYGON_RPCS = [
    "https://polygon-bor-rpc.publicnode.com",
    "https://polygon-rpc.com",
    "https://rpc.ankr.com/polygon",
    "https://polygon.llamarpc.com",
]


def _get_wallet_address() -> str | None:
    """Read the Bullpen-managed Polymarket wallet address from credentials."""
    import os
    cfg_path = os.path.expanduser("~/.bullpen/credentials.json")
    try:
        with open(cfg_path) as f:
            creds = json.load(f)
        return creds.get("polymarket_address") or creds.get("address")
    except Exception as e:
        log.error(f"Could not read polymarket address from credentials: {e}")
        return None


def _eth_call_balance_of(rpc_url: str, wallet: str) -> int | None:
    """Call USDC.balanceOf(wallet) on Polygon. Returns raw uint256 or None."""
    addr_padded = wallet.lower().replace("0x", "").rjust(64, "0")
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "eth_call",
        "params": [
            {"to": USDC_CONTRACT, "data": BALANCE_OF_SELECTOR + addr_padded},
            "latest",
        ],
    }
    req = urllib.request.Request(
        rpc_url,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            # publicnode + others block default Python urllib UA
            "User-Agent": "polymarket-copybot/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode())
        result = body.get("result")
        if not result or not isinstance(result, str):
            return None
        return int(result, 16)
    except (urllib.error.URLError, ValueError, TimeoutError) as e:
        log.debug(f"RPC {rpc_url} failed: {e}")
        return None


class InsufficientFundsError(Exception):
    pass


def get_usdc_balance() -> float:
    """Fetch current tradeable balance from Polymarket V2 CLOB.

    Migrated from on-chain USDC.balanceOf(wallet) (which was reading the wrong
    token at the wrong address) to clob_client.get_balance(), which returns
    Polymarket's authoritative view of the V2 trading collateral (pUSD) for
    the configured funder (V2_DEPOSIT_WALLET).

    Falls back to direct on-chain pUSD.balanceOf as a backup if the CLOB read
    fails (e.g., V2 service blip).
    """
    try:
        import clob_client
        bal = clob_client.get_balance()
        return float(bal["available_usd"])
    except Exception as e:
        log.warning(f"clob_client.get_balance() failed ({e!r}); falling back to on-chain pUSD")

    # Fallback: on-chain pUSD.balanceOf(V2_DEPOSIT_WALLET)
    import os
    wallet = os.environ.get("V2_DEPOSIT_WALLET")
    if not wallet:
        log.error("V2_DEPOSIT_WALLET not set; returning balance 0")
        return 0.0
    # pUSD on Polygon (Polymarket's V2 collateral token)
    pusd_contract = "0xc011a7e12a19f7b1f670d46f03b03f3342e82dfb"
    addr_padded = wallet.lower().replace("0x", "").rjust(64, "0")
    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "eth_call",
        "params": [
            {"to": pusd_contract, "data": BALANCE_OF_SELECTOR + addr_padded},
            "latest",
        ],
    }
    for rpc in POLYGON_RPCS:
        try:
            req = urllib.request.Request(
                rpc, data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json",
                         "User-Agent": "polymarket-copybot/1.0"},
                method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read().decode())
            result = body.get("result")
            if result and isinstance(result, str):
                return int(result, 16) / 1_000_000.0
        except Exception as e:
            log.debug(f"RPC fallback {rpc} failed: {e}")
    log.warning(f"All RPCs failed for fallback pUSD balance on {wallet[:10]}...")
    return 0.0


def get_positions() -> list[dict]:
    """Fetch current open Polymarket positions."""
    try:
        data = _run_bullpen(["polymarket", "positions", "--output", "json"])
    except RateLimitError:
        raise
    except Exception as e:
        log.error(f"Failed to fetch positions: {e}")
        return []

    if isinstance(data, list):
        return data
    elif isinstance(data, dict):
        return data.get("positions") or data.get("data") or []
    return []


def get_simulated_balance() -> float:
    """Read the dry-run simulated USDC balance from state."""
    raw = state.get_bot_state(_SIM_BAL_KEY)
    if raw is None:
        return 0.0
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def set_simulated_balance(value: float):
    """Overwrite the dry-run simulated USDC balance."""
    state.set_bot_state(_SIM_BAL_KEY, f"{max(0.0, value):.6f}")


def seed_simulated_balance_if_unset(starting_usd: float) -> float:
    """Idempotently seed the dry-run simulated balance on first launch.

    Returns the current sim balance after seeding.
    """
    raw = state.get_bot_state(_SIM_BAL_KEY)
    if raw is None:
        set_simulated_balance(starting_usd)
        log.info(f"Seeded dry-run simulated balance: ${starting_usd:.2f}")
        return starting_usd
    try:
        return float(raw)
    except (TypeError, ValueError):
        set_simulated_balance(starting_usd)
        return starting_usd


def debit_simulated_balance(amount: float) -> float:
    """Subtract amount from sim balance, clamping at 0. Returns new balance."""
    new_bal = max(0.0, get_simulated_balance() - amount)
    set_simulated_balance(new_bal)
    return new_bal


def credit_simulated_balance(amount: float) -> float:
    """Add amount to sim balance. Returns new balance."""
    new_bal = get_simulated_balance() + max(0.0, amount)
    set_simulated_balance(new_bal)
    return new_bal


def get_effective_balance() -> float:
    """Return the CASH balance used by risk checks.

    In dry-run mode this is the simulated (paper) cash balance so dry
    runs mirror live-mode capital depletion exactly. In live mode this
    is the real on-chain USDC balance.

    NOTE: this is just the free cash portion. For drawdown detection use
    get_total_portfolio_value() instead, which adds the cost basis of
    all currently-open positions — otherwise opening a position would
    look like a drawdown just because cash went down.
    """
    if cfg.DRY_RUN:
        return get_simulated_balance()
    return get_usdc_balance()


def get_total_portfolio_value() -> float:
    """Return total portfolio value = free cash + open positions at cost.

    Used for drawdown detection. This stays flat on buys (cash out +
    position in) and only moves when positions close with realized P&L.
    It's not a live mark-to-market (which would require a midpoint query
    per position — expensive and rate-limit-unfriendly) but it's the
    right notional for a "how much have I lost?" drawdown gauge.
    """
    return get_effective_balance() + get_open_exposure_usd()


def get_open_exposure_usd() -> float:
    """Sum of entry_usd across all currently open copied_positions."""
    total = 0.0
    for p in state.get_all_open_positions():
        try:
            total += float(p.get("entry_usd") or 0)
        except (TypeError, ValueError):
            continue
    return total


def calculate_trade_usd() -> float:
    """
    Returns min(FIXED_TRADE_USD, MAX_TRADE_USD).
    Raises InsufficientFundsError if the effective balance is too low.
    """
    trade_usd = min(cfg.FIXED_TRADE_USD, cfg.MAX_TRADE_USD)
    balance = get_effective_balance()
    if balance < trade_usd:
        tag = "sim" if cfg.DRY_RUN else "real"
        raise InsufficientFundsError(
            f"{tag} USDC balance ${balance:.2f} < required ${trade_usd:.2f}"
        )
    return trade_usd
