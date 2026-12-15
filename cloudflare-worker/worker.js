/**
 * Gold-Only Day Trader Bot — Cloudflare Worker (Telegram Webhook + 15m Cron)
 * Runs 24/7 on Cloudflare Edge: instant button replies (<1-2s) & scheduled alerts.
 */

const GOLD_SYMBOLS = [
  ["GC=F", "COMEX Gold Futures"],
  ["MGC=F", "Micro Gold Futures"],
  ["GLD", "SPDR Gold ETF"],
  ["IAU", "iShares Gold ETF"],
  ["GLDM", "SPDR Gold MiniShares"],
  ["SGOL", "abrdn Physical Gold"],
];

const SHORTCUT_KEYBOARD = {
  keyboard: [
    [{ text: "🪙 อัปเดตทองคำตอนนี้" }, { text: "💰 ราคาล่าสุด" }],
    [{ text: "🎯 หาจุดเข้า-ออก" }, { text: "📈 วิเคราะห์แนวโน้ม" }],
    [{ text: "📰 ข่าว Forex Factory" }],
  ],
  resize_keyboard: true,
};

const FF_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json";
const FF_MIRROR_URL = "https://raw.githubusercontent.com/premiumzint-alt/DeDay-Trade_gold/main/data/ff_calendar.json";
const XAU_SPOT_URL = "https://api.gold-api.com/price/XAU";
const FF_PRIORITY_RE = /\bcpi\b|non[- ]?farm|unemployment\s+rate/i;

