"""網頁 score.js 與 daily.py analyse() 必須給出一樣的分數與判讀。需要 node。"""
import json, os, random, subprocess, sys, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import daily  # noqa: E402

JS = """
const S=require(process.argv[1]);const cases=JSON.parse(require('fs').readFileSync(0,'utf8'));
console.log(JSON.stringify(cases.map(x=>{const r=S.scoreCore(x);return{score:r.score,verdict:r.verdict,items:r.S.map(s=>[s.key,s.score])}})));
"""


def walk(seed, n=150):
    rnd = random.Random(seed)
    c, out = 100.0, []
    for i in range(n):
        o = c * (1 + rnd.uniform(-0.01, 0.01))
        c = o * (1 + rnd.uniform(-0.035, 0.04))
        out.append({"date": f"d{i:04d}", "open": o, "max": max(o, c) * (1 + rnd.random() * 0.02),
                    "min": min(o, c) * (1 - rnd.random() * 0.02), "close": c, "Trading_Volume": rnd.randint(200, 9000) * 1000})
    return out


class ParityTest(unittest.TestCase):
    def test_same_score(self):
        cases, py = [], []
        for seed in range(60):
            px = walk(seed)
            rnd = random.Random(seed + 1000)
            inst = [rnd.uniform(-500, 500) for _ in range(5)] if seed % 3 else None
            tx20 = rnd.uniform(-8, 8) if seed % 2 else None
            ryoy = rnd.uniform(-30, 40) if seed % 4 else None
            a = daily.analyse(px, inst, tx20, ryoy)
            c = [r["close"] for r in px]
            rs20 = None if tx20 is None else (c[-1] / c[-21] - 1) * 100 - tx20
            cases.append({"c": c, "h": [r["max"] for r in px], "l": [r["min"] for r in px],
                          "v": [r["Trading_Volume"] / 1000 for r in px],
                          "inst5": None if inst is None else sum(inst), "rs20": rs20, "ryoy": ryoy})
            py.append(a)
        out = subprocess.run(["node", "-e", JS, os.path.join(HERE, "..", "score.js")], input=json.dumps(cases),
                             capture_output=True, text=True, check=True).stdout
        js = json.loads(out)
        for i, (a, b) in enumerate(zip(py, js)):
            self.assertAlmostEqual(a["score_raw"], b["score"], places=6, msg=f"case {i}")
            self.assertEqual(a["verdict"], b["verdict"], msg=f"case {i}")


if __name__ == "__main__":
    unittest.main()
