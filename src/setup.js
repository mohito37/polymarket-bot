/**
 * One-time setup: derives API credentials from your wallet.
 * Run this ONCE, then copy the output into your .env file.
 *
 * Usage: npm run setup
 */
require("dotenv").config();

const { ClobClient } = require("@polymarket/clob-client");
const { ethers } = require("ethers");

async function main() {
  if (!process.env.PRIVATE_KEY) {
    console.error("Set PRIVATE_KEY in your .env file first.");
    process.exit(1);
  }

  const pk = process.env.PRIVATE_KEY.startsWith("0x")
    ? process.env.PRIVATE_KEY
    : `0x${process.env.PRIVATE_KEY}`;
  const wallet = new ethers.Wallet(pk);

  const host = process.env.CLOB_HOST || "https://clob.polymarket.com";
  const chainId = parseInt(process.env.CHAIN_ID || "137", 10);

  console.log(`Wallet address: ${wallet.address}`);
  console.log(`Deriving API credentials from ${host}...\n`);

  const client = new ClobClient(host, chainId, wallet);
  const creds = await client.createOrDeriveApiKey();

  console.log("Add these to your .env file:\n");
  console.log(`CLOB_API_KEY=${creds.key}`);
  console.log(`CLOB_API_SECRET=${creds.secret}`);
  console.log(`CLOB_API_PASSPHRASE=${creds.passphrase}`);
}

main().catch((err) => {
  console.error("Setup failed:", err.message || err);
  process.exit(1);
});