async function fetchXauSpot() {
  const resp = await fetch(XAU_SPOT_URL, { headers: { "User-Agent": "Mozilla/5.0" } });
  if (!resp.ok) throw new Error(`XAU Spot HTTP ${resp.status}`);
  const d = await resp.json();
  return { sym: "XAU/USD", price: Number(d.price), updatedAt: d.updatedAtReadable || "" };
}

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function fmtUsd(n) {
  return "$" + Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function thNowStr() {
  const d = new Date(Date.now() + 7 * 3600 * 1000);
  const dd = String(d.getUTCDate()).padStart(2, "0");
  const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mi = String(d.getUTCMinutes()).padStart(2, "0");
  return `${dd}/${mm} ${hh}:${mi} น.`;
}

function thTimeOf(iso) {
  if (!iso) return "-";
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return "-";
  const d = new Date(ms + 7 * 3600 * 1000);
  const dd = String(d.getUTCDate()).padStart(2, "0");
  const mm = String(d.getUTCMonth() + 1).padStart(2, "0");
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mi = String(d.getUTCMinutes()).padStart(2, "0");
  return `${dd}/${mm} ${hh}:${mi}`;
}

async function fetchYahooChart(sym, range = "1d", interval = "5m") {
  const url = `https://query2.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?range=${range}&interval=${interval}`;
  const resp = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" } });
  if (!resp.ok) throw new Error(`Yahoo ${sym} HTTP ${resp.status}`);
  const doc = await resp.json();
  const res = doc?.chart?.result?.[0];
  if (!res) throw new Error(`Yahoo ${sym} empty`);
  const meta = res.meta || {};
  const q = res.indicators?.quote?.[0] || {};
  const opens = q.open || [], highs = q.high || [], lows = q.low || [], closes = q.close || [];
  const bars = [];
  for (let i = 0; i < closes.length; i++) {
    if (opens[i] != null && highs[i] != null && lows[i] != null && closes[i] != null) {
      bars.push({ o: +opens[i], h: +highs[i], l: +lows[i], c: +closes[i] });
    }
  }
  const price = meta.regularMarketPrice ?? (bars.length ? bars[bars.length - 1].c : null);
  const prev = meta.chartPreviousClose ?? meta.previousClose ?? null;
  const hi = bars.length ? Math.max(...bars.map((b) => b.h)) : null;
  const lo = bars.length ? Math.min(...bars.map((b) => b.l)) : null;
  const op = bars.length ? bars[0].o : null;
  return { sym, price, prev, hi, lo, op, bars };
}

async function fetchForexFactory() {
  const cache = caches.default;
  const cacheKey = new Request(FF_URL, { method: "GET" });
  const cached = await cache.match(cacheKey);
  if (cached) {
    return await cached.json();
  }

  let raw = null;
  let resp = await fetch(FF_URL, { headers: { "User-Agent": "Mozilla/5.0 (compatible; GoldBot/1.0)" } });
  if (resp.ok) {
    raw = await resp.json();
  } else {
    // Fallback to GitHub-synced Forex Factory mirror (never 429s from Cloudflare)
    resp = await fetch(FF_MIRROR_URL, { headers: { "User-Agent": "GoldBot/1.0" } });
    if (resp.ok) raw = await resp.json();
  }
  if (!raw) throw new Error(`ไม่สามารถดึงข่าว Forex Factory ได้ (HTTP ${resp.status})`);

  const events = [];
  for (const ev of raw) {
    if (!ev || ev.country !== "USD") continue;
    const title = String(ev.title || "").trim();
    const impact = String(ev.impact || "").trim();
    const priority = FF_PRIORITY_RE.test(title);
    if (!priority && impact !== "High") continue;
    events.push({
      title,
      impact,
      priority,
      date: String(ev.date || "").trim(),
      ms: ev.date ? Date.parse(ev.date) : NaN,
      forecast: String(ev.forecast || "").trim(),
      previous: String(ev.previous || "").trim(),
      actual: String(ev.actual || "").trim(),
    });
  }
  // Cache parsed USD events in Cloudflare Edge Cache for 10 minutes to avoid HTTP 429
  await cache.put(
    cacheKey,
    new Response(JSON.stringify(events), {
      headers: { "Content-Type": "application/json", "Cache-Control": "public, max-age=600" },
    })
  );
  return events;
}

function parseNum(s) {
  if (!s) return null;
  const m = String(s).replace(/,/g, "").match(/-?\d+(?:\.\d+)?/);
  return m ? parseFloat(m[0]) : null;
}

function describeIndicator(title) {
  const tl = title.toLowerCase();
  if (tl.includes("core cpi")) return "เงินเฟ้อพื้นฐาน (ตัดอาหารและพลังงานออก) เป็นตัวเลขหลักที่ Fed ใช้ตัดสินใจเรื่องดอกเบี้ย";
  if (tl.includes("cpi")) return "ดัชนีเงินเฟ้อผู้บริโภคทั่วไป ดูภาพรวมราคาสินค้าและค่าครองชีพในสหรัฐฯ";
  if (tl.includes("core ppi")) return "เงินเฟ้อภาคผู้ผลิตพื้นฐาน สะท้อนต้นทุนสินค้าก่อนส่งผ่านไปยังผู้บริโภค (ชี้นำ CPI)";
  if (tl.includes("ppi")) return "ดัชนีราคาผู้ผลิต สะท้อนแรงกดดันเงินเฟ้อจากฝั่งต้นทุนโรงงาน";
  if (tl.includes("non-farm") || tl.includes("nonfarm")) return "ตัวเลขการจ้างงานนอกภาคเกษตร (NFP) วัดความแข็งแกร่งตลาดแรงงานสหรัฐฯ";
  if (tl.includes("unemployment rate")) return "อัตราการว่างงานสหรัฐฯ ยิ่งสูงสะท้อนเศรษฐกิจชะลอตัว";
  if (tl.includes("retail sales")) return "ยอดค้าปลีกสหรัฐฯ สะท้อนกำลังซื้อผู้บริโภคและการเติบโตเศรษฐกิจ";
  if (tl.includes("fomc") || tl.includes("interest rate")) return "มติอัตราดอกเบี้ยและถ้อยแถลงของธนาคารกลางสหรัฐฯ (Fed)";
  return "ตัวเลขเศรษฐกิจสำคัญของสหรัฐฯ ที่ส่งผลโดยตรงต่อค่าเงินดอลลาร์และทองคำ";
}

function explainImpact(ev) {
  const tl = ev.title.toLowerCase();
  const act = parseNum(ev.actual), fc = parseNum(ev.forecast), pv = parseNum(ev.previous);
  const higherBullish = tl.includes("unemployment") || tl.includes("jobless");
  if (act !== null && fc !== null) {
    if (Math.abs(act - fc) < 1e-9) return "ออกตามคาด → ผันผวนตามแรงซื้อขายปกติ";
    const bullish = higherBullish ? act > fc : act < fc;
    return bullish ? "หนุนทองคำ 🟢 (USD อ่อนค่า)" : "กดดันทองคำ 🔴 (USD แข็งค่า)";
  }
  if (fc !== null && pv !== null) {
    if (Math.abs(fc - pv) < 1e-9) return "คาดทรงตัว → รอเทียบตัวเลขจริง";
    const expBull = higherBullish ? fc > pv : fc < pv;
    return expBull ? "คาดชะลอ → มีลุ้นหนุนทอง 🟢" : "คาดเร่งตัว → ระวังกดดันทอง 🔴";
  }
  return "ข่าวกล่องแดง → ระวังผันผวนแรงช่วงประกาศ";
}

function calcEma(values, period) {
  if (!values.length) return null;
  const k = 2 / (period + 1);
  let ema = values[0];
  for (let i = 1; i < values.length; i++) {
    ema = values[i] * k + ema * (1 - k);
  }
  return ema;
}

function thTitle(title) {
  const map = {
    "Core PPI m/m": "ดัชนีราคาผู้ผลิตพื้นฐาน (Core PPI รายเดือน)",
    "PPI m/m": "ดัชนีราคาผู้ผลิต (PPI รายเดือน)",
    "Core CPI m/m": "เงินเฟ้อพื้นฐาน (Core CPI รายเดือน)",
    "Core CPI y/y": "เงินเฟ้อพื้นฐาน (Core CPI รายปี)",
    "CPI m/m": "เงินเฟ้อผู้บริโภค (CPI รายเดือน)",
    "CPI y/y": "เงินเฟ้อผู้บริโภค (CPI รายปี)",
    "Non-Farm Employment Change": "การจ้างงานนอกภาคเกษตร (Non-Farm Payroll)",
    "Unemployment Rate": "อัตราการว่างงานสหรัฐฯ",
    "Core Retail Sales m/m": "ยอดค้าปลีกพื้นฐานสหรัฐฯ (รายเดือน)",
    "Retail Sales m/m": "ยอดค้าปลีกสหรัฐฯ (รายเดือน)",
    "Unemployment Claims": "ยอดผู้ขอรับสวัสดิการว่างงานสหรัฐฯ",
  };
  return map[title] || title;
}

async function translateToTh(text) {
  if (!text) return "";
  const cache = caches.default;
  const key = new Request(`https://tr-cache-v2.local/${encodeURIComponent(text)}`);
  const hit = await cache.match(key);
  if (hit) return await hit.text();
  let out = "";
  try {
    const url = `https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=th&dt=t&q=${encodeURIComponent(text)}`;
    const r = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" } });
    if (r.ok) {
      const data = await r.json();
      out = (data?.[0] || []).map((seg) => seg?.[0] || "").join("").trim();
    }
  } catch {}
  if (!out || out === text) {
    try {
      const mmUrl = `https://api.mymemory.translated.net/get?q=${encodeURIComponent(text)}&langpair=en|th`;
      const r2 = await fetch(mmUrl, { headers: { "User-Agent": "Mozilla/5.0" } });
      if (r2.ok) {
        const d2 = await r2.json();
        const t2 = String(d2?.responseData?.translatedText || "").trim();
        if (t2 && t2 !== text) out = t2;
      }
    } catch {}
  }
  const finalOut = out || text;
  if (finalOut !== text) {
    await cache.put(key, new Response(finalOut, { headers: { "Cache-Control": "public, max-age=86400" } }));
  }
  return finalOut;
}

function classifyTrend(last, fastMa, slowMa, rsi) {
  if (last > fastMa && (slowMa == null || fastMa >= slowMa) && (rsi == null || rsi >= 50)) {
    return "ขาขึ้น 📈🟢";
  }
  if (last < fastMa && (slowMa == null || fastMa <= slowMa) && (rsi == null || rsi < 50)) {
    return "ขาลง 📉🔴";
  }
  return "ไซด์เวย์ / พักตัว ↔️🟡";
}

async function fetchYahooGoldRss() {
  const url = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=GC=F,GLD&region=US&lang=en-US";
  const resp = await fetch(url, { headers: { "User-Agent": "Mozilla/5.0" } });
  if (!resp.ok) return [];
  const xml = await resp.text();
  const items = [];
  const itemRe = /<item>([\s\S]*?)<\/item>/gi;
  let m;
  while ((m = itemRe.exec(xml)) !== null) {
    const block = m[1];
    const title = (block.match(/<title>([\s\S]*?)<\/title>/i)?.[1] || "").replace(/<!\[CDATA\[|\]\]>/g, "").trim();
    const link = (block.match(/<link>([\s\S]*?)<\/link>/i)?.[1] || "").trim();
    const pub = (block.match(/<pubDate>([\s\S]*?)<\/pubDate>/i)?.[1] || "").trim();
    const ms = pub ? Date.parse(pub) : NaN;
    if (title) items.push({ title, link, pub, ms });
  }
  return items;
}

function wilderRsi(closes, period = 14) {
  if (closes.length <= period) return null;
  let gain = 0, loss = 0;
  for (let i = 1; i <= period; i++) {
    const d = closes[i] - closes[i - 1];
    if (d >= 0) gain += d; else loss -= d;
  }
  let avgG = gain / period, avgL = loss / period;
  for (let i = period + 1; i < closes.length; i++) {
    const d = closes[i] - closes[i - 1];
    avgG = (avgG * (period - 1) + (d > 0 ? d : 0)) / period;
    avgL = (avgL * (period - 1) + (d < 0 ? -d : 0)) / period;
  }
  if (avgL === 0) return 100;
  const rs = avgG / avgL;
  return 100 - 100 / (1 + rs);
}

async function buildPriceReply() {
  const [spot, ...list] = await Promise.all([
    fetchXauSpot().catch(() => null),
    ...GOLD_SYMBOLS.map(([s]) => fetchYahooChart(s, "1d", "5m").catch(() => null)),
  ]);
  const lines = [`<b>💰 ราคาทองคำล่าสุด (ละเอียด)</b>  <i>(${thNowStr()})</i>`];
  if (spot && spot.price) {
    lines.push(`\n• <b>XAU/USD</b> — Spot Gold (ตรงกับกราฟ TradingView/MT4/MT5)\n  ราคา: <b>${fmtUsd(spot.price)}</b>  <i>(${esc(spot.updatedAt || "real-time")})</i>`);
  }
  GOLD_SYMBOLS.forEach(([s, label], i) => {
    const q = list[i];
    if (!q || q.price == null) return;
    let chg = "";
    if (q.prev) {
      const diff = q.price - q.prev;
      const pct = 100 * (q.price / q.prev - 1);
      chg = `  ${diff >= 0 ? "🟢" : "🔴"} <b>${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%</b> (${diff >= 0 ? "+" : ""}${diff.toFixed(2)})`;
    }
    lines.push(`\n• <b>${esc(s)}</b> — ${esc(label)}\n  ราคา: <b>${fmtUsd(q.price)}</b>${chg}`);
    const ex = [];
    if (q.prev) ex.push(`ปิดก่อนหน้า: ${fmtUsd(q.prev)}`);
    if (q.op) ex.push(`เปิด: ${fmtUsd(q.op)}`);
    if (q.hi && q.lo) ex.push(`กรอบวัน: ${fmtUsd(q.lo)}–${fmtUsd(q.hi)}`);
    if (ex.length) lines.push("  " + ex.join(" | "));
  });
  return lines.join("\n");
}

async function buildPlanReply() {
  const [spot, gcf, gld] = await Promise.all([
    fetchXauSpot().catch(() => null),
    fetchYahooChart("GC=F", "5d", "5m").catch(() => null),
    fetchYahooChart("GLD", "5d", "5m").catch(() => null),
  ]);
  const lines = [`<b>🎯 แผนหาจุดเข้า-ออกทองคำ (Entry / SL / TP)</b>  <i>(${thNowStr()})</i>`];

  const items = [];
  if (spot && spot.price && gcf && gcf.bars.length && gcf.price) {
    const basis = spot.price - gcf.price;
    const spotBars = gcf.bars.map((b) => ({ o: b.o + basis, h: b.h + basis, l: b.l + basis, c: b.c + basis }));
    items.push(["XAU/USD (Spot ตรงกราฟ)", { price: spot.price, bars: spotBars }]);
  }
  items.push(["GC=F (Futures)", gcf]);
  items.push(["GLD (ETF)", gld]);

  for (const [sym, data] of items) {
    if (!data || !data.bars.length) {
      lines.push(`\n• <b>${sym}:</b> ยังไม่มีข้อมูลแท่งเทียน 5 นาที`);
      continue;
    }
    const recent = data.bars.slice(-36);
    const swingHi = Math.max(...recent.map((b) => b.h));
    const swingLo = Math.min(...recent.map((b) => b.l));
    const trs = [];
    for (let i = 1; i < recent.length; i++) {
      const b = recent[i], p = recent[i - 1];
      trs.push(Math.max(b.h - b.l, Math.abs(b.h - p.c), Math.abs(b.l - p.c)));
    }
    const atrSlice = trs.slice(-14);
    const atr = atrSlice.reduce((a, b) => a + b, 0) / Math.max(1, atrSlice.length);

    lines.push(`\n<b>━━ ${sym} (ปัจจุบัน ${fmtUsd(data.price)}) ━━</b>`);
    lines.push(`• กรอบสะสม 3 ชม. ล่าสุด: รับ <b>${fmtUsd(swingLo)}</b> | ต้าน <b>${fmtUsd(swingHi)}</b>`);

    const brkEntry = swingHi;
    const brkSl = Math.max(swingLo, brkEntry - Math.max(1.5 * atr, (swingHi - swingLo) * 0.5));
    const brkRisk = Math.max(0.01, brkEntry - brkSl);
    lines.push(
      `• <b>แผน 1 — Follow Buy (เมื่อแท่ง 5m ปิดเหนือต้าน):</b>\n` +
      `  <b>Entry:</b> ${fmtUsd(brkEntry)} | <b>SL:</b> ${fmtUsd(brkSl)}\n` +
      `  <b>TP1 (1R):</b> ${fmtUsd(brkEntry + brkRisk)} | <b>TP2 (2R):</b> ${fmtUsd(brkEntry + 2 * brkRisk)}`
    );

    const pbEntry = swingLo + 0.25 * atr;
    const pbSl = swingLo - 1.2 * atr;
    const pbRisk = Math.max(0.01, pbEntry - pbSl);
    lines.push(
      `• <b>แผน 2 — รอรับแนวรับ (Pullback Buy):</b>\n` +
      `  <b>Entry:</b> ${fmtUsd(pbEntry)} | <b>SL:</b> ${fmtUsd(pbSl)}\n` +
      `  <b>TP1 (1R):</b> ${fmtUsd(pbEntry + pbRisk)} | <b>TP2 (2R):</b> ${fmtUsd(pbEntry + 2 * pbRisk)}`
    );
  }
  lines.push("\n<i>หมายเหตุ: รอแท่งเทียน 5 นาทีปิดยืนยันก่อนเข้าทุกครั้ง และคุมความเสี่ยงไม่เกิน 1-2% ของพอร์ต</i>");
  return lines.join("\n");
}

async function buildTrendReply() {
  const [spot, gldDaily, gcf5m, gld5m] = await Promise.all([
    fetchXauSpot().catch(() => null),
    fetchYahooChart("GLD", "3mo", "1d").catch(() => null),
    fetchYahooChart("GC=F", "5d", "5m").catch(() => null),
    fetchYahooChart("GLD", "5d", "5m").catch(() => null),
  ]);

  let dayVerdict = "ไม่สามารถประเมินได้";
  let dayDetail = "• ไม่สามารถคำนวณกราฟ Day ได้";
  if (gldDaily && gldDaily.bars.length >= 22) {
    const closes = gldDaily.bars.map((b) => b.c);
    const last = closes[closes.length - 1];
    const prev = closes[closes.length - 2];
    const ma20 = closes.slice(-20).reduce((a, b) => a + b, 0) / 20;
    const prevMa20 = closes.slice(-21, -1).reduce((a, b) => a + b, 0) / 20;
    const high20 = Math.max(...closes.slice(-21, -1));
    const rsi = wilderRsi(closes, 14);
    dayVerdict = classifyTrend(last, ma20, null, rsi);
    const setups = [];
    if (last > high20) setups.push("ทะลุ High 20 วัน");
    if (prev <= prevMa20 && last > ma20) setups.push("กลับมายืนเหนือเส้น MA20");
    else if (last > ma20) setups.push("ยืนเหนือเส้น MA20");
    else setups.push("อยู่ใต้เส้น MA20");
    if (rsi !== null && rsi < 30) setups.push("Oversold");
    if (rsi !== null && rsi > 70) setups.push("Overbought");
    dayDetail =
      `• <b>GLD</b> (${fmtUsd(last)}): ${setups.join(", ")} | RSI <b>${rsi ? rsi.toFixed(1) : "-"}</b>\n` +
      `• <b>เส้น MA20:</b> ${fmtUsd(ma20)}`;
  }

  let shortVerdict = "ไม่มีข้อมูล 5 นาที";
  const shortLines = [];
  if (gcf5m && gcf5m.bars.length >= 50) {
    const c5 = gcf5m.bars.map((b) => b.c);
    const ema20 = calcEma(c5.slice(-60), 20);
    const ema50 = calcEma(c5.slice(-100), 50);
    const rsi5 = wilderRsi(c5.slice(-40), 14);
    shortVerdict = classifyTrend(c5[c5.length - 1], ema20, ema50, rsi5);
  }
  const basis = spot && spot.price && gcf5m && gcf5m.price ? spot.price - gcf5m.price : null;
  if (basis !== null && gcf5m && gcf5m.bars.length) {
    const rec = gcf5m.bars.slice(-36);
    const hi = Math.max(...rec.map((b) => b.h)) + basis;
    const lo = Math.min(...rec.map((b) => b.l)) + basis;
    shortLines.push(`• <b>XAU/USD (Spot)</b> (${fmtUsd(spot.price)}): รับ <b>${fmtUsd(lo)}</b> | ต้าน <b>${fmtUsd(hi)}</b>`);
  }
  for (const [sym, d] of [["GC=F", gcf5m], ["GLD", gld5m]]) {
    if (!d || !d.bars.length) continue;
    const rec = d.bars.slice(-36);
    const hi = Math.max(...rec.map((b) => b.h)), lo = Math.min(...rec.map((b) => b.l));
    shortLines.push(`• <b>${sym}</b> (${fmtUsd(d.price)}): รับ <b>${fmtUsd(lo)}</b> | ต้าน <b>${fmtUsd(hi)}</b>`);
  }

  return [
    `<b>📈 วิเคราะห์แนวโน้มทองคำ</b>  <i>(${thNowStr()})</i>`,
    `\n<b>🧭 สรุปทิศทาง:</b>\n• <b>ภาพรวม Day:</b> ${dayVerdict}\n• <b>ระยะสั้น (5 นาที):</b> ${shortVerdict}`,
    `\n<b>1) รายละเอียดกราฟ Day</b>\n${dayDetail}`,
    `\n<b>2) กรอบแนวรับ-แนวต้าน 3 ชม. ล่าสุด</b>\n${shortLines.join("\n") || "• ไม่มีข้อมูล"}`,
  ].join("\n");
}

async function buildNewsReply() {
  const events = await fetchForexFactory();
  const lines = [`<b>🚨 เกาะติดข่าวเศรษฐกิจสหรัฐฯ (Forex Factory)</b>  <i>(${thNowStr()})</i>`];
  if (!events.length) {
    lines.push("• สัปดาห์นี้ยังไม่มีข่าว USD กล่องแดง / CPI / NFP / Unemployment Rate");
    return lines.join("\n");
  }
  const upcoming = events.filter((e) => !e.actual);
  const released = events.filter((e) => e.actual);

  if (upcoming.length) {
    lines.push("\n<b>📌 ตัวเลขสำคัญที่ต้องจับตา (กำลังจะประกาศ)</b>");
    upcoming.slice(0, 5).forEach((ev, idx) => {
      const badge = ev.priority ? "🔴" : "🟠";
      lines.push(
        `${badge} <b>${idx + 1}. ${esc(thTitle(ev.title))}</b> (${thTimeOf(ev.date)} น.)\n` +
        `   คาดการณ์: <b>${esc(ev.forecast || "-")}</b> | ก่อนหน้า: ${esc(ev.previous || "-")}\n` +
        `   ↳ ${esc(describeIndicator(ev.title))}`
      );
    });
    lines.push(
      `\n<b>📊 ทิศทาง "ทองคำ" เมื่อตัวเลขประกาศ</b>\n` +
      `🔻 <b>ทองมีโอกาสปรับตัวลง (ดอลลาร์แข็งค่า):</b>\n` +
      `• หากตัวเลขเงินเฟ้อ / การจ้างงาน / ยอดค้าปลีก <b>สูงกว่าคาด</b>\n` +
      `• หรืออัตราว่างงาน <b>ต่ำกว่าคาด</b>\n` +
      `👉 <i>เหตุผล:</i> เศรษฐกิจและเงินเฟ้อยังร้อนแรง กดดันให้ Fed คงดอกเบี้ยสูงนานขึ้น\n\n` +
      `🔺 <b>ทองมีโอกาสดีดตัวขึ้น (ดอลลาร์อ่อนค่า):</b>\n` +
      `• หากตัวเลขเงินเฟ้อ / การจ้างงาน / ยอดค้าปลีก <b>ต่ำกว่าคาด</b>\n` +
      `• หรืออัตราว่างงาน <b>พุ่งสูงกว่าคาด</b>\n` +
      `👉 <i>เหตุผล:</i> เงินเฟ้อชะลอตัวและแรงงานเริ่มแผ่ว เปิดทางให้ Fed ลดดอกเบี้ยได้ง่ายขึ้น`
    );
  }
  if (released.length) {
    lines.push("\n<b>📊 สรุปตัวเลขจริงที่ประกาศแล้ว</b>");
    for (const ev of released.slice(-4)) {
      lines.push(
        `• <b>${esc(thTitle(ev.title))}</b> (${thTimeOf(ev.date)} น.)\n` +
        `  จริง: <b>${esc(ev.actual)}</b> | คาด: ${esc(ev.forecast || "-")} | เดิม: ${esc(ev.previous || "-")}\n` +
        `  💡 <i>สรุปผล:</i> ${esc(explainImpact(ev))}`
      );
    }
  }
  return lines.join("\n");
}

async function buildNowReply() {
  const [spot, gcf, gld, events] = await Promise.all([
    fetchXauSpot().catch(() => null),
    fetchYahooChart("GC=F", "1d", "5m").catch(() => null),
    fetchYahooChart("GLD", "1d", "5m").catch(() => null),
    fetchForexFactory().catch(() => []),
  ]);
  const lines = [`<b>🪙 สรุปตลาดทองคำตอนนี้</b>  <i>(${thNowStr()})</i>`, "\n<b>💰 ราคาล่าสุด</b>"];
  if (spot && spot.price) {
    lines.push(`• <b>XAU/USD (Spot):</b> <b>${fmtUsd(spot.price)}</b>`);
  }
  for (const [sym, q] of [["GC=F", gcf], ["GLD", gld]]) {
    if (!q || q.price == null) continue;
    const pct = q.prev ? 100 * (q.price / q.prev - 1) : 0;
    const icon = pct >= 0 ? "🟢" : "🔴";
    lines.push(`• <b>${sym}:</b> <b>${fmtUsd(q.price)}</b>  ${icon} <b>${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%</b>`);
  }
  const upcoming = events.filter((e) => !e.actual).slice(0, 3);
  if (upcoming.length) {
    lines.push("\n<b>📰 ข่าวสำคัญ Forex Factory ถัดไป</b>");
    for (const ev of upcoming) {
      const badge = ev.priority ? "🔴" : "🟠";
      const tTitle = thTitle(ev.title) !== ev.title ? thTitle(ev.title) : await translateToTh(ev.title);
      lines.push(`${badge} <b>${esc(tTitle)}</b> (${thTimeOf(ev.date)} น.) — คาด ${esc(ev.forecast || "-")}`);
    }
  }
  lines.push("\n<i>กดปุ่มด้านล่างเพื่อดูรายละเอียดเฉพาะด้านได้ทันทีครับ</i>");
  return lines.join("\n");
}

async function sendTelegram(env, chatId, text) {
  const url = `https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`;
  await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chat_id: chatId,
      text,
      parse_mode: "HTML",
      disable_web_page_preview: true,
      reply_markup: SHORTCUT_KEYBOARD,
    }),
  });
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("Gold Day-Trade Telegram Worker is running.", { status: 200 });
    }
    let update;
    try {
      update = await request.json();
    } catch {
      return new Response("Bad Request", { status: 400 });
    }
    const msg = update?.message;
    const chatId = String(msg?.chat?.id || "");
    const text = String(msg?.text || "").trim();
    if (!chatId || !text || (env.TELEGRAM_CHAT_ID && chatId !== String(env.TELEGRAM_CHAT_ID))) {
      return new Response("OK", { status: 200 });
    }

    const tl = text.toLowerCase();
    let reply = "";
    try {
      if (tl === "/start" || tl === "start") {
        reply =
          "🪙 <b>พร้อมใช้งานบน Cloudflare 24 ชม. แล้วครับ!</b>\n" +
          "กดปุ่มคำสั่งลัดด้านล่างได้เลย (ตอบทันทีแม้ปิดแอป):\n\n" +
          "• <b>🪙 อัปเดตทองคำตอนนี้</b> — สรุปรวม\n" +
          "• <b>💰 ราคาล่าสุด</b> — ราคาละเอียดทุกตัว\n" +
          "• <b>🎯 หาจุดเข้า-ออก</b> — แผน Entry / SL / TP 1R-2R\n" +
          "• <b>📈 วิเคราะห์แนวโน้ม</b> — กราฟ Day + แนวรับ/ต้าน\n" +
          "• <b>📰 ข่าว Forex Factory</b> — วิเคราะห์ข่าว 2 ฝั่ง";
      } else if (tl.startsWith("/now") || text.includes("อัปเดตทองคำ")) {
        reply = await buildNowReply();
      } else if (tl.startsWith("/price") || text.includes("ราคาล่าสุด")) {
        reply = await buildPriceReply();
      } else if (tl.startsWith("/plan") || tl.startsWith("/entry") || text.includes("หาจุดเข้า")) {
        reply = await buildPlanReply();
      } else if (tl.startsWith("/trend") || text.includes("วิเคราะห์แนวโน้ม")) {
        reply = await buildTrendReply();
      } else if (tl.startsWith("/news") || tl.includes("ข่าว forex")) {
        reply = await buildNewsReply();
      } else {
        reply = "กดเลือกปุ่มคำสั่งลัดด้านล่าง หรือพิมพ์ /now /price /plan /trend /news ได้เลยครับ";
      }
    } catch (err) {
      reply = `⚠️ เกิดข้อผิดพลาดชั่วคราว: ${esc(err.message)}`;
    }

    await sendTelegram(env, chatId, reply);
    return new Response("OK", { status: 200 });
  },

  async scheduled(event, env) {
    const chatId = env.TELEGRAM_CHAT_ID;
    if (!chatId || !env.TELEGRAM_BOT_TOKEN) return;

    const nowMs = Date.now();
    const cache = caches.default;
    const [events, gcf, gld, rssItems] = await Promise.all([
      fetchForexFactory().catch(() => []),
      fetchYahooChart("GC=F", "1d", "5m").catch(() => null),
      fetchYahooChart("GLD", "1d", "5m").catch(() => null),
      fetchYahooGoldRss().catch(() => []),
    ]);

    const alerts = [];
    for (const ev of events) {
      if (Number.isNaN(ev.ms)) continue;
      const diffMin = (ev.ms - nowMs) / 60000;
      const badge = ev.priority ? "🔴" : "🟠";
      if (diffMin > 0 && diffMin <= 16) {
        const key = new Request(`https://dedup.local/ff-pre/${encodeURIComponent(ev.date + ev.title)}`);
        if (!(await cache.match(key))) {
          await cache.put(key, new Response("1", { headers: { "Cache-Control": "public, max-age=3600" } }));
          alerts.push(
            `${badge} <b>เตือนข่าวในอีก ${Math.round(diffMin)} นาที:</b> ${esc(thTitle(ev.title))}\n` +
            `   คาดการณ์: ${esc(ev.forecast || "-")} | เดิม: ${esc(ev.previous || "-")}`
          );
        }
      } else if (ev.actual && diffMin <= 0 && diffMin >= -30) {
        const key = new Request(`https://dedup.local/ff-act/${encodeURIComponent(ev.date + ev.title + ev.actual)}`);
        if (!(await cache.match(key))) {
          await cache.put(key, new Response("1", { headers: { "Cache-Control": "public, max-age=86400" } }));
          alerts.push(
            `${badge} <b>ตัวเลขออกแล้ว:</b> ${esc(thTitle(ev.title))}\n` +
            `   จริง: <b>${esc(ev.actual)}</b> | คาด: ${esc(ev.forecast || "-")} | เดิม: ${esc(ev.previous || "-")}\n` +
            `   💡 ${esc(explainImpact(ev))}`
          );
        }
      }
    }

    // Notify automatically when new Gold news headlines are published (within last 20 mins, deduplicated)
    for (const it of rssItems) {
      if (Number.isNaN(it.ms)) continue;
      const ageMin = (nowMs - it.ms) / 60000;
      if (ageMin >= 0 && ageMin <= 20) {
        const key = new Request(`https://dedup.local/rss/${encodeURIComponent(it.title)}`);
        if (!(await cache.match(key))) {
          await cache.put(key, new Response("1", { headers: { "Cache-Control": "public, max-age=86400" } }));
          const thHead = await translateToTh(it.title);
          alerts.push(`🗞️ <b>ข่าวทองคำใหม่อัปเดต:</b> ${esc(thHead)}`);
        }
      }
    }

    for (const [sym, q] of [["GC=F", gcf], ["GLD", gld]]) {
      if (!q || !q.price || !q.prev) continue;
      const pct = 100 * (q.price / q.prev - 1);
      if (Math.abs(pct) >= 2.0) {
        alerts.push(`🚨 <b>${sym} เคลื่อนไหวแรง ${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%</b> — ปัจจุบัน ${fmtUsd(q.price)}`);
      }
    }
    if (alerts.length) {
      await sendTelegram(env, chatId, `<b>⚡ แจ้งเตือนทองคำอัตโนมัติ</b>  <i>(${thNowStr()})</i>\n\n` + alerts.join("\n\n"));
    }
  },
};
