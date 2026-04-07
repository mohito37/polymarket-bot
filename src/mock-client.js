/**
 * Paper-trading mock client.
 * Simulates the Polymarket CLOB API with realistic BTC/ETH markets.
 * No real money, no real API calls — everything stays local.
 */
const { logInfo } = require("./logger");

// Fake markets with realistic questions and starting probabilities
const MOCK_MARKETS = [
  { id: "btc-100k-2026",   question: "Will Bitcoin exceed $100,000 by June 2026?",      baseProb: 0.72 },
  { id: "btc-150k-2026",   question: "Will Bitcoin exceed $150,000 by December 2026?",   baseProb: 0.35 },
  { id: "btc-50k-drop",    question: "Will Bitcoin drop below $50,000 in 2026?",          baseProb: 0.12 },
  { id: "eth-10k-2026",    question: "Will Ethereum exceed $10,000 by December 2026?",    baseProb: 0.22 },
  { id: "eth-5k-2026",     question: "Will Ethereum exceed $5,000 by June 2026?",         baseProb: 0.55 },
  { id: "eth-pos-upgrade",  question: "Will Ethereum ship its next major upgrade by Q3 2026?", baseProb: 0.78 },
  { id: "btc-etf-flows",   question: "Will BTC ETF inflows exceed $50B cumulative by end of 2026?", baseProb: 0.83 },
  { id: "eth-btc-flip",    question: "Will ETH market cap exceed BTC market cap in 2026?", baseProb: 0.08 },
];

let _orderCounter = 0;

// Add small random noise to prices so they feel alive
function jitter(base, range = 0.03) {
  const noise = (Math.random() - 0.5) * 2 * range;
  return Math.max(0.01, Math.min(0.99, base + noise));
}

function buildMarkets() {
  return MOCK_MARKETS.map((m) => {
    const yesPrice = jitter(m.baseProb);
    const noPrice = parseFloat((1 - yesPrice).toFixed(4));
    return {
      condition_id: m.id,
      question: m.question,
      active: true,
      closed: false,
      tokens: [
        { token_id: m.id + "-yes", outcome: "Yes", price: yesPrice.toFixed(4) },
        { token_id: m.id + "-no",  outcome: "No",  price: noPrice.toFixed(4) },
      ],
    };
  });
}

class MockClobClient {
  constructor() {
    logInfo("[PAPER] Mock CLOB client initialized — no real trades will be placed");
  }

  async getMarkets(_limit) {
    // Simulate a small API delay
    await sleep(300);
    const markets = buildMarkets();
    return { data: markets, limit: 500, count: markets.length };
  }

  async createAndPostOrder({ tokenID, price, side, size }) {
    await sleep(200);
    _orderCounter++;
    const orderId = "paper-" + Date.now() + "-" + _orderCounter;
    logInfo(`[PAPER] Order placed: ${side} ${size} shares of ${tokenID} @ ${price} → ${orderId}`);
    return { success: true, orderID: orderId };
  }

  async cancelOrder(orderId) {
    await sleep(100);
    logInfo(`[PAPER] Order cancelled: ${orderId}`);
    return { success: true };
  }

  async getOpenOrders() {
    return [];
  }
}

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

module.exports = { MockClobClient };
