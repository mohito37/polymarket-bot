"""
clob_client.py — Polymarket V2 trade client, replaces bullpen subprocess calls
in executor.py only. Read paths (leaderboard / market data / portfolio reads)
remain on Bullpen CLI.

Architecture:
  - Signer:   POLYBOT2_PK  (EOA, the wallet that signs orders)
  - Funder:   V2_DEPOSIT_WALLET  (0xE696ABc6...100296 — the V2 trading account)
  - Sig type: POLY_1271 (int 3) — Polymarket-1271 / Solady TypedDataSign
  - API key:  EOA-bound key from .env (works because Polymarket links the key
              to the user account, not strict address equality)

Public functions (mirrors what executor.py needs):
  - market_buy(token_id, amount_usd, tick_size, neg_risk)  -> dict
  - market_sell(token_id, shares, tick_size, neg_risk)     -> dict
  - cancel_order(order_id)                                  -> dict
  - cancel_all_orders()                                     -> dict
  - get_balance()                                           -> dict
  - get_open_orders()                                       -> list

Exceptions raised (callers should catch these by name):
  - V2ServiceDown        — Polymarket V2 outage (425 / "service not ready")
  - OrderbookMissing     — no orderbook for this token
  - InsufficientFunds    — collateral too low
  - AuthError            — API key / signature mismatch (re-check creds)
  - OrderRejected        — generic order rejection with .reason
"""

import os
import logging
from typing import Optional, List
from py_clob_client_v2 import (
    ClobClient, ApiCreds, MarketOrderArgs, OrderType, Side,
    PartialCreateOrderOptions, BalanceAllowanceParams, AssetType,
)
from py_clob_client_v2.order_utils.model.signature_type_v2 import SignatureTypeV2

log = logging.getLogger("copybot.clob")

HOST = "https://clob.polymarket.com"
CHAIN_ID = 137
DEFAULT_FUNDER = "0xE696ABc6E94ca8BD97740FA4C7bDBd3702100296"


class V2ServiceDown(Exception):
    pass


class OrderbookMissing(Exception):
    pass


class InsufficientFunds(Exception):
    pass


class AuthError(Exception):
    pass


class OrderRejected(Exception):
    def __init__(self, reason: str, raw: dict = None):
        super().__init__(reason)
        self.reason = reason
        self.raw = raw or {}


_client_singleton: Optional[ClobClient] = None


def _client() -> ClobClient:
    global _client_singleton
    if _client_singleton is not None:
        return _client_singleton

    pk = os.environ["POLYBOT2_PK"]
    if not pk.startswith("0x"):
        pk = "0x" + pk

    creds = ApiCreds(
        api_key=os.environ["POLYMARKET_CLOB_API_KEY"],
        api_secret=os.environ["POLYMARKET_CLOB_SECRET"],
        api_passphrase=os.environ["POLYMARKET_CLOB_PASSPHRASE"],
    )
    funder = os.environ.get("V2_DEPOSIT_WALLET", DEFAULT_FUNDER)

    _client_singleton = ClobClient(
        host=HOST,
        chain_id=CHAIN_ID,
        key=pk,
        creds=creds,
        signature_type=int(SignatureTypeV2.POLY_1271),
        funder=funder,
    )
    log.info("clob_client initialized: funder=%s sig_type=POLY_1271", funder)
    return _client_singleton


def _classify(exc: Exception) -> Exception:
    """Translate an SDK exception into one of our typed exceptions."""
    msg = str(exc).lower()
    if "service not ready" in msg or "425" in msg:
        return V2ServiceDown(str(exc))
    if "orderbook" in msg and ("exist" in msg or "not found" in msg):
        return OrderbookMissing(str(exc))
    if "insufficient" in msg or ("balance" in msg and "low" in msg):
        return InsufficientFunds(str(exc))
    if "api key" in msg or "signer address" in msg or "invalid l1" in msg:
        return AuthError(str(exc))
    if "maker address not allowed" in msg:
        return AuthError(
            "Polymarket rejected the funder address. Check V2_DEPOSIT_WALLET in .env "
            "is the correct trading account address (not a deposit gateway). "
            "Original error: " + str(exc)
        )
    return OrderRejected(str(exc))


def market_buy(
    token_id: str,
    amount_usd: float,
    tick_size: str = "0.01",
    neg_risk: bool = True,
) -> dict:
    """
    Market BUY $amount_usd of `token_id`. Uses FAK (Fill-And-Kill) so any unfilled
    portion is cancelled rather than left in the book.

    Returns: {"orderID": str, "status": str, "makingAmount": str, "takingAmount": str,
              "success": bool, "errorMsg": str}
    """
    log.info(
        "market_buy token=%s... amount=$%.2f tick=%s neg_risk=%s",
        token_id[:10], amount_usd, tick_size, neg_risk,
    )
    try:
        resp = _client().create_and_post_market_order(
            order_args=MarketOrderArgs(
                token_id=token_id,
                amount=amount_usd,
                side=Side.BUY,
                order_type=OrderType.FAK,
            ),
            options=PartialCreateOrderOptions(tick_size=tick_size, neg_risk=neg_risk),
            order_type=OrderType.FAK,
        )
    except Exception as e:
        log.error("market_buy SDK error: %s", e)
        raise _classify(e)

    log.info("market_buy result: orderID=%s status=%s", resp.get("orderID"), resp.get("status"))
    if not resp.get("success", True):
        raise OrderRejected(resp.get("errorMsg") or "order rejected by Polymarket", resp)
    return resp


