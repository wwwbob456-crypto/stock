"""組合回測計算（port.js）的測試：用 node 執行，資料是人工造的。"""
import json, os, random, subprocess, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = os.path.join(HERE, "..", "port.js")
JS = """
const P=require(process.argv[1]);const {D,cases}=JSON.parse(require('fs').readFileSync(0,'utf8'));
const out=cases.map(c=>{if(c.judge)return P.judge(c.judge);if(c.tag)return P.yearTag(c.tag)(c.y);const R=P.runPort(D,c);
  return R&&{A:R.A,B:R.B,P:R.P,drag:R.drag,dlHit:R.dlHit,lost:R.lost,years:R.years,partial:R.partial.map(p=>p.y),periods:R.periods.map(p=>p[0]),s:R.s}});
console.log(JSON.stringify(out));
"""


def make_D(months=40, n=30, seed=1, delist=None):
    rnd = random.Random(seed)
    ms, rows, b50 = [], [], []
    for i in range(months):
        y, m = 2018 + (i // 12), i % 12 + 1
        ms.append(f"{y}-{m:02d}-28")
        R = []
        for k in range(n):
            sid = str(1101 + k)
            dl = 1 if delist and sid == delist[0] and i == delist[1] else 0
            if delist and sid == delist[0] and i > delist[1]:
                continue
            fwd = None if (i == months - 1 or dl) else round(rnd.uniform(-8, 10), 1)
            R.append([sid, k + 1, fwd, None, round(rnd.uniform(-20, 40), 1), None, None, None, dl])
        rows.append(R)
        b50.append(None if i == months - 1 else round(rnd.uniform(-5, 6), 1))
    return {"months": ms, "rows": rows, "b50": b50, "rev_cover": [1] * months}


def run(D, cases):
    out = subprocess.run(["node", "-e", JS, PORT], input=json.dumps({"D": D, "cases": cases}), capture_output=True, text=True, check=True).stdout
    return json.loads(out)


BASE = {"pool": 30, "f": "tv", "n": 30, "reb": 1, "cap": 1, "from": "2018", "core": 0, "cash50": False, "dl": 0}


class PortTest(unittest.TestCase):
    def test_all_in_equals_pool_minus_costs(self):
        r = run(make_D(), [BASE])[0]
        self.assertAlmostEqual(1 + r["A"]["tot"] / 100, (1 + r["P"]["tot"] / 100) * (1 - r["drag"] / 100), places=9)

    def test_core_100_is_0050(self):
        r = run(make_D(), [dict(BASE, core=1)])[0]
        self.assertAlmostEqual(1 + r["A"]["tot"] / 100, (1 + r["B"]["tot"] / 100) * (1 - 0.001425), places=9)

    def test_delisting_option(self):
        D = make_D(delist=("1105", 10))
        a, b = run(D, [dict(BASE, dl=0), dict(BASE, dl=-1)])
        self.assertEqual(a["dlHit"], 1)
        self.assertGreater(a["A"]["tot"], b["A"]["tot"])  # −100% 壓力測試一定比較差

    def test_full_years_only(self):
        r = run(make_D(months=40), [BASE])[0]  # 2018-01 起：2018 年只有 2–12 月、2021 年只有 1–3 月
        self.assertEqual(r["years"], 2)
        self.assertEqual(r["partial"], ["2018", "2021"])

    def test_period_labels(self):
        a, b = run(make_D(months=40), [BASE, dict(BASE, **{"from": "2020"})])
        self.assertEqual(a["periods"], ["2018–2018", "2019–2021"])
        self.assertEqual(b["periods"], ["2020–2021"])  # 起點在 2019 以後，標實際起點

    def test_judge_levels(self):
        good = {"A": {"cagr": 20, "mdd": -30}, "B": {"cagr": 15, "mdd": -25}, "tstat": 2.5, "lost": 3, "years": 10}
        cases = [{"judge": good}, {"judge": dict(good, tstat=1.4)}, {"judge": dict(good, A={"cagr": 20, "mdd": -40})},
                 {"judge": dict(good, lost=6)}, {"judge": dict(good, A={"cagr": 10, "mdd": -20})}]
        out = run(make_D(), cases)
        self.assertEqual([o["level"] for o in out], ["win", "mixed", "mixed", "mixed", "lose"])
        self.assertEqual(out[1]["why"][0]["k"], "sig")

    def test_year_tag(self):
        a, b = run(make_D(), [{"tag": "2026-11-30", "y": "2026"}, {"tag": "2026-12-31", "y": "2026"}])
        self.assertEqual(a, "2026（截至 11 月）")
        self.assertEqual(b, "2026")


if __name__ == "__main__":
    unittest.main()
