import tempfile
import unittest
from _load import load

scan = load("trader-scanner", "scan")
news = load("trader-news", "news")
entry = load("trader-entry", "entry")
exit_mod = load("trader-exit", "exit")
tm = load("trader-timemachine", "timemachine")
size = load("trader-budget", "size")
risk = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")
alerts = load("trader-alerts", "alerts")


class TestGoldOnly(unittest.TestCase):
    def test_universe_is_gold_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = f"{tmp}/universe.txt"
            rc = scan.main(["universe", "--out", out])
            self.assertEqual(rc, 0)
            with open(out, encoding="utf-8") as fh:
                lines = [ln.strip().split("|")[0] for ln in fh if ln.strip()]
            self.assertIn("GC=F", lines)
            self.assertIn("GLD", lines)
            self.assertNotIn("TSLA", lines)
            self.assertTrue(all(s in scan.GOLD_SYMBOLS for s in lines))

    def test_scanner_rejects_non_gold(self):
        with self.assertRaises(scan.ScanError):
            scan.validate_gold_symbols(["TSLA"])
        self.assertEqual(scan.validate_gold_symbols(["GC=F", "GLD"]), ["GC=F", "GLD"])

    def test_entry_rejects_non_gold_and_accepts_gold(self):
        with self.assertRaises(entry.EntryError):
            entry.validate_gold_symbol("TSLA")
        self.assertEqual(entry.validate_gold_symbol("gc=f"), "GC=F")
        self.assertEqual(entry.validate_gold_symbol("GLD"), "GLD")

    def test_timemachine_rejects_non_gold_and_accepts_gcf(self):
        with self.assertRaises(tm.TMError):
            tm.normalize_plan({"symbol": "TSLA", "date": "2026-10-19", "entry": 364.18, "stop": 358.32, "target": 370.04})
        p = tm.normalize_plan({"symbol": "GC=F", "date": "2026-10-19", "entry": 3700.0, "stop": 3680.0, "target": 3720.0, "entry_time": "10:15"})
        self.assertEqual(p["symbol"], "GC=F")

    def test_size_rejects_non_gold(self):
        with self.assertRaises(size.SizeError):
            size.size_trade({"symbol": "TSLA", "entry": 364.18, "stop": 358.32, "target": 370.04}, {})

    def test_risk_blocks_non_gold_and_allows_gold(self):
        cfg = {"budget": 10000, "require_stop": True, "max_loss_per_trade_usd": 200, "no_entries_before": "00:00", "no_entries_after": "23:59"}
        now_utc = risk.parse_now("2026-10-19 10:15")
        bad_order = {"symbol": "TSLA", "side": "buy", "qty": "1", "type": "market", "time_in_force": "day",
                     "stop_loss_stop_price": "350.00", "take_profit_limit_price": "380.00",
                     "plan": {"entry": 360.0, "stop": 350.0, "target": 380.0}}
        res_bad = risk.check([bad_order], cfg, now=now_utc)
        self.assertEqual(res_bad["results"][0]["verdict"], "BLOCK")
        self.assertTrue(any("gold" in r.lower() for r in res_bad["results"][0]["reasons"]))

        good_order = {"symbol": "GLD", "side": "buy", "qty": "2", "type": "market", "time_in_force": "day",
                      "stop_loss_stop_price": "335.00", "take_profit_limit_price": "350.00",
                      "plan": {"entry": 340.0, "stop": 335.0, "target": 350.0}}
        res_good = risk.check([good_order], cfg, now=now_utc)
        self.assertEqual(res_good["results"][0]["verdict"], "PASS")

    def test_news_rejects_non_gold(self):
        rc = news.main(["--tickers", "TSLA"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
