/**
 * Trade copier — executes copy trades when whale signals arrive.
 */
const bullpen = require("./bullpen");
const { loadPositions, addPosition, canTrade } = require("./positions");
const { logTrade, logInfo, logError } = require("./logger");

const COPY_TRADE_SIZE = parseFloat(process.env.COPY_TRADE_SIZE || "5");
const MAX_TOTAL_EXPOSURE = parseFloat(process.env.MAX_TOTAL_EXPOSURE || "50");

// Short-term crypto price keywords — we ONLY copy these
const SHORT_TERM_KEYWORDS = [
  "end of day", "today", "tonight", "by midnight",
  "end of week", "this week", "friday",
  "24 hour", "24h", "next 24",
  "above", "below", "close above", "close below",
  "price of", "btc price", "eth price", "bitcoin price", "ethereum price",
  "daily close",
];

// Long-term keywords to reject
const LONG_TERM_REJECT = [
  "by december", "by june", "by march", "by q3", "by q4", "by q1", "by q2",
  "in 2026", "in 2027", "by end of 2026", "cumulative",
  "market cap", "upgrade", "ship", "etf", "regulation", "president",
  "election", "flip",
];

function isShortTermCryptoTrade(question) {
  const q = (question || "").toLowerCase();

  // Must mention crypto
  const hasCrypto = ["btc", "bitcoin", "eth", "ethereum", "crypto", "sol", "solana"].some((k) => q.includes(k));
  if (!hasCrypto) return false;

  // Reject obvious long-term markets
  if (LONG_TERM_REJECT.some((k) => q.includes(k))) return false;

  // Accept if it has short-term price action keywords
  if (SHORT_TERM_KEYWORDS.some((k) => q.includes(k))) return true;

  // Accept price threshold markets with no long-term indicator
  // e.g. "Will BTC be above $95,000?" (no date = likely short-term)
  if (/\$[\d,]+/.test(q) && (q.includes("above") || q.includes("below"))) return true;

  return false;
}

async function copyTrade(whaleTrade) {
  const { slug, question, outcome, price: whalePrice, whaleName, whaleAddress } = whaleTrade;

  // Filter: only short-term crypto price markets
  if (!isShortTermCryptoTrade(question)) {
    logInfo(`[COPIER] SKIP — not a short-term crypto trade: "${question}"`);
    return { skipped: true, reason: "not_short_term" };
  }

  // Risk checks
  const positions = loadPositions();

  if (!canTrade(positions, COPY_TRADE_SIZE, MAX_TOTAL_EXPOSURE)) {
    logInfo(`[COPIER] SKIP — would exceed max exposure ($${positions.totalExposure.toFixed(2)} / $${MAX_TOTAL_EXPOSURE})`);
    return { skipped: true, reason: "max_exposure" };
  }

  // Check if we're already in this exact market+outcome
  const alreadyIn = positions.trades.find(
    (t) => t.market === question && t.outcome === outcome
  );
  if (alreadyIn) {
    logInfo(`[COPIER] SKIP — already have ${outcome} position on "${question}"`);
    return { skipped: true, reason: "duplicate" };
  }

  // Execute market buy
  logInfo(`[COPIER] Copying ${whaleName}: BUY ${outcome} $${COPY_TRADE_SIZE} on "${question}"`);

  try {
    const result = await bullpen.marketBuy(slug, outcome, COPY_TRADE_SIZE);

    if (!result || result.success === false) {
      logError("[COPIER] Order failed", { message: result?.error || "unknown" });
      return { skipped: true, reason: "order_failed", error: result?.error };
    }

    const slippage = result.fillPrice - whalePrice;
    const slippagePct = ((slippage / whalePrice) * 100).toFixed(1);

    const trade = {
      conditionId: slug,
      market: question,
      tokenId: slug,
      outcome,
      price: result.fillPrice,
      size: result.shares,
      cost: result.cost,
      orderId: result.orderId,
      // Copytrade-specific metadata
      copiedFrom: whaleAddress,
      copiedName: whaleName,
      whalePrice,
      slippage: parseFloat(slippage.toFixed(4)),
      slippagePct: parseFloat(slippagePct),
    };

    addPosition(positions, trade);
    logTrade(trade);

    logInfo(
      `[COPIER] FILLED: ${result.shares} ${outcome} @ $${result.fillPrice.toFixed(4)} ($${result.cost}) — slippage: ${slippage >= 0 ? "+" : ""}$${slippage.toFixed(4)} (${slippagePct}%)`
    );

    return { ok: true, trade };
  } catch (err) {
    logError("[COPIER] Execution error", err);
    return { skipped: true, reason: "error", error: err.message };
  }
}

module.exports = { copyTrade, isShortTermCryptoTrade };
