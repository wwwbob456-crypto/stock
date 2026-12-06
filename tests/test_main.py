"""daily.main() 與 history.main() 的整合測試：網路全部換成假的。"""
import json, os, re, shutil, sys, tempfile, unittest
from datetime import datetime, date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import daily, history  # noqa: E402


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "data"))
        with open(os.path.join(self.dir, "config.json"), "w") as f:
            json.dump({"watchlist": ["1101"], "universe": ["1101", "1102"], "auto_pool": False}, f)
        self._root = (daily.ROOT, history.ROOT, history.D)
        daily.ROOT = history.ROOT = self.dir
        history.D = lambda *p: os.path.join(self.dir, "data", *p)
        self._get, self._sleep, self._twse = daily.get, daily.time.sleep, history.twse
        daily.time.sleep = lambda x: 0

    def tearDown(self):
        daily.ROOT, history.ROOT, history.D = self._root
        daily.get, daily.time.sleep, history.twse = self._get, self._sleep, self._twse
        shutil.rmtree(self.dir)


class DailyMainTest(Sandbox):
    def test_quota_at_start_writes_partial_report(self):
        def quota(*a, **k):
            raise daily.Quota("limit")
        daily.get = quota
        daily.main()
        r = json.load(open(os.path.join(self.dir, "data", "report.json")))
        self.assertTrue(r["partial"])
        self.assertTrue(r["errors"])


