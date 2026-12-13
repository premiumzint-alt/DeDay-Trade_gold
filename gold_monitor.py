#!/usr/bin/env python3
"""Gold-Only Market Monitor (Fast Parallel + Clean Thai HTML / Telegram Only):
Fetches Forex Factory USD calendar (CPI, Non-Farm Payroll, Unemployment Rate),
Yahoo Gold quotes & headlines, trader-scanner, and trader-entry in parallel,
formats a clean, mobile-friendly Thai HTML report, and sends to Telegram.
"""

import argparse
import concurrent.futures
import datetime
import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
ALERTS_PY = os.path.join(ROOT, "trader-alerts", "alerts.py")
SCAN_PY = os.path.join(ROOT, "trader-scanner", "scan.py")
ENTRY_PY = os.path.join(ROOT, "trader-entry", "entry.py")
NEWS_PY = os.path.join(ROOT, "trader-news", "news.py")
CONFIG_PATH = os.path.join(ROOT, "trader", "config.json")
STATE_PATH = os.path.join(ROOT, "trader", "state", "monitor_state.json")

SETUP_TH = {
    "breakout_20d": "ทะลุ High 20 วัน",
    "bull_flag": "Bull Flag (พักตัวรอเบรก)",
    "reclaim_ma20": "ยืนเหนือเส้น MA20",
    "oversold": "Oversold (RSI < 30)",
    "oversold_bounce": "ดีดกลับจาก Oversold",
}

SHORTCUT_KEYBOARD = {
    "keyboard": [
        [{"text": "🪙 อัปเดตทองคำตอนนี้"}, {"text": "💰 ราคาล่าสุด"}],
        [{"text": "🎯 หาจุดเข้า-ออก"}, {"text": "📈 วิเคราะห์แนวโน้ม"}],
        [{"text": "📰 ข่าว Forex Factory"}],
    ],
    "resize_keyboard": True,
}


def _load_news_mod():
    spec = importlib.util.spec_from_file_location("trader_news_mod", NEWS_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_telegram_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as fh:
                cfg = json.load(fh)
        except ValueError:
            cfg = {}
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or cfg.get("telegram_bot_token") or ""
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or cfg.get("telegram_chat_id") or ""
    return str(token).strip(), str(chat_id).strip()


def load_state():
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, encoding="utf-8") as fh:
                return json.load(fh)
        except ValueError:
            pass
    return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
        fh.write("\n")


def run_json(cmd):
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if p.returncode not in (0, 1) or not p.stdout.strip():
        return None, p.stderr.strip()
    try:
        return json.loads(p.stdout), p.stderr.strip()
    except ValueError:
        return None, p.stderr.strip()


def notify_telegram(text, with_keyboard=True):
    token, chat_id = load_telegram_config()
    if not token or not chat_id:
        print(f"[ยังไม่ได้ตั้งค่า Telegram]\n{text}", file=sys.stderr)
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if with_keyboard:
        body["reply_markup"] = SHORTCUT_KEYBOARD
    payload = json.dumps(body).encode("utf-8")
    for attempt in range(2):
        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json", "Connection": "close"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status == 200
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as e:
            if attempt == 0:
                time.sleep(1)
                continue
            print(f"[telegram error] {e}", file=sys.stderr)
            return False


def ensure_default_alerts():
    alerts_path = os.path.join(ROOT, "trader", "alerts.json")
    if os.path.exists(alerts_path):
        return
    subprocess.run([sys.executable, ALERTS_PY, "add", "--symbol", "GC=F", "--pct", "2"],
                   cwd=ROOT, check=False)
    subprocess.run([sys.executable, ALERTS_PY, "add", "--symbol", "GLD", "--pct", "2"],
                   cwd=ROOT, check=False)


def _num(s):
    if not s:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(s).replace(",", ""))
    return float(m.group(0)) if m else None


