/**
 * Paper-trade mock for Bullpen CLI.
 * Simulates whale wallets, their trades, and order execution.
 */
const { logInfo } = require("./logger");

// Fake whale wallets
const MOCK_WHALES = [
  { address: "0xA1b2...F3e4", name: "CryptoShark", pnl: 142500, volume: 890000, winRate: 0.73, trades: 312 },
  { address: "0xB5c6...D7a8", name: "PolyWhale",   pnl: 98200,  volume: 650000, winRate: 0.68, trades: 245 },
  { address: "0xC9d0...E1f2", name: "AlphaHunter", pnl: 76400,  volume: 520000, winRate: 0.71, trades: 189 },
  { address: "0xD3e4...A5b6", name: "SmartMoney",  pnl: 54800,  volume: 410000, winRate: 0.65, trades: 156 },
  { address: "0xE7f8...C9d0", name: "DegenKing",   pnl: 41200,  volume: 380000, winRate: 0.62, trades: 203 },
];

// Fake markets — mix of short-term crypto price + long-term (bot should only copy short-term)
const MOCK_MARKETS = [
  // SHORT-TERM: daily/weekly crypto price — these SHOULD be copied
  { slug: "btc-above-95k-end-of-day",      question: "Will BTC be above $95,000 by end of day?",              baseProb: 0.62 },
  { slug: "btc-above-100k-end-of-week",     question: "Will Bitcoin close above $100,000 by end of week?",     baseProb: 0.45 },
  { slug: "eth-above-4k-today",             question: "Will ETH price be above $4,000 today?",                 baseProb: 0.58 },
  { slug: "btc-below-90k-24h",              question: "Will BTC drop below $90,000 in the next 24 hours?",     baseProb: 0.18 },
  { slug: "eth-above-3800-end-of-day",      question: "Will Ethereum close above $3,800 by end of day?",       baseProb: 0.71 },
  { slug: "btc-above-97k-friday",           question: "Will Bitcoin be above $97,000 by Friday?",              baseProb: 0.52 },
  { slug: "sol-above-200-today",            question: "Will SOL be above $200 today?",                         baseProb: 0.38 },
  { slug: "eth-daily-close-above-4200",     question: "Will ETH daily close be above $4,200 this week?",       baseProb: 0.33 },
  // LONG-TERM: these should be SKIPPED by the filter
  { slug: "will-btc-exceed-150k-dec-2026",  question: "Will Bitcoin exceed $150,000 by December 2026?",        baseProb: 0.35 },
  { slug: "will-eth-market-cap-exceed-btc",  question: "Will ETH market cap flip BTC in 2026?",                baseProb: 0.08 },
  { slug: "will-btc-etf-50b-cumulative",     question: "Will BTC ETF inflows exceed $50B cumulative by end of 2026?", baseProb: 0.83 },
];

// State for simulating whale activity
let _nextTradeTime = Date.now() + randomInt(8000, 15000); // first trade in 8-15s
let _tradeHistory = []; // { timestamp, whaleAddress, whaleName, slug, question, outcome, price, size }
let _tradeIdCounter = 0;

function randomInt(min, max) {
  return Math.floor(Math.random() * (max - min + 1)) + min;
}

function jitter(base, range = 0.03) {
  return Math.max(0.01, Math.min(0.99, base + (Math.random() - 0.5) * 2 * range));
}

/**
 * Generate a new fake whale trade if it's time.
 * Called by getWalletActivity to simulate trades appearing.
 */
function maybeGenerateTrade() {
  if (Date.now() < _nextTradeTime) return;

  const whale = MOCK_WHALES[randomInt(0, MOCK_WHALES.length - 1)];
  const market = MOCK_MARKETS[randomInt(0, MOCK_MARKETS.length - 1)];
  const buyYes = Math.random() > 0.4; // 60% buy YES, 40% buy NO
  const price = buyYes ? jitter(market.baseProb) : jitter(1 - market.baseProb);
  const size = randomInt(200, 2000);

  _tradeIdCounter++;
  const trade = {
    id: `mock-wt-${_tradeIdCounter}`,
    timestamp: new Date().toISOString(),
    whaleAddress: whale.address,
    whaleName: whale.name,
    slug: market.slug,
    question: market.question,
    outcome: buyYes ? "Yes" : "No",
    side: "buy",
    price: parseFloat(price.toFixed(4)),
    size,
    amount: parseFloat((price * size).toFixed(2)),
  };

  _tradeHistory.push(trade);
  logInfo(`[MOCK] Whale ${whale.name} bought ${size} ${trade.outcome} @ $${trade.price.toFixed(4)} on "${market.question}"`);

  // Schedule next trade in 15-30s
  _nextTradeTime = Date.now() + randomInt(15000, 30000);
}

// --- Mock Bullpen API functions ---

async function getLeaderboard(_period, _limit) {
  await sleep(200);
  return MOCK_WHALES.map((w, i) => ({
    rank: i + 1,
    address: w.address,
    name: w.name,
    pnl: w.pnl,
    volume: w.volume,
    winRate: w.winRate,
    numTrades: w.trades,
  }));
}

async function getWalletProfile(address) {
  await sleep(100);
  const whale = MOCK_WHALES.find((w) => w.address === address);
  if (!whale) return null;
  return { ...whale };
}

async function getWalletActivity(address, since) {
  await sleep(100);
  // Generate pending trades
  maybeGenerateTrade();

  // Return trades for this wallet since the given timestamp
  const sinceMs = since ? new Date(since).getTime() : 0;
  return _tradeHistory
    .filter((t) => t.whaleAddress === address && new Date(t.timestamp).getTime() > sinceMs)
    .map((t) => ({ ...t }));
}

async function marketBuy(slug, outcome, amount) {
  await sleep(300);
  // Find the market to calculate a realistic fill price
  const market = MOCK_MARKETS.find((m) => m.slug === slug);
  const basePrice = market
    ? (outcome === "Yes" ? market.baseProb : 1 - market.baseProb)
    : 0.5;

  // Add 1-5 cent slippage (simulates being late)
  const slippage = (randomInt(1, 5)) / 100;
  const fillPrice = Math.min(0.99, jitter(basePrice, 0.02) + slippage);
  const shares = Math.floor(amount / fillPrice);
  const cost = parseFloat((shares * fillPrice).toFixed(2));

  _tradeIdCounter++;
  const orderId = `paper-copy-${Date.now()}-${_tradeIdCounter}`;

  logInfo(`[MOCK] Filled: BUY ${shares} ${outcome} @ $${fillPrice.toFixed(4)} ($${cost}) on ${slug}`);

  return {
    success: true,
    orderId,
    fillPrice,
    shares,
    cost,
    slug,
    outcome,
  };
}

function getAllRecentTrades() {
  return _tradeHistory.slice(-50).reverse();
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

module.exports = { getLeaderboard, getWalletProfile, getWalletActivity, marketBuy, getAllRecentTrades };
