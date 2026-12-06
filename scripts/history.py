"""組合回測用的歷史資料，輸出 data/port.json 給網頁的「組合回測」分頁。

做法（去掉事後挑股偏差）：
- 每個月月底，從證交所抓「當天全部上市股票」的收盤價和成交金額（MI_INDEX），
  當月成交值前 200 名就是那個月的股票池；後來下市、變冷門的股票也都在裡面。
- 報酬用收盤價加回除權息（證交所 TWT49U）與股票分割（FinMind TaiwanStockSplitPrice）。
- 月營收（FinMind，逐檔查、存快取）：月底只用「上個月」的營收，因為上個月營收在本月 10 日前已公布，不會偷看未來。
限制：只含上市股票（不含上櫃）；減資沒有還原；在月底收盤價買賣（實際只能隔天）；下市後的月份報酬當作 0。
"""
import json, os, re, sys, time
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import daily  # noqa: E402  共用 get / Quota / fetch_json / num

ROOT = os.path.dirname(HERE)
D = lambda *p: os.path.join(ROOT, "data", *p)
START = (2010, 1)
TOP = 200
_last_call = [0.0]


def load(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def save(path, obj):
    json.dump(obj, open(path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))


def twse(url):
    """證交所有頻率限制（約每 5 秒 3 次），每次間隔 3.5 秒。"""
    wait = 3.5 - (time.time() - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.time()
    return daily.fetch_json(url)


def month_iter(y, m, y2, m2):
    while (y, m) <= (y2, m2):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def prev_month(y, m, k=1):
    t = y * 12 + m - 1 - k
    return t // 12, t % 12 + 1


def parse_mi_index(j):
    """回傳 {代號: [名稱, 收盤價, 成交金額]}；新舊兩種格式都支援。"""
    tables = list(j.get("tables") or [])
    for k in list(j.keys()):
        if k.startswith("fields") and ("data" + k[6:]) in j:
            tables.append({"fields": j[k], "data": j["data" + k[6:]]})
    out = {}
    for t in tables:
        f = t.get("fields") or []
        if "證券代號" not in f or "收盤價" not in f or "成交金額" not in f:
            continue
        ic, iname, iv, ip = f.index("證券代號"), f.index("證券名稱"), f.index("成交金額"), f.index("收盤價")
        for row in t.get("data") or []:
            sid = str(row[ic]).strip()
            if not (len(sid) == 4 and sid.isdigit()):
                continue
            close = daily.num(row[ip])
            if close > 0:
                out[sid] = [str(row[iname]).strip(), close, daily.num(row[iv])]
    return out


def snapshot(y, m):
    """當月最後一個交易日的全市場資料。"""
    d = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
    for _ in range(12):
        if d.weekday() < 5:
            try:
                j = twse(f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d:%Y%m%d}&type=ALLBUT0999&response=json")
            except Exception as e:
                print("MI_INDEX 失敗", d, e)
                j = {}
            if j.get("stat") == "OK":
                rows = parse_mi_index(j)
                if len(rows) >= 300:
                    return d.isoformat(), rows
        d -= timedelta(days=1)
    return None, None


def roc_date(s):
    n = re.findall(r"\d+", str(s))
    if len(n) >= 3:
        y = int(n[0])
        return f"{y + 1911 if y < 1911 else y:04d}-{int(n[1]):02d}-{int(n[2]):02d}"
    return None


def ex_rights(y):
    """一年內全部上市股票的除權息：[(日期, 代號, 前收盤, 參考價)]。"""
    out = []
    ranges = [(f"{y}0101", f"{y}1231")]
    for attempt in range(2):
        out, ok = [], True
        for a, b in ranges:
            try:
                j = twse(f"https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={a}&endDate={b}&response=json")
            except Exception as e:
                print("TWT49U 失敗", a, b, e)
                ok = False
                break
            if j.get("stat") != "OK" and not j.get("data"):
                ok = False
                break
            f = j.get("fields") or []
            try:
                idd, isid, ib, ir = f.index("資料日期"), f.index("股票代號"), f.index("除權息前收盤價"), f.index("除權息參考價")
            except ValueError:
                ok = False
                break
            for row in j.get("data") or []:
                dd, b0, r0 = roc_date(row[idd]), daily.num(row[ib]), daily.num(row[ir])
                if dd and 0 < r0 < b0:
                    out.append([dd, str(row[isid]).strip(), b0, r0])
        if ok:
            return out
        ranges = [(f"{y}{a}", f"{y}{b}") for a, b in (("0101", "0331"), ("0401", "0630"), ("0701", "0930"), ("1001", "1231"))]
    return None


def build(snaps, events, rev, today=None):
    """把月底快照算成網頁要的資料。可單獨測試。"""
    chain = sorted(snaps)
    # 中間缺月份也照用：缺月的報酬會算進前一個月（從前一個月底抱到下一個有資料的月底），並記在 gaps
    gaps = []
    for a, b in zip(chain, chain[1:]):
        y, m = map(int, b.split("-"))
        if "%d-%02d" % prev_month(y, m) != a:
            gaps.append([a, b])
    T = len(chain)
    dates = [snaps[k]["date"] for k in chain]
    px = [snaps[k]["px"] for k in chain]
    ev = {}
    for d, sid, b0, r0 in events:
        ev.setdefault(sid, []).append((d, b0 / r0))

    def fwd(i, sid):
        if i >= T - 1 or sid not in px[i]:
            return None
        if sid not in px[i + 1]:
            return 0.0  # 下市或停止交易：當作沒有報酬
        f = px[i + 1][sid][1] / px[i][sid][1]
        for d, fac in ev.get(sid, []):
            if dates[i] < d <= dates[i + 1]:
                f *= fac
        r = f - 1
        return r if -0.95 < r < 5 else None  # 太誇張多半是減資等沒還原的事件

    F = [{sid: fwd(i, sid) for sid in px[i]} for i in range(T)]
    ranks = []
    for i in range(T):
        stocks = [s for s in px[i] if not s.startswith("0")]
        stocks.sort(key=lambda s: px[i][s][2], reverse=True)
        ranks.append({s: k + 1 for k, s in enumerate(stocks)})

    pos = {k: n for n, k in enumerate(chain)}

    def back(i, sid, k, need_monthly=False):
        """從 k 個月前（用日期算，不是第幾筆）到這個月底的每段報酬。
        中間缺月時，缺月那段已併在前一段報酬裡，乘起來仍是 k 個月的報酬；
        need_monthly=True（算月波動）時，窗口內不能缺月。"""
        y, m = map(int, chain[i].split("-"))
        j = pos.get("%d-%02d" % prev_month(y, m, k))
        if j is None or (need_monthly and i - j != k):
            return None
        rs = []
        for t in range(j, i):
            r = F[t].get(sid)
            if r is None:
                return None
            rs.append(r)
        return rs

    def momentum(i, sid, k):
        rs = back(i, sid, k)
        if rs is None:
            return None
        p = 1.0
        for r in rs:
            p *= 1 + r
        return p - 1

    def vol12(i, sid):
        rs = back(i, sid, 12, need_monthly=True)
        if rs is None:
            return None
        mu = sum(rs) / 12
        return (sum((r - mu) ** 2 for r in rs) / 11) ** 0.5

    def ryoy(i, sid):
        y, m = map(int, chain[i].split("-"))
        a, b = prev_month(y, m, 1), prev_month(y, m, 13)
        mm = (rev.get(sid) or {}).get("m") or {}
        x, z = mm.get(f"{a[0]}-{a[1]:02d}"), mm.get(f"{b[0]}-{b[1]:02d}")
        return x / z - 1 if x and z else None

    pct = lambda x: None if x is None else round(x * 100, 1)
    rows, names, cover = [], {}, []
    for i in range(T):
        keep = {s for s, r in ranks[i].items() if r <= TOP}
        for j in (i - 1, i - 2):  # 前兩個月入選的也留著，季調整時才算得到持股報酬
            if j >= 0:
                keep |= {s for s, r in ranks[j].items() if r <= TOP and s in px[i]}
        R = []
        for s in sorted(keep, key=lambda s: ranks[i].get(s, 9999)):
            R.append([s, ranks[i].get(s, 9999), pct(F[i].get(s)), pct(momentum(i, s, 3)), pct(momentum(i, s, 6)),
                      pct(momentum(i, s, 12)), pct(vol12(i, s)), pct(ryoy(i, s))])
            names[s] = px[i][s][0]
        rows.append(R)
        top = [r for r in R if r[1] <= TOP]
        cover.append(round(sum(1 for r in top if r[7] is not None) / max(1, len(top)), 2))
    return {
        "generated": today or datetime.now(daily.TW).strftime("%Y-%m-%d %H:%M"),
        "months": dates, "rows": rows, "names": names, "rev_cover": cover,
        "b50": [pct(F[i].get("0050")) for i in range(T)],
        "gaps": gaps,
        "fields": ["代號", "成交值排名", "下個月報酬%", "近3月%", "近6月%", "近12月%", "月波動%", "營收年增%"],
    }


def main():
    os.makedirs(D(), exist_ok=True)
    snaps = load(D("hist_snap.json"), {})
    now = datetime.now(daily.TW)
    last = prev_month(now.year, now.month)
    fetched = 0
    for y, m in month_iter(*START, *last):
        k = f"{y}-{m:02d}"
        if k in snaps:
            continue
        d, rows = snapshot(y, m)
        if rows:
            snaps[k] = {"date": d, "px": rows}
            fetched += 1
            if fetched % 12 == 0:
                save(D("hist_snap.json"), snaps)
        else:
            print("抓不到月底資料", k)
    save(D("hist_snap.json"), snaps)
    print("月底快照", len(snaps), "個月，本次新增", fetched)

    # 除權息：過去的年份抓一次就好，今年每次更新
    exr = load(D("hist_exr.json"), {})
    for y in range(START[0], now.year + 1):
        if str(y) in exr and y < now.year:
            continue
        e = ex_rights(y)
        if e is not None:
            exr[str(y)] = e
    save(D("hist_exr.json"), exr)
    events = [e for v in exr.values() for e in v]
    try:
        for r in daily.get("TaiwanStockSplitPrice", start_date=f"{START[0]}-01-01"):
            if r.get("before_price") and r.get("after_price") and r["after_price"] != r["before_price"]:
                events.append([r["date"], r["stock_id"], float(r["before_price"]), float(r["after_price"])])
    except daily.Quota:
        print("FinMind 額度用完，這次沒有股票分割資料")

    # 月營收：曾經進過股票池的股票，每次最多查 budget 檔
    rev = load(D("hist_rev.json"), {})
    seen = set()
    for k in snaps:
        p = snaps[k]["px"]
        top = sorted((s for s in p if not s.startswith("0")), key=lambda s: p[s][2], reverse=True)[:TOP]
        seen.update(top)
    target = "%d-%02d" % prev_month(now.year, now.month)
    today = now.strftime("%Y-%m-%d")

    def need(s):
        c = rev.get(s)
        if not c or c.get("from", "2018-01") > "2009-01":
            return 0  # 沒有資料，或只抓到 2018 年以後的舊快取
        if max(c.get("m") or {"0": 0}) < target and c.get("at", "") < (now - timedelta(days=3)).strftime("%Y-%m-%d"):
            return 1
        return 9

    todo = sorted((s for s in seen if need(s) < 9), key=need)[: int(os.environ.get("REV_BUDGET", "60"))]
    for s in todo:
        try:
            rows = daily.get("TaiwanStockMonthRevenue", data_id=s, start_date="2009-01-01")
        except daily.Quota:
            print("FinMind 額度用完，月營收先停")
            break
        rev[s] = {"at": today, "from": "2009-01", "m": {f"{r['revenue_year']}-{r['revenue_month']:02d}": float(r["revenue"]) for r in rows if r.get("revenue")}}
        time.sleep(0.4)
    save(D("hist_rev.json"), rev)
    print("月營收已有", len(rev), "/", len(seen), "檔")

    if len(snaps) >= 14:
        out = build(snaps, events, rev)
        save(D("port.json"), out)
        print("port.json：", out["months"][0], "到", out["months"][-1], len(out["months"]), "個月")


if __name__ == "__main__":
    main()
