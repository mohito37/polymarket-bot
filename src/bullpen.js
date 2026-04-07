/**
 * Bullpen CLI wrapper.
 * Shells out to `bullpen` with --output json for machine-readable results.
 * In paper mode, delegates to mock-bullpen.js instead.
 */
const { execFile } = require("child_process");
const { logInfo, logError } = require("./logger");
const mock = require("./mock-bullpen");

function isPaper() {
  return (process.env.PAPER_TRADE || "").toLowerCase() === "true";
}

// --- Raw CLI executor ---

function exec(args) {
  return new Promise((resolve, reject) => {
    execFile("bullpen", args, { timeout: 15000, maxBuffer: 1024 * 1024 }, (err, stdout, stderr) => {
      if (err) {
        logError(`bullpen ${args.join(" ")} failed`, err);
        return reject(new Error(stderr || err.message));
      }
      try {
        resolve(JSON.parse(stdout));
      } catch {
        resolve(stdout.trim());
      }
    });
  });
}

// --- Public API ---

async function getLeaderboard(period, limit) {
  if (isPaper()) return mock.getLeaderboard(period, limit);
  return exec(["polymarket", "data", "leaderboard", "--period", period, "--limit", String(limit), "--output", "json"]);
}

async function getWalletProfile(address) {
  if (isPaper()) return mock.getWalletProfile(address);
  return exec(["polymarket", "data", "profile", address, "--output", "json"]);
}

async function getWalletActivity(address, since) {
  if (isPaper()) return mock.getWalletActivity(address, since);

  const args = ["polymarket", "activity", "--address", address, "--type", "trade", "--side", "buy", "--output", "json", "--limit", "20"];
  if (since) args.push("--start", since);
  return exec(args);
}

async function marketBuy(slug, outcome, amount) {
  if (isPaper()) return mock.marketBuy(slug, outcome, amount);
  return exec(["polymarket", "buy", slug, outcome, String(amount), "--yes", "--output", "json"]);
}

function getAllRecentTrades() {
  if (isPaper()) return mock.getAllRecentTrades();
  return [];
}

module.exports = { getLeaderboard, getWalletProfile, getWalletActivity, marketBuy, getAllRecentTrades };