class HistoryMainTest(Sandbox):
    def fake_twse(self, url):
        if "TWT49U" in url:
            return {"stat": "OK", "fields": ["資料日期", "股票代號", "股票名稱", "除權息前收盤價", "除權息參考價"], "data": []}
        d = re.search(r"date=(\d{8})", url).group(1)
        if date(int(d[:4]), int(d[4:6]), int(d[6:])).weekday() >= 5:
            return {"stat": "很抱歉，沒有符合條件的資料!"}
        data = [[str(1100 + k), "N", "1", "1", f"{(1000 - k) * 1e6:.0f}", "10", "11", "9", "10.5"] for k in range(800)]
        return {"stat": "OK", "tables": [{"fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"], "data": data}]}

    def test_revenue_budget_is_respected(self):
        calls = []

        def fake_get(ds, **p):
            calls.append(ds)
            if ds == "TaiwanStockMonthRevenue":
                return [{"revenue_year": 2026, "revenue_month": 1, "revenue": 1e9}]
            if ds == "TaiwanStockSplitPrice":
                return self.SPLIT
            return []
        daily.get, history.twse = fake_get, self.fake_twse
        start, history.START = history.START, (2025, 10)
        os.environ["REV_BUDGET"] = "5"
        try:
            history.main()
        finally:
            history.START = start
            del os.environ["REV_BUDGET"]
        self.assertEqual(calls.count("TaiwanStockMonthRevenue"), 5)
        self.assertTrue(os.path.exists(os.path.join(self.dir, "data", "port.json")))
        self.assertFalse(any(f.endswith(".tmp") for f in os.listdir(os.path.join(self.dir, "data"))))

    def test_fetch_error_stops_clearly(self):
        def broken(url):
            raise OSError("connection reset")
        history.twse = broken
        history.time.sleep = lambda x: 0
        with self.assertRaises(history.FetchError):
            history.snapshot(2024, 1)

    def test_too_few_rows_is_error(self):
        history.twse = lambda url: {"stat": "OK", "tables": [{"fields": ["證券代號", "證券名稱", "成交金額", "收盤價"], "data": [["1101", "N", "1", "10"]]}]}
        with self.assertRaises(history.FetchError):
            history.mi_index(date(2024, 1, 31))


    def run_main(self, split):
        """split：TaiwanStockSplitPrice 要回傳的資料，或要丟出的例外。"""
        def fake_get(ds, **p):
            if ds == "TaiwanStockSplitPrice":
                if isinstance(split, Exception):
                    raise split
                return split
            return []
        daily.get, history.twse = fake_get, self.fake_twse
        start, history.START = history.START, (2025, 1)
        os.environ["REV_BUDGET"] = "0"
        try:
            history.main()
        finally:
            history.START = start
            del os.environ["REV_BUDGET"]

    def data(self, name):
        return os.path.join(self.dir, "data", name)

    SPLIT = [{"date": "2025-06-18", "stock_id": "0050", "before_price": 188.65, "after_price": 47.16}]

    def test_split_quota_without_cache_keeps_port_json(self):
        with open(self.data("port.json"), "w") as f:
            f.write('{"old": true}')
        with self.assertRaises(SystemExit):
            self.run_main(daily.Quota("limit"))
        self.assertEqual(open(self.data("port.json")).read(), '{"old": true}')
        st = json.load(open(self.data("hist_status.json")))
        self.assertFalse(st["ok"])
        self.assertFalse(st["port_updated"])
        self.assertIn("股票分割", st["errors"][0])

    def test_split_quota_uses_cache(self):
        self.run_main(self.SPLIT)  # 第一次成功：建立快取
        cache = json.load(open(self.data("hist_split.json")))
        self.assertEqual(len(cache["events"]), 1)
        os.remove(self.data("port.json"))
        self.run_main(daily.Quota("limit"))  # 第二次額度用完：用快取，照樣產生 port.json
        self.assertTrue(os.path.exists(self.data("port.json")))
        self.assertTrue(json.load(open(self.data("hist_status.json")))["ok"])
        self.run_main([])  # 回傳空的也當成沒查到：快取不會被清掉
        self.assertEqual(len(json.load(open(self.data("hist_split.json")))["events"]), 1)

    def test_split_cache_only_grows(self):
        self.run_main(self.SPLIT)
        self.run_main([{"date": "2025-07-01", "stock_id": "1101", "before_price": 20, "after_price": 10}])
        ev = json.load(open(self.data("hist_split.json")))["events"]
        self.assertEqual([e[1] for e in ev], ["0050", "1101"])

    def test_leftover_tmp_is_removed(self):
        open(self.data("port.json.tmp"), "w").write("{")
        self.run_main(self.SPLIT)
        self.assertFalse(os.path.exists(self.data("port.json.tmp")))


    def test_unchanged_data_does_not_rewrite(self):
        self.run_main(self.SPLIT)
        p = json.load(open(self.data("port.json")))
        p["generated"] = "OLD"
        with open(self.data("port.json"), "w") as f:
            json.dump(p, f)
        split_before = open(self.data("hist_split.json")).read()
        self.run_main(self.SPLIT)  # 同樣的資料再跑一次（例如隔天）
        self.assertEqual(json.load(open(self.data("port.json")))["generated"], "OLD")
        self.assertNotIn("split_at", p)
        self.assertEqual(open(self.data("hist_split.json")).read(), split_before)
        self.assertFalse(json.load(open(self.data("hist_status.json")))["port_updated"])

    def crash_twse(self, url):
        """0050 在 2025-06 之後價格掉到 3 成（模擬一拆四沒還原）。"""
        j = HistoryMainTest.fake_twse(self, url)
        if "tables" in j:
            d = re.search(r"date=(\d{8})", url).group(1)
            p = "100" if d < "20250615" else "30"
            j["tables"][0]["data"].append(["0050", "元大台灣50", "1", "1", "1000", p, p, p, p])
        return j

    def test_sanity_failure_keeps_port_json_and_allow_releases(self):
        with open(self.data("port.json"), "w") as f:
            f.write('{"old": true}')
        self.fake_twse, orig = self.crash_twse, self.fake_twse
        try:
            with self.assertRaises(SystemExit) as cm:
                self.run_main([{"date": "2020-01-01", "stock_id": "1101", "before_price": 2, "after_price": 1}])  # 沒有 0050 的分割
            self.assertIn("allow_months", str(cm.exception))
            self.assertEqual(open(self.data("port.json")).read(), '{"old": true}')
            bad = [e for e in json.load(open(self.data("hist_status.json")))["errors"] if "0050" in e][0]
            month = re.search(r"在 (\S+) 之後", bad).group(1)
            os.environ["SANITY_ALLOW"] = month  # 確認是真的大跌：放行
            try:
                self.run_main([{"date": "2020-01-01", "stock_id": "1101", "before_price": 2, "after_price": 1}])
            finally:
                del os.environ["SANITY_ALLOW"]
            self.assertIn("months", json.load(open(self.data("port.json"))))
        finally:
            self.fake_twse = orig

    def test_crash_is_recorded_in_status(self):
        def boom(*a, **k):
            raise RuntimeError("boom")
        daily.get, history.twse = boom, boom
        orig, history.snapshot = history.snapshot, boom
        try:
            with self.assertRaises(RuntimeError):
                history.run()
        finally:
            history.snapshot = orig
        st = json.load(open(self.data("hist_status.json")))
        self.assertFalse(st["ok"])
        self.assertIn("boom", st["errors"][0])

    def test_save_failure_leaves_no_tmp(self):
        history.save(self.data("x.json"), {"a": 1})
        with self.assertRaises(TypeError):
            history.save(self.data("x.json"), {"a": object()})  # 寫到一半失敗
        self.assertEqual(json.load(open(self.data("x.json"))), {"a": 1})
        self.assertFalse(os.path.exists(self.data("x.json.tmp")))


