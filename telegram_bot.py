#!/usr/bin/env python3
"""Telegram Shortcut Bot for Gold-Only Skill:
- Dedicated Thai shortcut buttons & commands (/now, /price, /plan, /trend, /news)
- ST+ style Forex Factory news breakdown (two-sided Gold impact + reasoning)
- Entry/Exit planner using live Yahoo 5m bars (works 24/7 for GC=F & GLD)
"""

import concurrent.futures
import datetime
import html
import json
import os
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

import gold_monitor as gm  # noqa: E402

COMMANDS = [
    {"command": "now", "description": "สรุปรวมทองคำตอนนี้ (ราคา + แนวโน้ม + ข่าว)"},
    {"command": "price", "description": "ราคาทองคำละเอียด (GC=F, MGC=F, GLD, IAU, GLDM, SGOL)"},
    {"command": "plan", "description": "หาจุดเข้า-ออก (Entry / Stop Loss / Take Profit)"},
    {"command": "trend", "description": "วิเคราะห์แนวโน้มเชิงเทคนิคละเอียด"},
    {"command": "news", "description": "สรุปข่าว Forex Factory สไตล์วิเคราะห์ 2 ฝั่ง"},
]


def tg_call(token, method, data=None, timeout=40):
    url = f"https://api.telegram.org/bot{token}/{method}"
    for attempt in range(2):
        if data is not None:
            payload = json.dumps(data).encode("utf-8")
            req = urllib.request.Request(
                url, data=payload,
                headers={"Content-Type": "application/json", "Connection": "close"},
            )
        else:
            req = urllib.request.Request(url, headers={"Connection": "close"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, OSError):
            if attempt == 0:
                time.sleep(1)
                continue
            raise


def send_typing(token, chat_id):
    try:
        tg_call(token, "sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=5)
    except Exception:
        pass


def _fetch_5d_5m(sym):
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=5m"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Connection": "close"})
    with urllib.request.urlopen(req, timeout=15) as r:
        doc = json.loads(r.read().decode("utf-8"))
    res = doc["chart"]["result"][0]
    meta = res["meta"]
    q = res["indicators"]["quote"][0]
    bars = []
    for o, h, l, c in zip(q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", [])):
        if None not in (o, h, l, c):
            bars.append((float(o), float(h), float(l), float(c)))
    return float(meta.get("regularMarketPrice") or (bars[-1][3] if bars else 0)), bars


def build_price_reply():
    syms = ["GC=F", "MGC=F", "GLD", "IAU", "GLDM", "SGOL"]
    q_doc, _ = gm.run_json([sys.executable, gm.ALERTS_PY, "quote", *syms, "--write", "--json"])
    quotes = (q_doc or {}).get("quotes", {})
    now_th = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)).strftime("%d/%m %H:%M น.")

    lines = [f"<b>💰 ราคาทองคำล่าสุด (ละเอียด)</b>  <i>({now_th})</i>"]
    labels = {
        "GC=F": "COMEX Gold Futures",
        "MGC=F": "Micro Gold Futures",
        "GLD": "SPDR Gold ETF",
        "IAU": "iShares Gold ETF",
        "GLDM": "SPDR Gold MiniShares",
        "SGOL": "abrdn Physical Gold",
    }
    for s in syms:
        q = quotes.get(s)
        if not q or q.get("price") is None:
            continue
        p = q["price"]
        prev = q.get("prev_close")
        hi, lo, op = q.get("high"), q.get("low"), q.get("open")
        chg_str = ""
        if prev:
            diff = p - prev
            pct = 100.0 * (p / prev - 1.0)
            icon = "🟢" if diff >= 0 else "🔴"
            chg_str = f"  {icon} <b>{pct:+.2f}%</b> ({diff:+.2f})"
        lines.append(f"\n• <b>{s}</b> — {labels[s]}\n  ราคา: <b>${p:,.2f}</b>{chg_str}")
        extras = []
        if prev:
            extras.append(f"ปิดก่อนหน้า: ${prev:,.2f}")
        if op:
            extras.append(f"เปิด: ${op:,.2f}")
        if hi and lo:
            extras.append(f"กรอบวัน: ${lo:,.2f}–${hi:,.2f}")
        if extras:
            lines.append("  " + " | ".join(extras))
    return "\n".join(lines)


