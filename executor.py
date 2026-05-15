"""
executor.py — Executes trades via Polymarket V2 CLOB (py-clob-client-v2).

Migrated from Bullpen CLI subprocess calls to direct SDK calls in clob_client.
DRY_RUN simulation paths are unchanged; only the LIVE branches now go through
the SDK. Public function signatures and dict return shapes are preserved so
callers in bot.py / exit_manager.py don't need to change.

BUY orders:
  clob_client.market_buy(token_id, amount_usd, tick_size, neg_risk)
  Uses FAK (Fill-And-Kill) — partial fills accepted, unfilled portion cancelled.

SELL orders:
  clob_client.market_sell(token_id, shares, tick_size, neg_risk)
  Same FAK semantics.
"""

import logging
from config import cfg
from leaderboard import RateLimitError  # kept for backwards-compat; LIVE no longer hits the rate-limit path
import state
import portfolio
import clob_client

log = logging.getLogger("copybot.executor")


def _execute_live_buy(token_id: str, trade_usd: float) -> dict:
    """
    Submit a market BUY via clob_client. Returns a normalized dict the
    rest of executor.py can interpret.
    """
    meta = clob_client.get_market_info(token_id)
    try:
        resp = clob_client.market_buy(
            token_id=token_id,
            amount_usd=trade_usd,
            tick_size=meta["tick_size"],
            neg_risk=meta["neg_risk"],
        )
    except clob_client.V2ServiceDown as e:
        log.error("market_buy: V2 service down: %s", e)
        return {"success": False, "error": "v2_service_down", "detail": str(e)[:200]}
    except clob_client.InsufficientFunds as e:
        log.error("market_buy: insufficient funds: %s", e)
        state.set_bot_state("paused", "true")
        return {"success": False, "error": "insufficient_funds", "detail": str(e)[:200]}
    except clob_client.AuthError as e:
        log.error("market_buy: auth error: %s", e)
        state.set_bot_state("paused", "true")
        return {"success": False, "error": "auth", "detail": str(e)[:200]}
    except clob_client.OrderbookMissing as e:
        log.warning("market_buy: no orderbook: %s", e)
        return {"success": False, "error": "no_orderbook", "detail": str(e)[:200]}
    except clob_client.OrderRejected as e:
        log.warning("market_buy: rejected: %s", e.reason)
        return {"success": False, "error": "trade_rejected", "detail": e.reason[:200], "raw": e.raw}
    except Exception as e:
        log.exception("market_buy: unexpected error")
        return {"success": False, "error": "unexpected", "detail": str(e)[:200]}

    resp["success"] = bool(resp.get("success", True))
    resp["exit_code"] = 0
    return resp


def _execute_live_sell(token_id: str, shares: float) -> dict:
    """Submit a market SELL via clob_client. Mirrors _execute_live_buy."""
    meta = clob_client.get_market_info(token_id)
    try:
        resp = clob_client.market_sell(
            token_id=token_id,
            shares=shares,
            tick_size=meta["tick_size"],
            neg_risk=meta["neg_risk"],
        )
    except clob_client.V2ServiceDown as e:
        log.error("market_sell: V2 service down: %s", e)
        return {"success": False, "error": "v2_service_down", "detail": str(e)[:200]}
    except clob_client.InsufficientFunds as e:
        log.error("market_sell: insufficient funds: %s", e)
        return {"success": False, "error": "insufficient_funds", "detail": str(e)[:200]}
    except clob_client.AuthError as e:
        log.error("market_sell: auth error: %s", e)
        state.set_bot_state("paused", "true")
        return {"success": False, "error": "auth", "detail": str(e)[:200]}
    except clob_client.OrderbookMissing as e:
        log.warning("market_sell: no orderbook: %s", e)
        return {"success": False, "error": "no_orderbook", "detail": str(e)[:200]}
    except clob_client.OrderRejected as e:
        log.warning("market_sell: rejected: %s", e.reason)
        return {"success": False, "error": "trade_rejected", "detail": e.reason[:200], "raw": e.raw}
    except Exception as e:
        log.exception("market_sell: unexpected error")
        return {"success": False, "error": "unexpected", "detail": str(e)[:200]}

    resp["success"] = bool(resp.get("success", True))
    resp["exit_code"] = 0
    return resp


