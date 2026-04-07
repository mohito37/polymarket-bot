const fs = require("fs");
const path = require("path");

const LOG_DIR = path.join(__dirname, "..", "logs");
const TRADE_LOG = path.join(LOG_DIR, "trades.log");

function ensureLogDir() {
  if (!fs.existsSync(LOG_DIR)) {
    fs.mkdirSync(LOG_DIR, { recursive: true });
  }
}

function logTrade(trade) {
  ensureLogDir();
  const entry = {
    timestamp: new Date().toISOString(),
    ...trade,
  };
  fs.appendFileSync(TRADE_LOG, JSON.stringify(entry) + "\n");
  console.log(
    `[TRADE] ${entry.timestamp} | ${trade.market} | BUY ${trade.outcome} @ ${trade.price.toFixed(4)} | size: ${trade.size} | cost: $${trade.cost.toFixed(2)} | orderID: ${trade.orderId}`
  );
}

function logInfo(msg) {
  console.log(`[INFO]  ${new Date().toISOString()} | ${msg}`);
}

function logError(msg, err) {
  console.error(
    `[ERROR] ${new Date().toISOString()} | ${msg}${err ? ` — ${err.message || err}` : ""}`
  );
}

module.exports = { logTrade, logInfo, logError };
