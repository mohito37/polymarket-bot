const { Side } = require("@polymarket/clob-client");
const { logTrade, logInfo, logError } = require("./logger");
const { addPosition, canTrade, getMarketExposure } = require("./positions");

const CRYPTO_KEYWORDS = ["bitcoin", "btc", "ethereum", "eth"];
const BUY_YES_THRESHOLD = 0.3; // Buy YES when probability < 30%
const BUY_NO_THRESHOLD = 0.7; // Buy NO when probability > 70%

function isCryptoMarket(market) {
  const q = (market.question || "").toLowerCase();
  return CRYPTO_KEYWORDS.some((kw) => q.includes(kw));
}

function getTokens(market) {
  const tokens = market.tokens || [];
  const yes = tokens.find((t) => t.outcome === "Yes");
  const no = tokens.find((t) => t.outcome === "No");
  return { yes, no };
}

async function evaluateAndTrade(client, markets, positions, config) {
  const { maxTradeSize, maxTotalExposure } = config;

  const cryptoMarkets = markets.filter(
    (m) => m.active && !m.closed && isCryptoMarket(m)
  );
  logInfo(`Found ${cryptoMarkets.length} active BTC/ETH markets`);

  for (const market of cryptoMarkets) {
    try {
      const { yes, no } = getTokens(market);
      if (!yes || !no) continue;

      const yesPrice = parseFloat(yes.price || "0");
      const noPrice = parseFloat(no.price || "0");
      if (yesPrice <= 0 && noPrice <= 0) continue;

      // YES price = probability of the event happening
      const probability = yesPrice || 1 - noPrice;

      logInfo(
        `  "${market.question}" — prob: ${(probability * 100).toFixed(1)}% (YES=${yesPrice.toFixed(4)}, NO=${noPrice.toFixed(4)})`
      );

      let tokenId, outcome, price;

      if (probability < BUY_YES_THRESHOLD && yesPrice > 0) {
        // Probability is low — buy YES as a contrarian bet
        tokenId = yes.token_id;
        outcome = "YES";
        price = yesPrice;
      } else if (probability > BUY_NO_THRESHOLD && noPrice > 0) {
        // Probability is high — buy NO as a contrarian bet
        tokenId = no.token_id;
        outcome = "NO";
        price = noPrice;
      } else {
        continue; // No signal — probability is in the 30-70% dead zone
      }

      // Calculate size: how many shares we can buy with maxTradeSize dollars
      const size = Math.floor(maxTradeSize / price);
      if (size <= 0) continue;
      const cost = price * size;

      // --- Risk checks ---
      if (!canTrade(positions, cost, maxTotalExposure)) {
        logInfo(
          `  SKIP — would exceed max exposure ($${positions.totalExposure.toFixed(2)} + $${cost.toFixed(2)} > $${maxTotalExposure})`
        );
        continue;
      }

      const marketExp = getMarketExposure(positions, market.condition_id);
      if (marketExp + cost > maxTradeSize * 2) {
        logInfo(
          `  SKIP — too much exposure on this market ($${marketExp.toFixed(2)})`
        );
        continue;
      }

      // --- Place order ---
      logInfo(
        `  ORDER: BUY ${size} ${outcome} @ ${price.toFixed(4)} ($${cost.toFixed(2)}) on "${market.question}"`
      );

      const resp = await client.createAndPostOrder({
        tokenID: tokenId,
        price,
        side: Side.BUY,
        size,
      });

      if (resp?.success === false) {
        logError(`  Order rejected: ${resp.errorMsg || "unknown reason"}`);
        continue;
      }

      const trade = {
        conditionId: market.condition_id,
        market: market.question,
        tokenId,
        outcome,
        price,
        size,
        cost,
        orderId: resp?.orderID || "unknown",
      };

      addPosition(positions, trade);
      logTrade(trade);
    } catch (err) {
      logError(`  Failed on "${market.question}"`, err);
    }
  }
}

module.exports = { evaluateAndTrade, isCryptoMarket };
