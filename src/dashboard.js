const dotenvPath = require("path").join(__dirname, "..", ".env");
require("dotenv").config({ path: dotenvPath });

const express = require("express");
const fs = require("fs");
const path = require("path");
const tracker = require("./tracker");
const { copyTrade } = require("./copier");
const { getStats } = require("./positions");
const { logInfo, logError } = require("./logger");

const app = express();
app.use(express.json());

const PORT = 3456;
const POSITIONS_FILE = path.join(__dirname, "..", "positions.json");
const TRADE_LOG = path.join(__dirname, "..", "logs", "trades.log");

const COPY_TRADE_SIZE = parseFloat(process.env.COPY_TRADE_SIZE || "5");
const MAX_TOTAL_EXPOSURE = parseFloat(process.env.MAX_TOTAL_EXPOSURE || "50");
const isPaper = (process.env.PAPER_TRADE || "").toLowerCase() === "true";

// --- API routes ---

app.get("/api/status", (_req, res) => {
  const positions = readPositions();
  const stats = getStats(positions);
  res.json({
    totalExposure: positions.totalExposure,
    maxExposure: MAX_TOTAL_EXPOSURE,
    copyTradeSize: COPY_TRADE_SIZE,
    positionCount: positions.trades.length,
    positions: positions.trades,
    tracking: tracker.isRunning(),
    whaleCount: tracker.getWhales().length,
    paperMode: isPaper,
    stats,
  });
});

app.get("/api/whales", (_req, res) => {
  res.json(tracker.getWhales());
});

app.get("/api/feed", (_req, res) => {
  res.json(tracker.getFeed());
});

app.get("/api/trades", (_req, res) => {
  res.json(readTradeLog());
});

app.post("/api/toggle", (_req, res) => {
  if (tracker.isRunning()) {
    tracker.stop();
    res.json({ running: false });
  } else {
    tracker.start();
    res.json({ running: true });
  }
});