def build_entry_exit_reply():
    """Find concrete Entry, Stop Loss, and Take Profit (1R / 2R) for GC=F and GLD."""
    now_th = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)).strftime("%d/%m %H:%M น.")
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        f_gcf = ex.submit(_fetch_5d_5m, "GC=F")
        f_gld = ex.submit(_fetch_5d_5m, "GLD")
        f_egcf = ex.submit(gm.run_json, [sys.executable, gm.ENTRY_PY, "check", "GC=F", "--json"])
        f_egld = ex.submit(gm.run_json, [sys.executable, gm.ENTRY_PY, "check", "GLD", "--json"])
        p_gcf, bars_gcf = f_gcf.result(timeout=20)
        p_gld, bars_gld = f_gld.result(timeout=20)
        e_gcf, _ = f_egcf.result(timeout=20)
        e_gld, _ = f_egld.result(timeout=20)

    lines = [f"<b>🎯 แผนหาจุดเข้า-ออกทองคำ (Entry / SL / TP)</b>  <i>({now_th})</i>"]

    for sym, price, bars, edoc in (("GC=F", p_gcf, bars_gcf, e_gcf), ("GLD", p_gld, bars_gld, e_gld)):
        if not bars:
            lines.append(f"\n• <b>{sym}:</b> ยังไม่มีข้อมูลแท่งเทียน 5 นาที")
            continue
        recent = bars[-36:]  # last ~3 hours of 5m bars
        swing_hi = max(b[1] for b in recent)
        swing_lo = min(b[2] for b in recent)
        trs = [max(b[1] - b[2], abs(b[1] - prev[3]), abs(b[2] - prev[3]))
               for prev, b in zip(recent[:-1], recent[1:])]
        atr = sum(trs[-14:]) / max(1, len(trs[-14:]))

        lines.append(f"\n<b>━━ {sym} (ปัจจุบัน ${price:,.2f}) ━━</b>")
        lines.append(f"• กรอบสะสม 3 ชม. ล่าสุด: รับ <b>${swing_lo:,.2f}</b> | ต้าน <b>${swing_hi:,.2f}</b>")

        # If trader-entry ORB already triggered, show exact ORB plan
        if edoc and edoc.get("status") == "triggered" and edoc.get("price"):
            ent = float(edoc["price"])
            orr = edoc.get("opening_range") or {}
            sl = (orr.get("high") + orr.get("low")) / 2.0 if orr.get("high") and orr.get("low") else ent - 1.5 * atr
            risk = max(0.01, ent - sl)
            lines.append(
                f"• 🟢 <b>สัญญาณ ORB Triggered!</b>\n"
                f"  <b>Buy Entry:</b> ${ent:,.2f}\n"
                f"  <b>Stop Loss:</b> ${sl:,.2f} (เสี่ยง ${risk:,.2f})\n"
                f"  <b>TP1 (1R):</b> ${ent + risk:,.2f} | <b>TP2 (2R):</b> ${ent + 2*risk:,.2f}"
            )
            continue

        # Scenario A: Breakout Buy above swing_hi
        brk_entry = swing_hi
        brk_sl = max(swing_lo, brk_entry - max(1.5 * atr, (swing_hi - swing_lo) * 0.5))
        brk_risk = max(0.01, brk_entry - brk_sl)
        lines.append(
            f"• <b>แผน 1 — Follow Buy (เมื่อแท่ง 5m ปิดเหนือต้าน):</b>\n"
            f"  <b>Entry:</b> ${brk_entry:,.2f} | <b>SL:</b> ${brk_sl:,.2f}\n"
            f"  <b>TP1 (1R):</b> ${brk_entry + brk_risk:,.2f} | <b>TP2 (2R):</b> ${brk_entry + 2*brk_risk:,.2f}"
        )

        # Scenario B: Pullback Buy near swing_lo
        pb_entry = swing_lo + 0.25 * atr
        pb_sl = swing_lo - 1.2 * atr
        pb_risk = max(0.01, pb_entry - pb_sl)
        lines.append(
            f"• <b>แผน 2 — รอรับแนวรับ (Pullback Buy):</b>\n"
            f"  <b>Entry:</b> ${pb_entry:,.2f} | <b>SL:</b> ${pb_sl:,.2f}\n"
            f"  <b>TP1 (1R):</b> ${pb_entry + pb_risk:,.2f} | <b>TP2 (2R):</b> ${pb_entry + 2*pb_risk:,.2f}"
        )

    lines.append("\n<i>หมายเหตุ: รอแท่งเทียน 5 นาทีปิดยืนยันก่อนเข้าทุกครั้ง และคุมความเสี่ยงไม่เกิน 1-2% ของพอร์ต</i>")
    return "\n".join(lines)