def market_sell(
    token_id: str,
    shares: float,
    tick_size: str = "0.01",
    neg_risk: bool = True,
) -> dict:
    """
    Market SELL `shares` of `token_id`. FAK so unfilled portion cancels.

    Returns: same shape as market_buy.
    """
    log.info(
        "market_sell token=%s... shares=%.4f tick=%s neg_risk=%s",
        token_id[:10], shares, tick_size, neg_risk,
    )
    try:
        resp = _client().create_and_post_market_order(
            order_args=MarketOrderArgs(
                token_id=token_id,
                amount=shares,
                side=Side.SELL,
                order_type=OrderType.FAK,
            ),
            options=PartialCreateOrderOptions(tick_size=tick_size, neg_risk=neg_risk),
            order_type=OrderType.FAK,
        )
    except Exception as e:
        log.error("market_sell SDK error: %s", e)
        raise _classify(e)

    log.info("market_sell result: orderID=%s status=%s", resp.get("orderID"), resp.get("status"))
    if not resp.get("success", True):
        raise OrderRejected(resp.get("errorMsg") or "order rejected by Polymarket", resp)
    return resp


def cancel_order(order_id: str) -> dict:
    """Cancel a single open order by its on-chain hash. SDK uses cancel_orders([id])."""
    try:
        resp = _client().cancel_orders([order_id])
    except Exception as e:
        log.error("cancel_order SDK error: %s", e)
        raise _classify(e)
    log.info("cancel_order result: %s", resp)
    return resp


def cancel_all_orders() -> dict:
    """Cancel every open order on the bot account. Useful for emergency stop."""
    try:
        resp = _client().cancel_all()
    except Exception as e:
        log.error("cancel_all SDK error: %s", e)
        raise _classify(e)
    log.info("cancel_all result: %s", resp)
    return resp


def get_balance() -> dict:
    """
    Return current collateral balance + on-chain allowances.

    Returns: {"available_usd": float, "allowances": dict, "raw": dict}
    """
    bal = _client().get_balance_allowance(
        BalanceAllowanceParams(asset_type=AssetType.COLLATERAL)
    )
    return {
        "available_usd": int(bal["balance"]) / 1e6,
        "allowances": bal.get("allowances", {}),
        "raw": bal,
    }


def get_open_orders() -> list:
    """List open orders. Used by reconciliation / health checks."""
    client = _client()
    # SDK exposes get_orders() in newer versions; fall back gracefully
    for name in ("get_orders", "get_open_orders", "list_orders"):
        fn = getattr(client, name, None)
        if fn:
            try:
                result = fn()
                return list(result) if hasattr(result, "__iter__") else []
            except Exception as e:
                log.warning("%s failed: %s", name, e)
    log.warning("no open-orders method found on SDK; returning []")
    return []


# ── Market metadata (tick size + neg-risk flag) ────────────────────────
# Cached per token_id since these don't change for a given market.
_market_meta_cache: dict = {}


def get_market_info(token_id: str) -> dict:
    """
    Return {"tick_size": str, "neg_risk": bool} for a token_id.
    Cached after first lookup. Falls back to safe defaults on SDK failure
    (tick=0.01, neg_risk=True), which match the most common Polymarket markets.
    """
    if token_id in _market_meta_cache:
        return _market_meta_cache[token_id]

    c = _client()
    tick = "0.01"
    nr = True
    try:
        raw_tick = c.get_tick_size(token_id)
        # SDK may return a string or a dict like {"tick_size": "0.01"}
        if isinstance(raw_tick, dict):
            tick = str(raw_tick.get("tick_size") or raw_tick.get("minimum_tick_size") or "0.01")
        else:
            tick = str(raw_tick)
    except Exception as e:
        log.warning("get_tick_size(%s...) fallback to 0.01: %s", token_id[:10], e)

    try:
        raw_nr = c.get_neg_risk(token_id)
        if isinstance(raw_nr, dict):
            nr = bool(raw_nr.get("neg_risk", True))
        else:
            nr = bool(raw_nr)
    except Exception as e:
        log.warning("get_neg_risk(%s...) fallback to True: %s", token_id[:10], e)

    info = {"tick_size": tick, "neg_risk": nr}
    _market_meta_cache[token_id] = info
    log.debug("market_info[%s...] = %s", token_id[:10], info)
    return info