def _ff_th_time(time_utc_iso):
    if not time_utc_iso:
        return "-"
    dt = datetime.datetime.fromisoformat(time_utc_iso) + datetime.timedelta(hours=7)
    return dt.strftime("%d/%m %H:%M")


def explain_ff_impact(ev):
    title = ev.get("title", "")
    tl = title.lower()
    act, fc, pv = _num(ev.get("actual")), _num(ev.get("forecast")), _num(ev.get("previous"))
    higher_is_bullish = "unemployment" in tl or "jobless" in tl

    if act is not None and fc is not None:
        if abs(act - fc) < 1e-9:
            return "ออกตามคาด → ผันผวนตามตลาดปกติ"
        bullish = (act > fc) if higher_is_bullish else (act < fc)
        return "หนุนทองคำ 🟢 (USD อ่อน)" if bullish else "กดดันทองคำ 🔴 (USD แข็ง)"

    if fc is not None and pv is not None:
        if abs(fc - pv) < 1e-9:
            return "คาดทรงตัว → รอเทียบตัวเลขจริง"
        expect_bullish = (fc > pv) if higher_is_bullish else (fc < pv)
        return "คาดชะลอ → มีลุ้นหนุนทอง 🟢" if expect_bullish else "คาดเร่งตัว → ระวังกดดันทอง 🔴"

    return "ข่าวกล่องแดง → ระวังผันผวนแรงช่วงประกาศ"


def check_ff_events(ff_events, now_utc, state):
    seen_pre = set(state.get("ff_pre", []))
    seen_act = set(state.get("ff_actual", []))
    triggers = []
    for ev in ff_events:
        if not ev.get("time_utc"):
            continue
        ev_dt = datetime.datetime.fromisoformat(ev["time_utc"])
        diff_min = (ev_dt - now_utc).total_seconds() / 60.0
        eid = ev["id"]
        badge = "🔴" if ev.get("priority") else "🟠"
        note = html.escape(explain_ff_impact(ev))
        title = html.escape(ev["title"])
        t_th = _ff_th_time(ev["time_utc"])
        if 0 <= diff_min <= 30 and eid not in seen_pre:
            triggers.append(
                f"{badge} <b>อีก {int(round(diff_min))} นาที:</b> {title} ({t_th} น.)\n"
                f"   คาด: {html.escape(ev['forecast'] or '-')} | เดิม: {html.escape(ev['previous'] or '-')}\n"
                f"   ↳ {note}"
            )
            seen_pre.add(eid)
        if ev.get("actual") and eid not in seen_act:
            triggers.append(
                f"{badge} <b>ตัวเลขออกแล้ว:</b> {title} ({t_th} น.)\n"
                f"   จริง: <b>{html.escape(ev['actual'])}</b> | คาด: {html.escape(ev['forecast'] or '-')} | เดิม: {html.escape(ev['previous'] or '-')}\n"
                f"   ↳ {note}"
            )
            seen_act.add(eid)
    state["ff_pre"] = sorted(seen_pre)[-100:]
    state["ff_actual"] = sorted(seen_act)[-100:]
    return triggers


def format_quotes_th(quotes):
    lines = []
    for sym, label in (("GC=F", "Gold Futures"), ("GLD", "Gold ETF")):
        q = quotes.get(sym)
        if not q or q.get("price") is None:
            continue
        price = q["price"]
        prev = q.get("prev_close")
        chg_txt = ""
        if prev:
            pct = 100.0 * (price / prev - 1.0)
            icon = "🟢" if pct >= 0 else "🔴"
            chg_txt = f"  {icon} <b>{pct:+.2f}%</b>"
        lines.append(f"• <b>{sym}</b> ({label}): <b>${price:,.2f}</b>{chg_txt}")
    return lines or ["• ยังไม่มีข้อมูลราคา"]