class SanityTest(unittest.TestCase):
    def test_0050_crash_is_flagged(self):
        out = {"months": ["2025-04-30", "2025-05-30", "2025-06-30"], "b50": [1.2, -72.8, None]}
        bad = history.sanity(out)
        self.assertEqual(len(bad), 1)
        self.assertIn("2025-05-30", bad[0])
        self.assertEqual(history.sanity({"months": ["2020-02-28"], "b50": [-15.0]}), [])
        self.assertEqual(history.sanity(out, ["2025-05-30"]), [])


class RevenueTodoTest(unittest.TestCase):
    def test_priorities_budget_and_dead_stocks(self):
        now = datetime(2026, 12, 20)
        rev = {
            "1101": {"at": "2026-12-01", "from": "2009-01", "m": {"2026-10": 1}},   # 還沒有 11 月：要抓
            "1102": {"at": "2026-12-01", "from": "2009-01", "m": {"2026-11": 1}},   # 已是最新：不抓
            "1103": {"at": "2026-12-01", "from": "2009-01", "m": {"2026-05": 1}},   # 半年沒更新：不抓
            "1104": {"at": "2026-12-01", "m": {"2026-11": 1}},                       # 舊快取缺 from：優先
            "1105": {"at": "2026-12-19", "from": "2009-01", "m": {"2026-10": 1}},   # 3 天內查過：不抓
        }
        seen = ["1101", "1102", "1103", "1104", "1105", "1106"]                    # 1106 沒資料
        self.assertEqual(history.revenue_todo(seen, rev, now, 10), ["1104", "1106", "1101"])
        self.assertEqual(history.revenue_todo(seen, rev, now, 2), ["1104", "1106"])

    def test_stale_stocks_retry_monthly_if_still_listed(self):
        now = datetime(2026, 12, 20)
        rev = {
            "2001": {"at": "2026-11-01", "from": "2009-01", "m": {"2026-05": 1}},   # 很久沒更新、還在上市、30 天前查過：重試
            "2002": {"at": "2026-11-01", "from": "2009-01", "m": {"2026-05": 1}},   # 很久沒更新、已不在快照（下市）：不抓
            "2003": {"at": "2026-11-01", "from": "2009-01", "m": {}},               # 第一次抓回空的、還在上市：重試
            "2004": {"at": "2026-12-10", "from": "2009-01", "m": {}},               # 空的但 30 天內查過：先不抓
        }
        listed = {"2001", "2003", "2004"}
        self.assertEqual(history.revenue_todo(list(rev), rev, now, 10, listed), ["2001", "2003"])


if __name__ == "__main__":
    unittest.main()
