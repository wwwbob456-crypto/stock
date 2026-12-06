"""組合回測資料的單元測試。"""
import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import history  # noqa: E402


def snaps(prices, tv=None):
    """prices: {月份: {代號: 收盤}}"""
    out = {}
    for k, p in prices.items():
        out[k] = {"date": k + "-28", "px": {s: ["N" + s, c, (tv or {}).get(s, 100 + int(s))] for s, c in p.items()}}
    return out


class BuildTest(unittest.TestCase):
    def test_forward_return_with_dividend(self):
        s = snaps({"2024-01": {"1101": 100, "2330": 50}, "2024-02": {"1101": 95, "2330": 55}, "2024-03": {"1101": 95, "2330": 55}})
        ev = [["2024-02-15", "1101", 100, 95]]  # 除息 5 元：股價 100→95 其實沒有虧
        out = history.build(s, ev, {})
        r = {row[0]: row for row in out["rows"][0]}
        self.assertAlmostEqual(r["1101"][2], 0.0)
        self.assertAlmostEqual(r["2330"][2], 10.0)

    def test_delisted_is_flagged(self):
        s = snaps({"2024-01": {"1101": 100, "9999": 10}, "2024-02": {"1101": 100}, "2024-03": {"1101": 100}})
        r = {row[0]: row for row in history.build(s, [], {})["rows"][0]}
        self.assertIsNone(r["9999"][2])
        self.assertEqual(r["9999"][8], 1)  # 下市：交給網頁用 −100% 或 0% 處理
        self.assertEqual(r["1101"][8], 0)

    def test_suspended_then_back(self):
        s = snaps({"2024-01": {"1101": 100}, "2024-02": {"2330": 1}, "2024-03": {"1101": 150, "2330": 1}})
        r = {row[0]: row for row in history.build(s, [], {})["rows"][0]}
        self.assertAlmostEqual(r["1101"][2], 50.0)  # 停牌一個月後恢復：報酬算到恢復那次
        self.assertEqual(r["1101"][8], 0)

    def test_next_day_open_execution(self):
        s = snaps({"2024-01": {"1101": 100}, "2024-02": {"1101": 120}, "2024-03": {"1101": 120}})
        s["2024-01"]["exec"] = {"date": "2024-02-01", "px": {"1101": [110, 111]}}
        s["2024-02"]["exec"] = {"date": "2024-03-01", "px": {"1101": [132, 130]}}
        s["2024-03"]["exec"] = {"date": "2024-04-01", "px": {"1101": [132, 132]}}
        out = history.build(s, [["2024-02-01", "1101", 10, 9]], {})  # 除息日剛好在成交日：已經買不到這次股利
        self.assertAlmostEqual(out["rows"][0][0][2], 20.0)  # 110 → 132，不加回 2/1 的除息
        self.assertAlmostEqual(out["rows"][1][0][3] if out["rows"][1][0][3] is not None else 0, 0)
        self.assertEqual(out["exec_fallback"], 0)

    def test_momentum_uses_only_past(self):
        months = {f"2024-{m:02d}": {"1101": 100 * 1.1 ** m} for m in range(1, 8)}
        out = history.build(snaps(months), [], {})
        row = out["rows"][6][0]  # 2024-07
        self.assertAlmostEqual(row[3], round((1.1 ** 3 - 1) * 100, 1))  # 近 3 月
        self.assertIsNone(out["rows"][2][0][4])  # 2024-03 還沒有 6 個月歷史
        self.assertIsNone(out["rows"][6][0][2])  # 最後一個月沒有下個月報酬

    def test_revenue_uses_previous_month(self):
        months = {"2024-01": {"1101": 10}, "2024-02": {"1101": 10}}
        rev = {"1101": {"m": {"2023-01": 100.0, "2024-01": 150.0, "2024-02": 999.0}}}
        out = history.build(snaps(months), [], rev)
        self.assertAlmostEqual(out["rows"][1][0][7], 50.0)  # 2 月底只看 1 月營收，不看 2 月

    def test_momentum_uses_dates_across_gap(self):
        # 缺 2024-03：2024-05 的近 3 月要從 2024-02 算起（日期），不是往回數 3 筆（會跑到 2024-01）
        months = {"2024-01": {"1101": 80}, "2024-02": {"1101": 100}, "2024-04": {"1101": 110}, "2024-05": {"1101": 120}}
        out = history.build(snaps(months), [], {})
        self.assertAlmostEqual(out["rows"][3][0][3], 20.0)
        self.assertIsNone(out["rows"][3][0][6])  # 窗口缺月就不算月波動

    def test_gap_is_tolerated(self):
        s = snaps({"2024-01": {"1101": 10}, "2024-03": {"1101": 12}, "2024-04": {"1101": 12}})
        out = history.build(s, [], {})
        self.assertEqual(len(out["months"]), 3)  # 缺 2 月也不丟掉 1 月
        self.assertEqual(out["gaps"], [["2024-01", "2024-03"]])
        self.assertAlmostEqual(out["rows"][0][0][2], 20.0)  # 1 月底到 3 月底的報酬

    def test_etf_not_in_pool_but_benchmark(self):
        s = snaps({"2024-01": {"0050": 100, "1101": 10}, "2024-02": {"0050": 110, "1101": 10}})
        out = history.build(s, [], {})
        self.assertEqual([r[0] for r in out["rows"][0]], ["1101"])
        self.assertAlmostEqual(out["b50"][0], 10.0)

    def test_parse_mi_index(self):
        j = {"stat": "OK", "tables": [{"fields": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"],
                                        "data": [["2330", "台積電", "1", "1", "1,234,567", "1", "1", "1", "1,050.00"], ["03001R", "權證", "1", "1", "5", "1", "1", "1", "1"], ["1101", "台泥", "1", "1", "9", "1", "1", "1", "--"]]}]}
        self.assertEqual(history.parse_mi_index(j), {"2330": ["台積電", 1050.0, 1234567.0, 1.0]})

    def test_parse_old_format(self):
        j = {"stat": "OK", "fields9": ["證券代號", "證券名稱", "成交股數", "成交筆數", "成交金額", "開盤價", "最高價", "最低價", "收盤價"],
             "data9": [["1101", "台泥", "1", "1", "500,000", "1", "1", "1", "30.5"]]}
        self.assertEqual(history.parse_mi_index(j), {"1101": ["台泥", 30.5, 500000.0, 1.0]})

    def test_roc_date(self):
        self.assertEqual(history.roc_date("113年07月18日"), "2024-07-18")


if __name__ == "__main__":
    unittest.main()
