"""每日掃描的單元測試：python -m unittest discover -s tests"""
import os, sys, random, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import daily  # noqa: E402


def make_px(closes, vol=1000_000):
    return [{"date": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}", "open": c, "max": c * 1.01, "min": c * 0.99,
             "close": c, "Trading_Volume": vol} for i, c in enumerate(closes)]


class AdjustTest(unittest.TestCase):
    def test_no_events_unchanged(self):
        px = make_px([10, 11, 12])
        self.assertEqual([r["close"] for r in daily.adjust(px, [])], [10, 11, 12])

    def test_dividend_scales_earlier_prices(self):
        px = make_px([100, 100, 95, 96])
        div = [{"date": px[2]["date"], "before_price": 100, "after_price": 95}]
        out = daily.adjust(px, div)
        self.assertAlmostEqual(out[0]["close"], 95)
        self.assertAlmostEqual(out[1]["close"], 95)
        self.assertEqual(out[2]["close"], 95)  # 除息當天以後不動
        self.assertEqual(out[3]["close"], 96)

    def test_split_scales_price_and_volume(self):
        px = make_px([200, 200, 50, 51], vol=1000)
        split = [{"date": px[2]["date"], "before_price": 200, "after_price": 50}]
        out = daily.adjust(px, [], split)
        self.assertAlmostEqual(out[0]["close"], 50)
        self.assertAlmostEqual(out[0]["Trading_Volume"], 4000)  # 一拆四：以前的量乘 4
        self.assertEqual(out[3]["Trading_Volume"], 1000)

    def test_bad_event_ignored(self):
        px = make_px([10, 10, 10])
        out = daily.adjust(px, [{"date": px[1]["date"], "before_price": 0, "after_price": 10}])
        self.assertEqual([r["close"] for r in out], [10, 10, 10])


class AnalyseTest(unittest.TestCase):
    def test_uptrend_is_bullish(self):
        c = [100.0]
        for i in range(119):
            c.append(c[-1] * (1.012 if i % 2 else 0.995))  # 漲多跌少的穩定上升
        a = daily.analyse(make_px(c))
        self.assertGreater(a["ratio"], 0)
        self.assertNotEqual(a["verdict"], "偏空")
        self.assertEqual(next(x for x in a["reasons"] if x["key"] == "ma")["score"], 2)

    def test_downtrend_is_bearish(self):
        c = [100.0]
        for i in range(119):
            c.append(c[-1] * (0.988 if i % 2 else 1.005))
        a = daily.analyse(make_px(c))
        self.assertLess(a["ratio"], 0)
        self.assertNotEqual(a["verdict"], "偏多")
        self.assertEqual(next(x for x in a["reasons"] if x["key"] == "ma")["score"], -2)

    def test_golden_cross_signal(self):
        c = [100 - i * 0.5 for i in range(80)] + [60 + i * 3 for i in range(6)]
        found = False
        for k in range(81, len(c) + 1):
            if "均線黃金交叉" in daily.analyse(make_px(c[:k]))["signals"]:
                found = True
        self.assertTrue(found)

    def test_optional_items_counted(self):
        px = make_px([100 + random.Random(1).random() for _ in range(100)])
        base = daily.analyse(px)
        more = daily.analyse(px, [10, 10, 10, 10, 10], 0.0, 30.0)
        keys = {x["key"] for x in more["reasons"]}
        self.assertIn("inst", keys)
        self.assertIn("rev", keys)
        self.assertGreater(more["score_raw"], base["score_raw"])


class RevenueTest(unittest.TestCase):
    def test_yoy_mom(self):
        rows = [{"revenue_year": 2025, "revenue_month": m, "revenue": 100} for m in range(1, 13)]
        rows += [{"revenue_year": 2026, "revenue_month": m, "revenue": 120} for m in range(1, 4)]
        r = daily.revenue_stats(rows)
        self.assertEqual(r["rym"], "2026-03")
        self.assertAlmostEqual(r["ryoy"], 20.0)
        self.assertAlmostEqual(r["rmom"], 0.0)
        self.assertAlmostEqual(r["ryoy3"], 20.0)


if __name__ == "__main__":
    unittest.main()
