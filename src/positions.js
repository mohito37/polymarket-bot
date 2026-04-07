const fs = require("fs");
const path = require("path");

const POSITIONS_FILE = path.join(__dirname, "..", "positions.json");

function loadPositions() {
  try {
    if (fs.existsSync(POSITIONS_FILE)) {
      return JSON.parse(fs.readFileSync(POSITIONS_FILE, "utf-8"));
    }
  } catch {
    // Start fresh if file is corrupted
  }
  return { trades: [], totalExposure: 0 };
}

function savePositions(positions) {
  fs.writeFileSync(POSITIONS_FILE, JSON.stringify(positions, null, 2));
}

function addPosition(positions, trade) {
  positions.trades.push({
    timestamp: new Date().toISOString(),
    conditionId: trade.conditionId,
    market: trade.market,
    tokenId: trade.tokenId,
    outcome: trade.outcome,
    price: trade.price,
    size: trade.size,
    cost: trade.cost,
    orderId: trade.orderId,
    // Copytrade metadata
    copiedFrom: trade.copiedFrom || null,
    copiedName: trade.copiedName || null,
    whalePrice: trade.whalePrice || null,
    slippage: trade.slippage || null,
    slippagePct: trade.slippagePct || null,
    // Result tracking
    status: "open",       // open | won | lost
    resolvedAt: null,
    payout: null,         // $ received if won (size * $1 per share)
    pnl: null,            // payout - cost
  });
  positions.totalExposure += trade.cost;
  savePositions(positions);
}

function resolvePosition(positions, orderId, won) {
  const trade = positions.trades.find((t) => t.orderId === orderId);
  if (!trade || trade.status !== "open") return false;

  trade.status = won ? "won" : "lost";
  trade.resolvedAt = new Date().toISOString();
  trade.payout = won ? trade.size : 0;    // $1 per share if won, $0 if lost
  trade.pnl = parseFloat((trade.payout - trade.cost).toFixed(2));

  // Release exposure
  positions.totalExposure = Math.max(0, positions.totalExposure - trade.cost);

  savePositions(positions);
  return trade;
}

function getStats(positions) {
  const resolved = positions.trades.filter((t) => t.status !== "open");
  const wins = resolved.filter((t) => t.status === "won");
  const losses = resolved.filter((t) => t.status === "lost");
  const totalPnl = resolved.reduce((s, t) => s + (t.pnl || 0), 0);
  const open = positions.trades.filter((t) => t.status === "open");

  return {
    total: positions.trades.length,
    open: open.length,
    won: wins.length,
    lost: losses.length,
    winRate: resolved.length > 0 ? (wins.length / resolved.length) : 0,
    totalPnl,
    totalCost: resolved.reduce((s, t) => s + t.cost, 0),
    totalPayout: resolved.reduce((s, t) => s + (t.payout || 0), 0),
  };
}

function canTrade(positions, cost, maxTotalExposure) {
  return positions.totalExposure + cost <= maxTotalExposure;
}

function getMarketExposure(positions, conditionId) {
  return positions.trades
    .filter((t) => t.conditionId === conditionId)
    .reduce((sum, t) => sum + t.cost, 0);
}

module.exports = { loadPositions, savePositions, addPosition, canTrade, getMarketExposure, resolvePosition, getStats };