def format_ff_summary_th(ff_events, now_utc):
    if not ff_events:
        return ["• สัปดาห์นี้ไม่มีข่าว USD กล่องแดง / CPI / NFP"]
    upcoming = [ev for ev in ff_events if ev.get("time_utc") and
                datetime.datetime.fromisoformat(ev["time_utc"]) >= now_utc - datetime.timedelta(hours=6)]
    show = upcoming[:4] if upcoming else ff_events[-4:]
    lines = []
    for ev in show:
        badge = "🔴" if ev.get("priority") else "🟠"
        t_th = _ff_th_time(ev.get("time_utc"))
        act = f" | จริง: <b>{html.escape(ev['actual'])}</b>" if ev.get("actual") else ""
        fc = html.escape(ev.get("forecast") or "-")
        pv = html.escape(ev.get("previous") or "-")
        title = html.escape(ev["title"])
        lines.append(
            f"{badge} <b>{title}</b> ({t_th} น.)\n"
            f"   คาด: {fc} | เดิม: {pv}{act}\n"
            f"   ↳ {html.escape(explain_ff_impact(ev))}"
        )
    return lines


def analyze_trend_th(quotes, scan_doc, e_gcf, e_gld, ff_events):
    lines = []
    hits = (scan_doc or {}).get("hits") or []
    gld_hit = next((h for h in hits if isinstance(h, dict) and h.get("symbol") == "GLD"), None)

    if gld_hit:
        setups = gld_hit.get("setups") or []
        rsi = gld_hit.get("rsi")
        setup_names = ", ".join(SETUP_TH.get(s, s) for s in setups)
        rsi_zone = "โซนกลาง (เริ่มฟื้น)"
        if isinstance(rsi, (int, float)):
            if rsi >= 70:
                rsi_zone = "Overbought (ระวังย่อ)"
            elif rsi <= 30:
                rsi_zone = "Oversold (ลุ้นดีด)"
            elif rsi >= 55:
                rsi_zone = "โมเมนตัมขาขึ้น"
        lines.append(f"• <b>กราฟ Day (GLD):</b> {html.escape(setup_names)} | RSI <b>{rsi:.1f}</b> ({rsi_zone})")
        if any(s in setups for s in ("reclaim_ma20", "breakout_20d", "bull_flag")):
            lines.append("• <b>มุมมอง:</b> แรงซื้อกลับมายืนเหนือเส้น MA20 มีลุ้นแกว่งขึ้นต่อหากไม่หลุดฐาน")
        elif "oversold" in setups:
            lines.append("• <b>มุมมอง:</b> ลงลึกเขต Oversold รอแท่งกลับตัวก่อนเข้า")
    else:
        lines.append("• <b>กราฟ Day:</b> แกว่งตัวในกรอบ ยังไม่เบรกชัด")

    for sym, edoc in (("GC=F", e_gcf), ("GLD", e_gld)):
        if not edoc:
            continue
        st = edoc.get("status")
        orr = edoc.get("opening_range") or {}
        if st == "triggered" and edoc.get("price"):
            lines.append(f"• <b>จุดเข้า ({sym}):</b> เบรกกรอบ OR แล้วที่ <b>${edoc['price']:,.2f}</b> 🟢")
        elif st == "waiting" and orr.get("high") and orr.get("low"):
            lines.append(f"• <b>กรอบจับตา ({sym}):</b> ต้าน ${orr['high']:,.2f} / รับ ${orr['low']:,.2f}")

    if ff_events:
        nxt = ff_events[0]
        lines.append(f"• <b>ระวังข่าว:</b> {html.escape(nxt['title'])} ({_ff_th_time(nxt.get('time_utc'))} น.)")
    return lines


