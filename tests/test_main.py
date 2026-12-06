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


if __name__ == "__main__":
    unittest.main()