def _describe_indicator(title):
    tl = title.lower()
    if "core cpi" in tl:
        return "เงินเฟ้อพื้นฐาน (ตัดอาหารและพลังงานออก) เป็นตัวเลขหลักที่ Fed ใช้ตัดสินใจเรื่องดอกเบี้ย"
    if "cpi" in tl:
        return "ดัชนีเงินเฟ้อผู้บริโภคทั่วไป ดูภาพรวมราคาสินค้าและค่าครองชีพในสหรัฐฯ"
    if "core ppi" in tl:
        return "เงินเฟ้อภาคผู้ผลิตพื้นฐาน สะท้อนต้นทุนสินค้าก่อนส่งผ่านไปยังผู้บริโภค (ชี้นำ CPI)"
    if "ppi" in tl:
        return "ดัชนีราคาผู้ผลิต สะท้อนแรงกดดันเงินเฟ้อจากฝั่งต้นทุนโรงงาน"
    if "non-farm" in tl or "nonfarm" in tl:
        return "ตัวเลขการจ้างงานนอกภาคเกษตร (NFP) วัดความแข็งแกร่งตลาดแรงงานสหรัฐฯ"
    if "unemployment rate" in tl:
        return "อัตราการว่างงานสหรัฐฯ ยิ่งสูงสะท้อนเศรษฐกิจชะลอตัว"
    if "retail sales" in tl:
        return "ยอดค้าปลีกสหรัฐฯ สะท้อนกำลังซื้อผู้บริโภคและการเติบโตเศรษฐกิจ"
    if "fomc" in tl or "interest rate" in tl:
        return "มติอัตราดอกเบี้ยและถ้อยแถลงของธนาคารกลางสหรัฐฯ (Fed)"
    return "ตัวเลขเศรษฐกิจสำคัญของสหรัฐฯ ที่ส่งผลโดยตรงต่อค่าเงินดอลลาร์และทองคำ"


def build_news_reply():
    """ST+ Community style news breakdown from Forex Factory."""
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_th = (now_utc + datetime.timedelta(hours=7)).strftime("%d/%m %H:%M น.")

    ff_events = gm._load_news_mod().fetch_forex_factory()
    if not ff_events:
        return f"<b>🚨 ข่าวเศรษฐกิจสหรัฐฯ (Forex Factory)</b>  <i>({now_th})</i>\n• สัปดาห์นี้ยังไม่มีข่าว USD กล่องแดง / CPI / NFP / Unemployment Rate"

    released = [ev for ev in ff_events if ev.get("actual")]
    upcoming = [ev for ev in ff_events if not ev.get("actual")]

    lines = [f"<b>🚨 เกาะติดข่าวเศรษฐกิจสหรัฐฯ (Forex Factory)</b>  <i>({now_th})</i>"]

    if upcoming:
        lines.append("\n<b>📌 ตัวเลขสำคัญที่ต้องจับตา (กำลังจะประกาศ)</b>")
        for i, ev in enumerate(upcoming[:5], 1):
            t_th = gm._ff_th_time(ev.get("time_utc"))
            fc = html.escape(ev.get("forecast") or "-")
            pv = html.escape(ev.get("previous") or "-")
            desc = html.escape(_describe_indicator(ev["title"]))
            badge = "🔴" if ev.get("priority") else "🟠"
            lines.append(
                f"{badge} <b>{i}. {html.escape(ev['title'])}</b> ({t_th} น.)\n"
                f"   คาดการณ์: <b>{fc}</b> | ก่อนหน้า: {pv}\n"
                f"   ↳ {desc}"
            )

        # Two-sided Gold impact guide (exact ST+ style)
        lines.append(
            "\n<b>📊 ทิศทาง \"ทองคำ\" เมื่อตัวเลขประกาศ</b>\n"
            "🔻 <b>ทองมีโอกาสปรับตัวลง (ดอลลาร์แข็งค่า):</b>\n"
            "• หากตัวเลขเงินเฟ้อ / การจ้างงาน / ยอดค้าปลีก <b>สูงกว่าคาด</b>\n"
            "• หรืออัตราว่างงาน <b>ต่ำกว่าคาด</b>\n"
            "👉 <i>เหตุผล:</i> เศรษฐกิจและเงินเฟ้อยังร้อนแรง กดดันให้ Fed คงดอกเบี้ยสูงนานขึ้น\n\n"
            "🔺 <b>ทองมีโอกาสดีดตัวขึ้น (ดอลลาร์อ่อนค่า):</b>\n"
            "• หากตัวเลขเงินเฟ้อ / การจ้างงาน / ยอดค้าปลีก <b>ต่ำกว่าคาด</b>\n"
            "• หรืออัตราว่างงาน <b>พุ่งสูงกว่าคาด</b>\n"
            "👉 <i>เหตุผล:</i> เงินเฟ้อชะลอตัวและแรงงานเริ่มแผ่ว เปิดทางให้ Fed ลดดอกเบี้ยได้ง่ายขึ้น"
        )

    if released:
        lines.append("\n<b>📊 สรุปตัวเลขจริงที่ประกาศแล้ว</b>")
        for ev in released[-4:]:
            t_th = gm._ff_th_time(ev.get("time_utc"))
            act = html.escape(ev.get("actual") or "-")
            fc = html.escape(ev.get("forecast") or "-")
            pv = html.escape(ev.get("previous") or "-")
            impact = html.escape(gm.explain_ff_impact(ev))
            lines.append(
                f"• <b>{html.escape(ev['title'])}</b> ({t_th} น.)\n"
                f"  จริง: <b>{act}</b> | คาด: {fc} | เดิม: {pv}\n"
                f"  💡 <i>สรุปผล:</i> {impact}"
            )

    return "\n".join(lines)