def _parse_fill(result: dict, fallback_size: float, fallback_price: float) -> tuple:
    """
    Extract (shares, fill_price, order_id) from a CLOB response.

    A FAK market order returns making/taking amounts in 6-decimal integer strings
    (or possibly empty strings if status is still 'live'/partial). We fall back to
    estimates if the SDK hasn't yet populated the actual fill amounts.
    """
    making = result.get("makingAmount") or ""
    taking = result.get("takingAmount") or ""

    shares = 0.0
    fill_price = 0.0

    try:
        m = float(making) / 1e6 if making else 0.0
        t = float(taking) / 1e6 if taking else 0.0
    except (ValueError, TypeError):
        m, t = 0.0, 0.0

    side_is_buy = result.get("_side") == "BUY" or False  # passed-in hint

    if m > 0 and t > 0:
        # For BUY: making = USDC spent, taking = shares received
        # For SELL: making = shares sold, taking = USDC received
        # We disambiguate via the magnitude: shares typically > USDC for sub-$1 tokens
        # but safer to rely on the caller knowing side. The fallbacks cover both cases.
        if side_is_buy:
            shares = t
            fill_price = m / t if t > 0 else fallback_price
        else:
            shares = m
            fill_price = t / m if m > 0 else fallback_price
    else:
        shares = fallback_size
        fill_price = fallback_price

    order_id = str(
        result.get("orderID")
        or result.get("order_id")
        or result.get("id")
        or result.get("transaction_hash")
        or result.get("transactionHash")
        or ""
    )
    return shares, fill_price, order_id


# ── BUY — Production Buy ───────────────────────────────────

def execute_buy(candidate, trade_usd: float) -> dict:
    """Execute a buy via CLOB market order (or simulate in dry-run)."""
    if cfg.DRY_RUN:
        limit_price = min(candidate.price + cfg.BUY_PRICE_BUFFER, 0.99)
        shares = trade_usd / max(limit_price, 0.01)

        if shares < cfg.MIN_SHARES_TO_BUY:
            return {
                "success": False,
                "error": f"projected_shares_too_low ({shares:.1f} < {cfg.MIN_SHARES_TO_BUY})",
            }

        new_sim_bal = portfolio.debit_simulated_balance(trade_usd)
        log.info(
            f"[DRY RUN] BUY {candidate.outcome} on {candidate.market_slug} "
            f"for ${trade_usd:.2f} @ {limit_price:.4f} "
            f"({shares:.1f} shares, sim bal: ${new_sim_bal:.2f})"
        )
        mock_result = {
            "success": True,
            "dry_run": True,
            "order_id": f"dry_{candidate.trade_id[:16]}",
            "shares": shares,
            "fill_price": limit_price,
            "sim_balance_after": new_sim_bal,
        }
        state.save_copied_position({
            "market_slug": candidate.market_slug,
            "outcome": candidate.outcome,
            "shares": shares,
            "entry_price": limit_price,
            "entry_usd": trade_usd,
            "order_id": mock_result["order_id"],
            "leader_addr": candidate.leader_addr,
            "dry_run": 1,
            "token_id": candidate.token_id,
        })
        return mock_result

    # ── LIVE: CLOB market buy via clob_client ──
    result = _execute_live_buy(candidate.token_id, trade_usd)

    if result["success"]:
        result["_side"] = "BUY"
        shares, fill_price, order_id = _parse_fill(
            result,
            fallback_size=trade_usd / max(candidate.price, 0.01),
            fallback_price=candidate.price,
        )

        if not order_id:
            log.warning(
                f"Buy returned success but no order_id — treating as failed: {result}"
            )
            return {"success": False, "error": "no_order_id_in_response", "raw": result}

        state.save_copied_position({
            "market_slug": candidate.market_slug,
            "outcome": candidate.outcome,
            "shares": shares,
            "entry_price": fill_price,
            "entry_usd": trade_usd,
            "order_id": order_id,
            "leader_addr": candidate.leader_addr,
            "dry_run": 0,
            "token_id": candidate.token_id,
        })
        result["shares"] = shares
        result["fill_price"] = fill_price
        result["order_id"] = order_id
        log.info(
            f"LIVE BUY confirmed: {candidate.market_slug} {candidate.outcome} "
            f"${trade_usd:.2f} -> {shares:.2f} shares @ {fill_price:.4f} "
            f"order={order_id}"
        )

    return result


# ── SELL — Tranche Exit (TP / SL / Safety) ─────────────────

