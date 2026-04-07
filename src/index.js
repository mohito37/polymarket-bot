const dotenvPath = require("path").join(__dirname, "..", ".env");
require("dotenv").config({ path: dotenvPath });

const tracker = require("./tracker");
const { logInfo, logError } = require("./logger");

const isPaper = (process.env.PAPER_TRADE || "").toLowerCase() === "true";

async function main() {
  logInfo("══════════════════════════════════════════════");
  logInfo("  Whale Copytrade Bot" + (isPaper ? " (PAPER MODE)" : ""));
  logInfo("══════════════════════════════════════════════");
  logInfo(`Config: $${process.env.COPY_TRADE_SIZE || 5}/trade, $${process.env.MAX_TOTAL_EXPOSURE || 50} max exposure, ${process.env.POLL_INTERVAL_SECONDS || 5}s polling`);

  // Start dashboard
  require("./dashboard");

  // Load leaderboard and start tracking
  await tracker.loadLeaderboard();
  tracker.start();

  logInfo("Dashboard: http://localhost:3456");
  logInfo("Tracking started — watching for whale trades...");
}

main().catch((err) => {
  logError("Fatal error", err);
  process.exit(1);
});