def build_trend_reply():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_th = (now_utc + datetime.timedelta(hours=7)).strftime("%d/%m %H:%M น.")

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        f_scan = ex.submit(gm.run_json, [sys.executable, gm.SCAN_PY, "daily", "--no-write", "--json"])
        f_egcf = ex.submit(gm.run_json, [sys.executable, gm.ENTRY_PY, "check", "GC=F", "--json"])
        f_egld = ex.submit(gm.run_json, [sys.executable, gm.ENTRY_PY, "check", "GLD", "--json"])
        s_doc, _ = f_scan.result(timeout=20)
        e_gcf, _ = f_egcf.result(timeout=20)
        e_gld, _ = f_egld.result(timeout=20)

    lines = [f"<b>📈 วิเคราะห์แนวโน้มทองคำ (เชิงเทคนิค)</b>  <i>({now_th})</i>"]
    hits = (s_doc or {}).get("hits") or []
    lines.append("\n<b>1) ภาพรวมกราฟ Day (trader-scanner)</b>")
    if not hits:
        lines.append("• ยังไม่มี Gold ETF/Futures เข้าเงื่อนไข Breakout หรือ Reclaim")
    else:
        for h in hits:
            sym = h.get("symbol", "?")
            price = h.get("price")
            rsi = h.get("rsi")
            setups = ", ".join(gm.SETUP_TH.get(s, s) for s in (h.get("setups") or []))
            rsi_txt = f"RSI {rsi:.1f}" if isinstance(rsi, (int, float)) else ""
            p_txt = f"${price:,.2f}" if isinstance(price, (int, float)) else ""
            lines.append(f"• <b>{sym}</b> ({p_txt}): {html.escape(setups)} | {rsi_txt}")

        gld_hit = next((h for h in hits if h.get("symbol") == "GLD"), None)
        if gld_hit:
            rsi = gld_hit.get("rsi") or 50
            if rsi >= 70:
                lines.append("  ↳ <i>สรุปโมเมนตัม:</i> เข้าเขต Overbought ระวังแรงขายทำกำไรระยะสั้น")
            elif rsi <= 30:
                lines.append("  ↳ <i>สรุปโมเมนตัม:</i> เข้าเขต Oversold มีโอกาสดีดกลับทางเทคนิค")
            else:
                lines.append("  ↳ <i>สรุปโมเมนตัม:</i> กลับมายืนเหนือเส้น MA20 ได้และ RSI อยู่โซนกลาง มีพื้นที่ขึ้นต่อ")

    lines.append("\n<b>2) สถานะจังหวะระหว่างวัน ORB (trader-entry)</b>")
    for sym, edoc in (("GC=F", e_gcf), ("GLD", e_gld)):
        if not edoc:
            lines.append(f"• <b>{sym}:</b> ไม่สามารถดึงข้อมูลระหว่างวันได้")
            continue
        st = edoc.get("status", "unknown")
        orr = edoc.get("opening_range") or {}
        hi, lo = orr.get("high"), orr.get("low")
        if st == "triggered" and edoc.get("price"):
            lines.append(f"• <b>{sym}:</b> 🟢 เข้าเงื่อนไข ORB ที่ <b>${edoc['price']:,.2f}</b> ({edoc.get('time', '')} NY)")
        elif st == "waiting" and hi and lo:
            lines.append(f"• <b>{sym}:</b> ⏳ รอเบรกกรอบ OR | ต้าน <b>${hi:,.2f}</b> / รับ <b>${lo:,.2f}</b>")
        elif st == "no-data":
            lines.append(f"• <b>{sym}:</b> ตลาดปิด / ยังไม่มีแท่งเทียน 5 นาทีของวันนี้")
        else:
            lines.append(f"• <b>{sym}:</b> {html.escape(st)}")
    return "\n".join(lines)