def execute_tranche_sell(
    position: dict,
    shares_to_sell: float,
    tranche: str,
    current_price: float,
    token_id: str,
) -> dict:
    """Sell a tranche of shares for TP/SL/safety exit."""
    pos_id = position["id"]

    if shares_to_sell < cfg.MIN_SHARES_TO_SELL:
        log.debug(
            f"Tranche {tranche} skipped for pos#{pos_id}: "
            f"{shares_to_sell:.1f} shares < min {cfg.MIN_SHARES_TO_SELL}"
        )
        return {"success": False, "error": "shares_below_minimum", "tranche": tranche}

    estimated_proceeds = shares_to_sell * current_price

    if cfg.DRY_RUN:
        new_sim_bal = portfolio.credit_simulated_balance(estimated_proceeds)
        log.info(
            f"[DRY RUN] SELL tranche={tranche} pos#{pos_id}: "
            f"{shares_to_sell:.4f} shares @ {current_price:.4f} "
            f"-> ${estimated_proceeds:.2f} (sim bal: ${new_sim_bal:.2f})"
        )
        state.update_position_after_tranche_sell(
            pos_id, shares_to_sell, tranche, estimated_proceeds
        )
        state.log_exit_event(
            pos_id, tranche, shares_to_sell, current_price,
            estimated_proceeds, dry_run=True
        )
        return {
            "success": True,
            "dry_run": True,
            "tranche": tranche,
            "shares_sold": shares_to_sell,
            "price": current_price,
            "proceeds": estimated_proceeds,
            "sim_balance_after": new_sim_bal,
        }

    # ── LIVE: CLOB market sell via clob_client ──
    result = _execute_live_sell(token_id, shares_to_sell)

    if result["success"]:
        result["_side"] = "SELL"
        _, fill_price, _ = _parse_fill(
            result, fallback_size=shares_to_sell, fallback_price=current_price
        )
        # For SELLs proceeds = shares * fill_price (or use takingAmount directly)
        taking = result.get("takingAmount") or ""
        try:
            proceeds = float(taking) / 1e6 if taking else estimated_proceeds
        except (ValueError, TypeError):
            proceeds = estimated_proceeds

        state.update_position_after_tranche_sell(
            pos_id, shares_to_sell, tranche, proceeds
        )
        state.log_exit_event(
            pos_id, tranche, shares_to_sell, current_price,
            proceeds, dry_run=False
        )
        result["tranche"] = tranche
        result["shares_sold"] = shares_to_sell
        result["price"] = fill_price or current_price
        result["proceeds"] = proceeds

    return result


# ── SELL — Leader Exit (full position close) ───────────────

def execute_leader_exit(candidate) -> dict:
    """Execute a sell when the leader exits the same position."""
    pos = state.get_open_position(candidate.market_slug, candidate.outcome)
    if pos is None:
        return {"success": False, "error": "no_open_position"}

    shares = pos.get("shares_remaining") or pos["shares"]

    if shares < cfg.MIN_SHARES_TO_SELL:
        log.info(
            f"Leader exit skipped: only {shares:.1f} shares remaining "
            f"(< min {cfg.MIN_SHARES_TO_SELL}) on {candidate.market_slug}"
        )
        return {"success": False, "error": "shares_below_minimum"}

    estimated_proceeds = shares * candidate.price

    if cfg.DRY_RUN:
        pnl = estimated_proceeds - pos["entry_usd"]
        new_sim_bal = portfolio.credit_simulated_balance(estimated_proceeds)
        log.info(
            f"[DRY RUN] LEADER EXIT {shares:.4f} shares of {candidate.outcome} "
            f"on {candidate.market_slug} -> ${estimated_proceeds:.2f} "
            f"pnl ${pnl:+.2f} (sim bal: ${new_sim_bal:.2f})"
        )
        state.update_position_after_tranche_sell(
            pos["id"], shares, "leader_exit", estimated_proceeds
        )
        state.log_exit_event(
            pos["id"], "leader_exit", shares, candidate.price,
            estimated_proceeds, dry_run=True
        )
        return {
            "success": True,
            "dry_run": True,
            "shares_sold": shares,
            "proceeds": estimated_proceeds,
            "pnl_usd": pnl,
            "result": "won" if pnl > 0 else "lost",
            "entry_usd": pos["entry_usd"],
            "sim_balance_after": new_sim_bal,
        }

    # ── LIVE: CLOB market sell via clob_client ──
    result = _execute_live_sell(candidate.token_id, shares)

    if result["success"]:
        result["_side"] = "SELL"
        taking = result.get("takingAmount") or ""
        try:
            proceeds = float(taking) / 1e6 if taking else estimated_proceeds
        except (ValueError, TypeError):
            proceeds = estimated_proceeds

        pnl = proceeds - pos["entry_usd"]
        state.update_position_after_tranche_sell(
            pos["id"], shares, "leader_exit", proceeds
        )
        state.log_exit_event(
            pos["id"], "leader_exit", shares, candidate.price,
            proceeds, dry_run=False
        )
        result["shares_sold"] = shares
        result["proceeds"] = proceeds
        result["pnl_usd"] = pnl
        result["result"] = "won" if pnl > 0 else "lost"
        result["entry_usd"] = pos["entry_usd"]

    return result