def gather_all(need_scan=True, need_entry=True, need_ff=True, need_yahoo_news=True):
    """Fetch all required data in parallel for fast response."""
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {
            "quotes": ex.submit(run_json, [sys.executable, ALERTS_PY, "quote", "GC=F", "GLD", "--write", "--json"]),
            "alerts": ex.submit(run_json, [sys.executable, ALERTS_PY, "check", "--json"]),
        }
        if need_scan:
            futs["scan"] = ex.submit(run_json, [sys.executable, SCAN_PY, "daily", "--no-write", "--json"])
        if need_entry:
            futs["e_gcf"] = ex.submit(run_json, [sys.executable, ENTRY_PY, "check", "GC=F", "--json"])
            futs["e_gld"] = ex.submit(run_json, [sys.executable, ENTRY_PY, "check", "GLD", "--json"])
        if need_ff:
            futs["ff"] = ex.submit(lambda: _load_news_mod().fetch_forex_factory())
        if need_yahoo_news:
            futs["y_news"] = ex.submit(run_json, [sys.executable, NEWS_PY, "--tickers", "GC=F", "GLD", "--hours", "24", "--no-sec", "--json"])

        for k, f in futs.items():
            try:
                results[k] = f.result(timeout=20)
            except Exception as e:
                results[k] = (None, str(e)) if k != "ff" else []
    return results


def main():
    ap = argparse.ArgumentParser(description="Gold-Only Monitor (Fast Thai HTML / Telegram Only)")
    ap.add_argument("--summary", action="store_true", help="ส่งรายงานผลสกิลภาษาไทยเข้า Telegram ทันที")
    args = ap.parse_args()

    ensure_default_alerts()
    state = load_state()
    now_utc = datetime.datetime.now(datetime.timezone.utc)

    res = gather_all()
    quotes = (res["quotes"][0] or {}).get("quotes", {})
    rings = (res["alerts"][0] or {}).get("rings", [])
    s_doc = res["scan"][0]
    e_gcf = res["e_gcf"][0]
    e_gld = res["e_gld"][0]
    ff_events = res["ff"] if isinstance(res["ff"], list) else []
    yahoo_items = (res["y_news"][0] or {}).get("items", [])

    ff_triggers = check_ff_events(ff_events, now_utc, state)
    now_th = (now_utc + datetime.timedelta(hours=7)).strftime("%d/%m %H:%M น.")

    sections = [f"🪙 <b>รายงานทองคำ</b>  <i>({now_th})</i>"]
    sections.append("<b>💰 ราคาล่าสุด</b>\n" + "\n".join(format_quotes_th(quotes)))

    if rings:
        ring_lines = [f"• 🚨 <b>{html.escape(r.get('symbol', 'GOLD'))}</b>: {html.escape(r.get('message', 'ถึงจุดแจ้งเตือน'))}" for r in rings]
        sections.append("<b>🔔 แจ้งเตือนราคาทำงาน</b>\n" + "\n".join(ring_lines))

    if ff_triggers:
        sections.append("<b>⚡ แจ้งเตือนข่าว Forex Factory</b>\n" + "\n".join(ff_triggers))

    sections.append("<b>📈 วิเคราะห์แนวโน้ม</b>\n" + "\n".join(analyze_trend_th(quotes, s_doc, e_gcf, e_gld, ff_events)))
    sections.append("<b>📰 ข่าว Forex Factory (USD / ทองคำ)</b>\n" + "\n".join(format_ff_summary_th(ff_events, now_utc)))

    if yahoo_items:
        y_lines = [f"• {html.escape(it.get('title', ''))}" for it in yahoo_items[:2]]
        sections.append("<b>🗞️ พาดหัวข่าวทองคำ</b>\n" + "\n".join(y_lines))

    full_msg = "\n\n".join(sections)

    entry_sig = f"{(e_gcf or {}).get('status')}:{(e_gld or {}).get('status')}"
    should_send = args.summary or bool(rings) or bool(ff_triggers) or (entry_sig != state.get("entry_sig"))
    sent = False
    if should_send:
        sent = notify_telegram(full_msg)
        state["entry_sig"] = entry_sig
    save_state(state)

    print(json.dumps({
        "channel": "telegram_only",
        "sent": sent,
        "alerts_triggered": len(rings),
        "ff_events_loaded": len(ff_events),
        "ff_triggers": len(ff_triggers),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