def handle_text(token, chat_id, text):
    t = (text or "").strip()
    tl = t.lower()
    if tl in ("/start", "start"):
        return (
            "🪙 <b>พร้อมใช้งานแล้วครับ!</b>\n"
            "กดปุ่มคำสั่งลัดด้านล่างได้เลย:\n\n"
            "• <b>🪙 อัปเดตทองคำตอนนี้</b> — สรุปรวมครบทุกส่วน\n"
            "• <b>💰 ราคาล่าสุด</b> — ราคาทองคำละเอียดทุกตัว\n"
            "• <b>🎯 หาจุดเข้า-ออก</b> — แผน Entry / SL / TP 1R-2R\n"
            "• <b>📈 วิเคราะห์แนวโน้ม</b> — กราฟ Day + สถานะ ORB\n"
            "• <b>📰 ข่าว Forex Factory</b> — วิเคราะห์ข่าว 2 ฝั่งแบบละเอียด"
        )
    send_typing(token, chat_id)
    if tl.startswith("/now") or "อัปเดตทองคำ" in t:
        gm.run_json([sys.executable, os.path.join(ROOT, "gold_monitor.py"), "--summary"])
        return None
    if tl.startswith("/price") or "ราคาล่าสุด" in t:
        return build_price_reply()
    if tl.startswith("/plan") or tl.startswith("/entry") or "หาจุดเข้า" in t:
        return build_entry_exit_reply()
    if tl.startswith("/news") or "ข่าว forex" in tl:
        return build_news_reply()
    if tl.startswith("/trend") or "วิเคราะห์แนวโน้ม" in tl:
        return build_trend_reply()
    return "กดเลือกปุ่มคำสั่งลัดด้านล่าง หรือพิมพ์ /now /price /plan /trend /news ได้เลยครับ"


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Telegram Shortcut Bot")
    ap.add_argument("--once", action="store_true", help="Process pending updates once and exit (for GitHub Actions)")
    args = ap.parse_args()

    token, allowed_chat_id = gm.load_telegram_config()
    if not token or not allowed_chat_id:
        print("telegram_bot.py: missing telegram_bot_token or telegram_chat_id", file=sys.stderr)
        return 1

    if not args.once:
        try:
            tg_call(token, "setMyCommands", {"commands": COMMANDS}, timeout=15)
        except Exception as e:
            print(f"setMyCommands warning: {e}", file=sys.stderr)
        # Refresh keyboard on user's screen
        gm.notify_telegram(handle_text(token, allowed_chat_id, "/start"))

    offset = None
    while True:
        try:
            params = {"timeout": 0 if args.once else 30, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            res = tg_call(token, "getUpdates", params, timeout=40)
            for upd in res.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or {}
                chat_id = str((msg.get("chat") or {}).get("id") or "")
                if chat_id != allowed_chat_id:
                    continue
                text = msg.get("text") or ""
                if not text:
                    continue
                reply = handle_text(token, chat_id, text)
                if reply:
                    gm.notify_telegram(reply)
            if args.once:
                if offset is not None:
                    tg_call(token, "getUpdates", {"offset": offset, "timeout": 0}, timeout=15)
                break
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(f"poll error: {e}", file=sys.stderr)
            if args.once:
                break
            time.sleep(3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
