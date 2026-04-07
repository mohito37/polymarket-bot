const { ClobClient } = require("@polymarket/clob-client");
const { ethers } = require("ethers");
const { MockClobClient } = require("./mock-client");
const { logInfo, logError } = require("./logger");

let _client = null;

function isPaperMode() {
  return (process.env.PAPER_TRADE || "").toLowerCase() === "true";
}

function getClient() {
  if (_client) return _client;

  // Paper-trade mode — no credentials needed
  if (isPaperMode()) {
    _client = new MockClobClient();
    return _client;
  }

  const key = process.env.CLOB_API_KEY;
  const secret = process.env.CLOB_API_SECRET;
  const passphrase = process.env.CLOB_API_PASSPHRASE;
  const pk = process.env.PRIVATE_KEY;

  if (!pk || !key || !secret || !passphrase) {
    logError("CLOB client not available — missing credentials in .env");
    return null;
  }

  const host = process.env.CLOB_HOST || "https://clob.polymarket.com";
  const chainId = parseInt(process.env.CHAIN_ID || "137", 10);

  const fullPk = pk.startsWith("0x") ? pk : `0x${pk}`;
  const wallet = new ethers.Wallet(fullPk);

  _client = new ClobClient(host, chainId, wallet, { key, secret, passphrase });
  logInfo(`Wallet: ${wallet.address}`);
  return _client;
}

async function fetchAllMarkets(client) {
  const resp = await client.getMarkets(500);
  const markets = resp?.data || [];
  logInfo(`Fetched ${markets.length} markets from API`);
  return markets;
}

module.exports = { getClient, fetchAllMarkets, isPaperMode };