app.post("/api/refresh-leaderboard", async (_req, res) => {
  try {
    const whales = await tracker.loadLeaderboard();
    res.json({ ok: true, count: whales.length });
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post("/api/copy", async (req, res) => {
  try {
    const { slug, question, outcome, price, whaleName, whaleAddress } = req.body;
    const result = await copyTrade({ slug, question, outcome, price, whaleName, whaleAddress });
    if (result.ok) {
      res.json(result);
    } else {
      res.status(400).json(result);
    }
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.post("/api/track", (req, res) => {
  const { address, name, action } = req.body;
  if (action === "remove") {
    tracker.removeWhale(address);
    res.json({ ok: true });
  } else {
    tracker.addWhale(address, name);
    res.json({ ok: true });
  }
});

// --- HTML ---
app.get("/", (_req, res) => {
  res.type("html").send(HTML);
});

// --- Helpers ---
function readPositions() {
  try {
    if (fs.existsSync(POSITIONS_FILE)) return JSON.parse(fs.readFileSync(POSITIONS_FILE, "utf-8"));
  } catch {}
  return { trades: [], totalExposure: 0 };
}

function readTradeLog() {
  try {
    if (fs.existsSync(TRADE_LOG)) {
      return fs.readFileSync(TRADE_LOG, "utf-8").trim().split("\n").filter(Boolean)
        .map((l) => { try { return JSON.parse(l); } catch { return null; } })
        .filter(Boolean).reverse().slice(0, 50);
    }
  } catch {}
  return [];
}

// --- Inline HTML ---
const HTML = `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Whale Copytrade Bot</title>
<style>
  *{box-sizing:border-box;margin:0;padding:0}
  body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;background:#0f1117;color:#e1e4e8;padding:20px}
  .header{display:flex;justify-content:space-between;align-items:center;margin-bottom:16px}
  h1{font-size:20px}
  .subtitle{color:#8b949e;font-size:12px}
  .controls{display:flex;gap:8px}
  .btn{padding:7px 14px;border-radius:7px;border:1px solid #30363d;background:#21262d;color:#e1e4e8;font-size:12px;font-weight:600;cursor:pointer;transition:background .15s}
  .btn:hover{background:#30363d}
  .btn:disabled{opacity:.5;cursor:not-allowed}
  .btn.primary{background:#238636;border-color:#2ea043;color:#fff}
  .btn.primary:hover{background:#2ea043}
  .btn.danger{background:#da3633;border-color:#f85149;color:#fff}
  .btn.danger:hover{background:#f85149}
  .btn.sm{padding:3px 8px;font-size:10px;border-radius:5px}
  .btn.copy-btn{background:#1f6feb;border-color:#388bfd;color:#fff;font-size:10px;padding:3px 8px}
  .btn.copy-btn:hover{background:#388bfd}
  .cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:20px}
  .card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:14px}
  .card .label{font-size:10px;color:#8b949e;text-transform:uppercase;letter-spacing:.5px;margin-bottom:3px}
  .card .value{font-size:22px;font-weight:700}
  .card .value.green{color:#3fb950}.card .value.yellow{color:#d29922}.card .value.blue{color:#58a6ff}.card .value.red{color:#f85149}
  .bar-bg{height:5px;background:#30363d;border-radius:3px;margin-top:6px}
  .bar-fill{height:5px;border-radius:3px;transition:width .5s;background:#3fb950}
  .bar-fill.warn{background:#d29922}.bar-fill.danger{background:#f85149}
  .dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px}
  .dot.on{background:#3fb950}.dot.off{background:#f85149}.dot.pulse{animation:pulse 1.5s infinite}
  @keyframes pulse{0%,100%{opacity:1}50%{opacity:.4}}
  h2{font-size:14px;margin-bottom:8px;border-bottom:1px solid #30363d;padding-bottom:5px;display:flex;align-items:center;justify-content:space-between}
  .section{margin-bottom:22px}
  table{width:100%;border-collapse:collapse;font-size:11px}
  th{text-align:left;color:#8b949e;font-weight:600;padding:5px 8px;border-bottom:1px solid #30363d;white-space:nowrap}
  td{padding:5px 8px;border-bottom:1px solid #21262d}
  tr:hover td{background:#1c2128}
  .badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:10px;font-weight:600}
  .badge.yes{background:#0d4429;color:#3fb950}.badge.no{background:#4a1e1e;color:#f85149}
  .badge.copied{background:#0d3868;color:#58a6ff}.badge.skipped{background:#3d2e00;color:#d29922}.badge.pending{background:#30363d;color:#8b949e}
  .empty{color:#484f58;text-align:center;padding:24px}
  .paper-banner{background:#d29922;color:#000;text-align:center;padding:7px;font-weight:700;font-size:12px;border-radius:7px;margin-bottom:14px;letter-spacing:.5px}
  .toast{position:fixed;bottom:20px;right:20px;padding:10px 18px;border-radius:7px;font-size:12px;font-weight:600;z-index:200;transform:translateY(80px);opacity:0;transition:all .3s}
  .toast.show{transform:translateY(0);opacity:1}
  .toast.success{background:#238636;color:#fff}.toast.error{background:#da3633;color:#fff}
  .mono{font-family:monospace;font-size:10px;color:#8b949e}
  .slippage-pos{color:#f85149}.slippage-neg{color:#3fb950}
  .refresh-note{color:#484f58;font-size:10px;text-align:right;margin-top:6px}
  .spinner{display:inline-block;width:12px;height:12px;border:2px solid #30363d;border-top-color:#58a6ff;border-radius:50%;animation:spin .6s linear infinite;vertical-align:middle}
  @keyframes spin{to{transform:rotate(360deg)}}
  .whale-name{color:#58a6ff;font-weight:600}
</style>
</head>
<body>

<div class="paper-banner" id="paper-banner" style="display:none">PAPER TRADING MODE — No real money is being used</div>

<div class="header">
  <div>
    <h1>Whale Copytrade Bot</h1>
    <p class="subtitle"><span class="dot" id="track-dot"></span><span id="track-text">Loading...</span></p>
  </div>
  <div class="controls">
    <button class="btn" onclick="refreshLeaderboard()">Refresh Whales</button>
    <button class="btn primary" id="toggle-btn" onclick="toggle()">Start Tracking</button>
  </div>
</div>

<div class="cards">
  <div class="card"><div class="label">Exposure</div><div class="value green" id="exposure">$0</div>
    <div class="bar-bg"><div class="bar-fill" id="exp-bar" style="width:0%"></div></div></div>
  <div class="card"><div class="label">Max Exposure</div><div class="value blue" id="max-exp">$50</div></div>
  <div class="card"><div class="label">Per Trade</div><div class="value blue" id="trade-size">$5</div></div>
  <div class="card"><div class="label">Copies Made</div><div class="value yellow" id="copy-count">0</div></div>
  <div class="card"><div class="label">Whales Tracked</div><div class="value blue" id="whale-count">0</div></div>
  <div class="card"><div class="label">Won / Lost</div><div class="value" id="win-loss"><span class="green">0</span><span style="color:#484f58"> / </span><span class="red">0</span></div></div>
  <div class="card"><div class="label">Win Rate</div><div class="value yellow" id="win-rate">—</div></div>
  <div class="card"><div class="label">Total P&L</div><div class="value" id="total-pnl" style="color:#3fb950">$0.00</div></div>
</div>

<div class="section">
  <h2>Tracked Whales <span id="whale-note" style="font-weight:400;font-size:11px;color:#8b949e"></span></h2>
  <table><thead><tr><th>Rank</th><th>Name</th><th>Address</th><th>PnL</th><th>Win Rate</th><th>Volume</th><th>Copied</th><th></th></tr></thead>
  <tbody id="whales-body"><tr><td colspan="8" class="empty">Click "Refresh Whales" to load leaderboard</td></tr></tbody></table>
</div>

<div class="section">
  <h2>Live Whale Feed <span class="spinner" id="feed-spinner" style="display:none"></span></h2>
  <table><thead><tr><th>Time</th><th>Whale</th><th>Market</th><th>Side</th><th>Price</th><th>Size</th><th>Status</th><th>Slippage</th><th></th></tr></thead>
  <tbody id="feed-body"><tr><td colspan="9" class="empty">Waiting for whale trades...</td></tr></tbody></table>
</div>

<div class="section">
  <h2>My Copy Trades</h2>
  <table><thead><tr><th>Time</th><th>Market</th><th>Side</th><th>Whale Price</th><th>My Price</th><th>Slippage</th><th>Cost</th><th>Result</th><th>P&L</th><th>Copied From</th></tr></thead>
  <tbody id="copies-body"><tr><td colspan="10" class="empty">No copies yet</td></tr></tbody></table>
</div>

<div class="refresh-note" id="refresh-note">Last refresh: &mdash;</div>
<div class="toast" id="toast"></div>

<script>
async function refresh() {
  try {
    const [sRes, fRes, tRes] = await Promise.all([fetch('/api/status'), fetch('/api/feed'), fetch('/api/trades')]);
    const status = await sRes.json();
    const feed = await fRes.json();
    const trades = await tRes.json();

    // Paper banner
    document.getElementById('paper-banner').style.display = status.paperMode ? 'block' : 'none';

    // Tracking status
    const dot = document.getElementById('track-dot');
    const txt = document.getElementById('track-text');
    const btn = document.getElementById('toggle-btn');
    if (status.tracking) {
      dot.className = 'dot on pulse'; txt.textContent = 'Tracking ' + status.whaleCount + ' whales (polling every 5s)';
      btn.textContent = 'Stop Tracking'; btn.className = 'btn danger';
    } else {
      dot.className = 'dot off'; txt.textContent = 'Tracking stopped';
      btn.textContent = 'Start Tracking'; btn.className = 'btn primary';
    }
    document.getElementById('feed-spinner').style.display = status.tracking ? 'inline-block' : 'none';

    // Cards
    document.getElementById('exposure').textContent = '$' + status.totalExposure.toFixed(2);
    document.getElementById('max-exp').textContent = '$' + status.maxExposure;
    document.getElementById('trade-size').textContent = '$' + status.copyTradeSize;
    document.getElementById('copy-count').textContent = status.positionCount;
    document.getElementById('whale-count').textContent = status.whaleCount;

    // Stats
    const st = status.stats || {};
    document.getElementById('win-loss').innerHTML = '<span class="green">' + (st.won||0) + '</span><span style="color:#484f58"> / </span><span class="red">' + (st.lost||0) + '</span>';
    document.getElementById('win-rate').textContent = (st.won + st.lost) > 0 ? ((st.winRate * 100).toFixed(0) + '%') : '—';
    const pnlEl = document.getElementById('total-pnl');
    pnlEl.textContent = (st.totalPnl >= 0 ? '+$' : '-$') + Math.abs(st.totalPnl||0).toFixed(2);
    pnlEl.style.color = (st.totalPnl||0) >= 0 ? '#3fb950' : '#f85149';

    const pct = Math.min(100, (status.totalExposure / status.maxExposure) * 100);
    const bar = document.getElementById('exp-bar');
    bar.style.width = pct + '%';
    bar.className = 'bar-fill' + (pct > 80 ? ' danger' : pct > 50 ? ' warn' : '');

    // Feed
    const fb = document.getElementById('feed-body');
    if (!feed.length) { fb.innerHTML = '<tr><td colspan="9" class="empty">Waiting for whale trades...</td></tr>'; }
    else {
      fb.innerHTML = feed.map(f => {
        const slip = f.mySlippage != null ? (f.mySlippage >= 0 ? '+' : '') + f.mySlippage.toFixed(4) : '';
        const slipCls = f.mySlippage > 0 ? 'slippage-pos' : 'slippage-neg';
        const statusBadge = '<span class="badge ' + f.copyStatus + '">' + f.copyStatus + '</span>';
        const copyBtn = f.copyStatus !== 'copied' ? '<button class="btn copy-btn" onclick="manualCopy(\\'' + esc(f.slug) + '\\',\\'' + esc(f.question) + '\\',\\'' + f.outcome + '\\',' + f.price + ',\\'' + esc(f.whaleName||'') + '\\',\\'' + esc(f.whaleAddress||'') + '\\')">Copy</button>' : '';
        return '<tr><td>' + shortTime(f.detectedAt || f.timestamp) + '</td>' +
          '<td class="whale-name">' + esc(f.whaleName||'') + '</td>' +
          '<td style="max-width:200px">' + esc(f.question||'') + '</td>' +
          '<td><span class="badge ' + (f.outcome||'').toLowerCase() + '">' + (f.outcome||'') + '</span></td>' +
          '<td>$' + (f.price||0).toFixed(4) + '</td><td>' + (f.size||'') + '</td>' +
          '<td>' + statusBadge + '</td>' +
          '<td class="' + slipCls + '">' + slip + '</td>' +
          '<td>' + copyBtn + '</td></tr>';
      }).join('');
    }

    // Copy trades (my positions with copytrade metadata)
    const copies = status.positions.filter(t => t.copiedFrom);
    const cb = document.getElementById('copies-body');
    if (!copies.length) { cb.innerHTML = '<tr><td colspan="10" class="empty">No copies yet</td></tr>'; }
    else {
      cb.innerHTML = copies.map(t => {
        const slip = t.slippage != null ? (t.slippage >= 0 ? '+' : '') + t.slippage.toFixed(4) : '';
        const slipCls = t.slippage > 0 ? 'slippage-pos' : 'slippage-neg';
        const resultBadge = t.status === 'won' ? '<span class="badge yes">WON</span>'
          : t.status === 'lost' ? '<span class="badge no">LOST</span>'
          : '<span class="badge pending">OPEN</span>';
        const pnl = t.pnl != null ? ((t.pnl >= 0 ? '+$' : '-$') + Math.abs(t.pnl).toFixed(2)) : '—';
        const pnlCls = (t.pnl||0) >= 0 ? 'color:#3fb950' : 'color:#f85149';
        return '<tr><td>' + shortTime(t.timestamp) + '</td>' +
          '<td style="max-width:200px">' + esc(t.market) + '</td>' +
          '<td><span class="badge ' + t.outcome.toLowerCase() + '">' + t.outcome + '</span></td>' +
          '<td>$' + (t.whalePrice||0).toFixed(4) + '</td>' +
          '<td>$' + t.price.toFixed(4) + '</td>' +
          '<td class="' + slipCls + '">' + slip + '</td>' +
          '<td>$' + t.cost.toFixed(2) + '</td>' +
          '<td>' + resultBadge + '</td>' +
          '<td style="font-weight:700;' + pnlCls + '">' + pnl + '</td>' +
          '<td class="whale-name">' + esc(t.copiedName||'') + '</td></tr>';
      }).join('');
    }

    document.getElementById('refresh-note').textContent = 'Last refresh: ' + new Date().toLocaleTimeString();
  } catch(e) { console.error('Refresh failed', e); }
}

async function loadWhales() {
  const res = await fetch('/api/whales');
  const whales = await res.json();
  const wb = document.getElementById('whales-body');
  document.getElementById('whale-note').textContent = '(' + whales.length + ')';
  if (!whales.length) { wb.innerHTML = '<tr><td colspan="8" class="empty">No whales tracked</td></tr>'; return; }
  wb.innerHTML = whales.map((w, i) =>
    '<tr><td>' + (i+1) + '</td><td class="whale-name">' + esc(w.name) + '</td>' +
    '<td class="mono">' + esc(w.address) + '</td>' +
    '<td style="color:#3fb950">$' + (w.pnl||0).toLocaleString() + '</td>' +
    '<td>' + ((w.winRate||0)*100).toFixed(0) + '%</td>' +
    '<td>$' + (w.volume||0).toLocaleString() + '</td>' +
    '<td>' + (w.tradesCopied||0) + '</td>' +
    '<td><button class="btn sm danger" onclick="removeWhale(\\'' + esc(w.address) + '\\')">Remove</button></td></tr>'
  ).join('');
}

async function refreshLeaderboard() {
  try {
    const res = await fetch('/api/refresh-leaderboard', { method: 'POST' });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error);
    toast('Loaded ' + data.count + ' whales from leaderboard', 'success');
    loadWhales();
    refresh();
  } catch(e) { toast(e.message, 'error'); }
}

async function toggle() {
  try {
    const res = await fetch('/api/toggle', { method: 'POST' });
    const data = await res.json();
    toast(data.running ? 'Tracking started!' : 'Tracking stopped', 'success');
    refresh();
  } catch(e) { toast(e.message, 'error'); }
}

async function removeWhale(addr) {
  await fetch('/api/track', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({address:addr, action:'remove'}) });
  loadWhales(); refresh();
}

async function manualCopy(slug, question, outcome, price, whaleName, whaleAddress) {
  try {
    const res = await fetch('/api/copy', { method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({slug, question, outcome, price, whaleName, whaleAddress}) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.reason || data.error || 'Copy failed');
    toast('Copied! Filled at $' + data.trade.price.toFixed(4), 'success');
    refresh();
  } catch(e) { toast(e.message, 'error'); }
}

function toast(msg, type) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.className = 'toast ' + type + ' show';
  setTimeout(() => { t.className = 'toast'; }, 3500);
}
function esc(s) { const d = document.createElement('div'); d.textContent = s||''; return d.innerHTML; }
function shortTime(ts) { if (!ts) return ''; return new Date(ts).toLocaleTimeString(); }

refresh(); loadWhales();
setInterval(refresh, 3000); // Poll dashboard every 3s for responsiveness
</script>
</body>
</html>`;

app.listen(PORT, () => { console.log("Dashboard running at http://localhost:" + PORT); });
