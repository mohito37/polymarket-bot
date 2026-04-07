/**
 * Whale tracker — polls tracked wallets for new trades and triggers copies.
 */
const bullpen = require("./bullpen");
const { copyTrade } = require("./copier");
const { loadPositions, resolvePosition } = require("./positions");
const { logInfo, logError } = require("./logger");

const isPaper = (process.env.PAPER_TRADE || "").toLowerCase() === "true";

const POLL_INTERVAL = parseInt(process.env.POLL_INTERVAL_SECONDS || "5", 10) * 1000;

let _whales = [];         // { address, name, pnl, volume, winRate, numTrades, lastSeen }
let _feed = [];           // recent whale trades detected (for dashboard)
let _seenTradeIds = new Set();
let _running = false;
let _pollTimer = null;

function getWhales() { return _whales; }
function getFeed() { return _feed.slice(0, 50); }
function isRunning() { return _running; }

async function loadLeaderboard() {
  const period = process.env.LEADERBOARD_PERIOD || "week";
  const limit = parseInt(process.env.LEADERBOARD_LIMIT || "10", 10);

  logInfo(`[TRACKER] Loading top ${limit} wallets (period: ${period})`);
  const leaders = await bullpen.getLeaderboard(period, limit);

  _whales = leaders.map((w) => ({
    address: w.address,
    name: w.name || w.address.slice(0, 10),
    pnl: w.pnl,
    volume: w.volume,
    winRate: w.winRate,
    numTrades: w.numTrades || w.trades,
    lastSeen: new Date().toISOString(),
    tradesCopied: 0,
  }));

  logInfo(`[TRACKER] Now tracking ${_whales.length} whales`);
  return _whales;
}

async function pollOnce() {
  if (!_running) return;

  const pollStart = Date.now();

  // Poll all whales in parallel for speed
  const results = await Promise.allSettled(
    _whales.map(async (whale) => {
      try {
        const trades = await bullpen.getWalletActivity(whale.address, whale.lastSeen);
        if (!trades || !trades.length) return;

        for (const trade of trades) {
          // Deduplicate
          const tradeKey = trade.id || `${trade.whaleAddress}-${trade.timestamp}-${trade.slug}`;
          if (_seenTradeIds.has(tradeKey)) continue;
          _seenTradeIds.add(tradeKey);

          // Only copy buys
          if (trade.side && trade.side !== "buy") continue;

          // Add to feed
          const feedEntry = {
            ...trade,
            detectedAt: new Date().toISOString(),
            copyStatus: "pending",
          };
          _feed.unshift(feedEntry);
          if (_feed.length > 100) _feed.length = 100;

          // Copy the trade
          logInfo(`[TRACKER] New trade from ${whale.name}: ${trade.outcome} on "${trade.question}"`);
          const result = await copyTrade({
            slug: trade.slug,
            question: trade.question,
            outcome: trade.outcome,
            price: trade.price,
            whaleName: whale.name,
            whaleAddress: whale.address,
          });

          feedEntry.copyStatus = result.ok ? "copied" : (result.reason || "skipped");
          if (result.ok && result.trade) {
            feedEntry.myFillPrice = result.trade.price;
            feedEntry.mySlippage = result.trade.slippage;
            whale.tradesCopied++;
          }
        }

        whale.lastSeen = new Date().toISOString();
      } catch (err) {
        logError(`[TRACKER] Poll failed for ${whale.name}`, err);
      }
    })
  );

  // In paper mode: auto-resolve trades after 30-60s to simulate outcomes
  if (isPaper) resolveOldTrades();

  const elapsed = Date.now() - pollStart;
  // Schedule next poll with minimum gap
  const nextDelay = Math.max(0, POLL_INTERVAL - elapsed);
  _pollTimer = setTimeout(pollOnce, nextDelay);
}

/**
 * Paper mode only: resolve open trades older than 30s.
 * Win probability is based on the entry price — cheaper entries win more often
 * (matches real Polymarket where low-probability bets pay more but win less).
 */
function resolveOldTrades() {
  const positions = loadPositions();
  const now = Date.now();
  let changed = false;

  for (const trade of positions.trades) {
    if (trade.status !== "open") continue;

    const age = now - new Date(trade.timestamp).getTime();
    if (age < 30000) continue; // resolve after 30 seconds

    // Win chance based on entry price: bought at 0.60 → 60% chance of winning
    const winChance = trade.price;
    const won = Math.random() < winChance;

    resolvePosition(positions, trade.orderId, won);
    logInfo(`[PAPER] Resolved: "${trade.market}" ${trade.outcome} → ${won ? "WON" : "LOST"} (PnL: ${won ? "+" : ""}$${trade.pnl.toFixed(2)})`);
    changed = true;
  }
}

function start() {
  if (_running) return;
  _running = true;
  logInfo("[TRACKER] Started polling");
  pollOnce();
}

function stop() {
  _running = false;
  if (_pollTimer) {
    clearTimeout(_pollTimer);
    _pollTimer = null;
  }
  logInfo("[TRACKER] Stopped polling");
}

function addWhale(address, name) {
  if (_whales.find((w) => w.address === address)) return false;
  _whales.push({
    address,
    name: name || address.slice(0, 10),
    pnl: 0,
    volume: 0,
    winRate: 0,
    numTrades: 0,
    lastSeen: new Date().toISOString(),
    tradesCopied: 0,
  });
  return true;
}

function removeWhale(address) {
  const idx = _whales.findIndex((w) => w.address === address);
  if (idx === -1) return false;
  _whales.splice(idx, 1);
  return true;
}

module.exports = { loadLeaderboard, start, stop, getWhales, getFeed, isRunning, addWhale, removeWhale };
