"""每日掃描：收盤後抓自選股、權值股與加權指數，計算指標與訊號，輸出 data/report.json。
只用 Python 標準函式庫，給 GitHub Actions 每天自動執行。"""
import json, os, time, math, urllib.request, urllib.parse, urllib.error
from datetime import datetime, timedelta, timezone

API = "https://api.finmindtrade.com/api/v4/data"
TOKEN = os.environ.get("FINMIND_TOKEN", "").strip()
TW = timezone(timedelta(hours=8))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Quota(Exception):
    """FinMind 額度用完"""


def get(dataset, **params):
    params["dataset"] = dataset
    url = API + "?" + urllib.parse.urlencode(params)
    headers = {"Authorization": "Bearer " + TOKEN} if TOKEN else {}
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=40) as r:
                j = json.load(r)
            if j.get("status") == 200:
                return j.get("data") or []
            if j.get("status") == 402 or "limit" in str(j.get("msg", "")).lower():
                raise Quota(j.get("msg"))
            print("FinMind", dataset, params.get("data_id"), j.get("msg"))
        except Quota:
            raise
        except urllib.error.HTTPError as e:
            if e.code == 402:
                raise Quota(str(e))
            print("retry", dataset, params.get("data_id"), e)
        except Exception as e:  # 網路偶發錯誤就重試
            print("retry", dataset, params.get("data_id"), e)
        time.sleep(3 * (attempt + 1))
    return []


def adjust(px, div, split=()):
    """還原除權息（div）與股票分割／面額變更（split），避免缺口被當成下跌。"""
    ok = lambda d: d.get("before_price") and d.get("after_price") and 0 < d["after_price"] < d["before_price"]
    ev = sorted([(d["date"], d["after_price"] / d["before_price"], 0) for d in div if ok(d)] +
                [(d["date"], d["after_price"] / d["before_price"], 1) for d in split if ok(d)])
    if not ev:
        return px
    out, F, V, j = [None] * len(px), 1.0, 1.0, len(ev) - 1
    for i in range(len(px) - 1, -1, -1):
        while j >= 0 and ev[j][0] > px[i]["date"]:
            F *= ev[j][1]
            if ev[j][2]:
                V /= ev[j][1]
            j -= 1
        r = px[i]
        out[i] = r if F == 1 else dict(r, open=r["open"] * F, max=r["max"] * F, min=r["min"] * F,
                                       close=r["close"] * F, Trading_Volume=r["Trading_Volume"] * V)
    return out


def fetch_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (stock-scan)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r)


def num(x):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def auto_pool(n_twse, n_tpex):
    """依最新一天成交值挑股票池：上市取前 n_twse 檔、上櫃取前 n_tpex 檔。抓不到就回傳空清單。"""
    pool, src = [], []
    try:
        rows = fetch_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
        rows = [r for r in rows if str(r.get("Code", "")).isdigit() and len(r["Code"]) == 4 and num(r.get("ClosingPrice")) > 0]
        rows.sort(key=lambda r: num(r.get("TradeValue")), reverse=True)
        pool += [r["Code"] for r in rows[:n_twse]]
        src.append(f"上市成交值前 {n_twse}")
    except Exception as e:
        print("TWSE 股票池抓取失敗", e)
    try:
        rows = fetch_json("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")
        rows = [r for r in rows if str(r.get("SecuritiesCompanyCode", "")).isdigit() and len(r["SecuritiesCompanyCode"]) == 4 and num(r.get("Close")) > 0]
        rows.sort(key=lambda r: num(r.get("TransactionAmount")), reverse=True)
        pool += [r["SecuritiesCompanyCode"] for r in rows[:n_tpex]]
        src.append(f"上櫃成交值前 {n_tpex}")
    except Exception as e:
        print("TPEx 股票池抓取失敗", e)
    return pool, "、".join(src)


def revenue_stats(rows):
    """月營收：最新月份、年增率、月增率、近 3 個月累計年增率。"""
    if not rows:
        return None
    by = {(r["revenue_year"], r["revenue_month"]): float(r["revenue"]) for r in rows if r.get("revenue")}
    if not by:
        return None
    y, m = max(by)
    prev = lambda y, m, k: ((y * 12 + m - 1 - k) // 12, (y * 12 + m - 1 - k) % 12 + 1)
    cur = by[(y, m)]
    out = {"rym": f"{y}-{m:02d}", "rev": round(cur / 1e8, 2)}
    ly = by.get((y - 1, m))
    pm = by.get(prev(y, m, 1))
    if ly:
        out["ryoy"] = round((cur / ly - 1) * 100, 1)
    if pm:
        out["rmom"] = round((cur / pm - 1) * 100, 1)
    a = [by.get(prev(y, m, k)) for k in range(3)]
    b = [by.get(prev(y - 1, m, k)) for k in range(3)]
    if all(a) and all(b):
        out["ryoy3"] = round((sum(a) / sum(b) - 1) * 100, 1)
    return out


def write_json(path, obj, **kw):
    """先寫暫存檔再改名，避免中斷時留下寫一半的檔案。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, **kw)
    os.replace(tmp, path)


def ago(n):
    return (datetime.now(TW) - timedelta(days=n)).strftime("%Y-%m-%d")


# ---------- 指標 ----------
def sma(a, n):
    out, s = [], 0.0
    for i, x in enumerate(a):
        s += x
        if i >= n:
            s -= a[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(a, n):
    k, e, out = 2 / (n + 1), None, []
    for x in a:
        e = x if e is None else x * k + e * (1 - k)
        out.append(e)
    return out


def kd(h, l, c, n=9):
    K = D = 50.0
    out = []
    for i, x in enumerate(c):
        s = max(0, i - n + 1)
        hh, ll = max(h[s:i + 1]), min(l[s:i + 1])
        rsv = 50 if hh == ll else (x - ll) / (hh - ll) * 100
        K = K * 2 / 3 + rsv / 3
        D = D * 2 / 3 + K / 3
        out.append((K, D))
    return out


def rsi(c, n=14):
    g = l = 0.0
    out = [None]
    for i in range(1, len(c)):
        d = c[i] - c[i - 1]
        up, dn = max(d, 0), max(-d, 0)
        if i <= n:
            g += up / n
            l += dn / n
            out.append(None if i < n else 100 - 100 / (1 + g / (l or 1e-9)))
        else:
            g = (g * (n - 1) + up) / n
            l = (l * (n - 1) + dn) / n
            out.append(100 - 100 / (1 + g / (l or 1e-9)))
    return out


def macd(c):
    a, b = ema(c, 12), ema(c, 26)
    dif = [x - y for x, y in zip(a, b)]
    sig = ema(dif, 9)
    return [x - s for x, s in zip(dif, sig)]


def analyse(px, inst_net=None, tx_ret20=None, ryoy=None):
    """px: FinMind 日線列；回傳分數、訊號與關鍵數字。
    評分規則與網頁的 score.js 相同（tests/test_parity.py 會比對），改規則時兩邊要一起改。
    inst_net：法人每日買賣超（張）；tx_ret20：大盤近 20 日報酬（%）；ryoy：最新月營收年增率（%）。"""
    c = [float(r["close"]) for r in px]
    o = [float(r["open"]) for r in px]
    h = [float(r["max"]) for r in px]
    l = [float(r["min"]) for r in px]
    v = [r["Trading_Volume"] / 1000 for r in px]
    n = len(c) - 1
    m5, m20, m60, vm20 = sma(c, 5), sma(c, 20), sma(c, 60), sma(v, 20)
    K, R, OSC = kd(h, l, c), rsi(c), macd(c)
    sd = math.sqrt(sum((x - m20[n]) ** 2 for x in c[n - 19:n + 1]) / 20)
    bb_up, bb_lo = m20[n] + 2 * sd, m20[n] - 2 * sd
    S = []

    def add(key, name, score, txt):
        S.append({"key": key, "name": name, "score": score, "txt": txt})

    bull = m5[n] > m20[n] > m60[n]
    bear = m5[n] < m20[n] < m60[n]
    add("ma", "均線", 2 if bull else -2 if bear else 0, "多頭排列" if bull else "空頭排列" if bear else "均線糾結")
    add("ma60", "季線", 1 if c[n] > m60[n] else -1, "季線之上" if c[n] > m60[n] else "季線之下")
    k, kp = K[n], K[n - 1]
    ks = 0
    if kp[0] <= kp[1] and k[0] > k[1]:
        ks = 1
    elif kp[0] >= kp[1] and k[0] < k[1]:
        ks = -1
    if k[0] > 80:
        ks -= 0.5
    elif k[0] < 20:
        ks += 0.5
    add("kd", "KD", ks, f"K {k[0]:.0f} / D {k[1]:.0f}")
    r = R[n]
    add("rsi", "RSI", -1 if r > 70 else 1 if r < 30 else 0.5 if r > 50 else -0.5, f"RSI {r:.0f}")
    add("macd", "MACD", (1 if OSC[n] > OSC[n - 1] else 0.5) if OSC[n] > 0 else (-1 if OSC[n] < OSC[n - 1] else -0.5), f"柱 {OSC[n]:.2f}")
    pos = (c[n] - bb_lo) / (bb_up - bb_lo) if bb_up > bb_lo else 0.5
    add("boll", "布林", -0.5 if pos > 1 else 0.5 if pos < 0 else 0, f"通道 {pos * 100:.0f}%")
    vr = v[n] / vm20[n] if vm20[n] else 1
    chg = c[n] - c[n - 1]
    add("vol", "成交量", (1 if chg >= 0 else -1) if vr > 1.5 else 0, f"{vr:.1f} 倍均量")
    bias = (c[n] - m20[n]) / m20[n] * 100
    add("bias", "乖離率", -1 if bias > 10 else 1 if bias < -10 else 0, f"月線乖離 {bias:.1f}%")
    inst5 = None
    if inst_net:
        inst5 = sum(inst_net[-5:])
        add("inst", "法人", 1 if inst5 > 0 else -1 if inst5 < 0 else 0, f"近5日 {round(inst5):+,} 張")
    ret20 = (c[n] / c[n - 20] - 1) * 100
    rs20 = None
    if tx_ret20 is not None:
        rs20 = ret20 - tx_ret20
        add("rs", "相對強弱", 1 if rs20 > 3 else -1 if rs20 < -3 else 0, f"近20日比大盤 {rs20:+.1f} 個百分點")
    if ryoy is not None:
        add("rev", "營收", 1 if ryoy > 15 else -1 if ryoy < -10 else 0.5 if ryoy > 0 else -0.5, f"月營收年增 {ryoy:.1f}%")
    score = sum(x["score"] for x in S)
    ratio = max(-1, min(1, score / (len(S) * 1.5)))
    verdict = "偏多" if ratio > 0.25 else "偏空" if ratio < -0.25 else "中性"

    # 今天新出現的訊號
    sig = []
    if m5[n - 1] <= m20[n - 1] and m5[n] > m20[n]:
        sig.append("均線黃金交叉")
    if m5[n - 1] >= m20[n - 1] and m5[n] < m20[n]:
        sig.append("均線死亡交叉")
    if k[0] < 30 and kp[0] <= kp[1] and k[0] > k[1]:
        sig.append("KD低檔黃金交叉")
    if k[0] > 70 and kp[0] >= kp[1] and k[0] < k[1]:
        sig.append("KD高檔死亡交叉")
    if OSC[n - 1] <= 0 < OSC[n]:
        sig.append("MACD翻紅")
    if OSC[n - 1] >= 0 > OSC[n]:
        sig.append("MACD翻綠")
    if R[n - 1] is not None and R[n - 1] < 30 <= r:
        sig.append("RSI超賣反彈")
    if R[n - 1] is not None and R[n - 1] <= 70 < r:
        sig.append("RSI進入過熱")
    if c[n] > max(h[n - 20:n]) and vr > 1.5:
        sig.append("帶量突破20日高")
    if c[n - 1] >= m20[n - 1] and c[n] < m20[n]:
        sig.append("跌破月線")
    if c[n - 1] <= m60[n - 1] and c[n] > m60[n]:
        sig.append("站上季線")
    if c[n - 1] >= m60[n - 1] and c[n] < m60[n]:
        sig.append("跌破季線")
    return {
        "date": px[n]["date"], "close": c[n], "chg": round(chg, 2), "pct": round(chg / c[n - 1] * 100, 2),
        "score": round(score, 1), "ratio": round(ratio, 2), "verdict": verdict, "signals": sig,
        "reasons": [x for x in S if x["score"] != 0],
        "k": round(k[0], 1), "rsi": round(r, 1), "vr": round(vr, 2), "bias": round(bias, 1),
        "ma20": round(m20[n], 2), "ma60": round(m60[n], 2), "inst5": None if inst5 is None else round(inst5),
        "score_raw": score, "rs20": None if rs20 is None else round(rs20, 2),
        "ret20": round((c[n] / c[n - 20] - 1) * 100, 2), "ret60": round((c[n] / c[n - 60] - 1) * 100, 2),
    }


def inst_series(rows, dates):
    by = {}
    for x in rows:
        by[x["date"]] = by.get(x["date"], 0) + (x["buy"] - x["sell"]) / 1000
    return [by[d] for d in dates if d in by]


def main():
    cfg = json.load(open(os.path.join(ROOT, "config.json"), encoding="utf-8"))
    watch = cfg.get("watchlist", [])
    base = cfg.get("universe", [])
    pool_src = "config.json 的 universe"
    if cfg.get("auto_pool", True):
        pool, src = auto_pool(cfg.get("pool_twse", 130), cfg.get("pool_tpex", 20))
        if len(pool) >= 50:
            etfs = [s for s in base if s.startswith("00")]
            base, pool_src = pool + etfs, src + "（每天依成交值自動更新）"
    universe = list(dict.fromkeys(watch + base))
    print("股票池", len(universe), "檔：", pool_src)
    out_path = os.path.join(ROOT, "data", "report.json")
    prev = {}
    if os.path.exists(out_path):
        try:
            old = json.load(open(out_path, encoding="utf-8"))
            prev = {x["id"]: x for x in old.get("watch", []) + old.get("scan", [])}
            prev_date = old.get("date")
        except Exception:
            prev_date = None
    else:
        prev_date = None

    # 開頭的共用資料：額度用完也不要整次失敗，改寫出部分報告
    partial, errors = False, []
    names, splits, tx = {}, {}, []
    try:
        names = {r["stock_id"]: r["stock_name"] for r in get("TaiwanStockInfo")}
        for r in get("TaiwanStockSplitPrice", start_date=ago(400)):
            splits.setdefault(r["stock_id"], []).append(r)
        tx = get("TaiwanStockPrice", data_id="TAIEX", start_date=ago(320))
    except Quota:
        partial = True
        errors.append("一開始就遇到 FinMind 額度用完")
        print("額度用完：股票清單／分割／大盤沒有抓到")
    if not names and prev:
        names = {k: v.get("name", "") for k, v in prev.items()}
    start = ago(200)

    # 大盤
    market = None
    tx_ret20 = None
    if len(tx) > 70:
        a = analyse([dict(r, Trading_Volume=r.get("Trading_Volume", 0) or 1) for r in tx])
        market = {k: a[k] for k in ("date", "close", "chg", "pct", "verdict", "ratio", "ma20", "ma60", "ret20", "ret60", "k", "rsi")}
        market["trend"] = "季線之上" if a["close"] > a["ma60"] else "季線之下"
        closes = [r["close"] for r in tx]
        if len(closes) >= 200:
            ma200 = sum(closes[-200:]) / 200
            market["ma200"] = round(ma200, 2)
            market["gap200"] = round((closes[-1] / ma200 - 1) * 100, 2)
            market["regime"] = "多頭" if closes[-1] > ma200 else "空頭"
        market["series"] = [{"t": r["date"], "c": r["close"]} for r in tx[-120:]]
        market["signals"] = a["signals"]
        tx_ret20 = (tx[-1]["close"] / tx[-21]["close"] - 1) * 100

    # 快取：除權息與月營收不會每天變，存起來省 FinMind 額度
    cache_path = os.path.join(ROOT, "data", "cache.json")
    try:
        cache = json.load(open(cache_path, encoding="utf-8"))
    except Exception:
        cache = {}
    dcache, rcache = cache.setdefault("div", {}), cache.setdefault("rev", {})
    today = datetime.now(TW).strftime("%Y-%m-%d")
    days_since = lambda d: (datetime.strptime(today, "%Y-%m-%d") - datetime.strptime(d, "%Y-%m-%d")).days

    def dividends(sid, px):
        """還原除權息用的資料：7 天內查過、且最近沒有跳空下跌（可能是除息）就用快取。"""
        c = dcache.get(sid)
        recent_gap = any(px[k]["date"] > (c or {}).get("at", "") and float(px[k]["open"]) < float(px[k - 1]["close"]) * 0.99
                         for k in range(max(1, len(px) - 5), len(px)))
        if c and days_since(c["at"]) < 7 and not recent_gap:
            return c["rows"]
        rows = get("TaiwanStockDividendResult", data_id=sid, start_date=ago(220))
        rows = [{k: r.get(k) for k in ("date", "before_price", "after_price")} for r in rows]
        dcache[sid] = {"at": today, "rows": rows}
        fetched.append(sid)
        return rows

    results = {}
    fetched = []
    for i, sid in enumerate(universe):
        try:
            px = get("TaiwanStockPrice", data_id=sid, start_date=start)
            px = adjust([r for r in px if r.get("close")], [], splits.get(sid, []))
            if len(px) < 70:
                print("skip", sid, len(px))
                continue
            div = [d for d in dividends(sid, px) if d["date"] >= start]
        except Quota:
            print("額度用完，停止掃描", sid)
            partial = True
            break
        px = adjust(px, div)
        a = analyse(px)
        a.update(id=sid, name=names.get(sid, ""))
        if div:
            a["adjusted"] = True
        results[sid] = (a, px, None)
        time.sleep(0.4 if TOKEN else 1.0)
    print("除權息今天重新查詢", len(fetched), "檔，其餘用快取")

    # 自選股與今天有訊號的：加上法人資料重算（自選股優先，最多 cfg inst_limit 檔）
    need = [s for s in watch if s in results] + [s for s in results if s not in watch and results[s][0]["signals"]]
    limit = cfg.get("inst_limit", 120)
    if len(need) > limit:
        print("有訊號的股票", len(need), "檔，超過上限", limit)
    for sid in need[:limit]:
        a, px, _ = results[sid]
        try:
            rows = get("TaiwanStockInstitutionalInvestorsBuySell", data_id=sid, start_date=ago(20))
        except Quota:
            partial = True
            break
        if rows:
            b = analyse(px, inst_series(rows, [r["date"] for r in px]))
            b.update({k: a[k] for k in ("id", "name", "rs20", "adjusted") if k in a})
            b["inst"] = True
            results[sid] = (b, px, inst_series(rows, [r["date"] for r in px]))
        time.sleep(0.4 if TOKEN else 1.0)

    # 月營收（ETF 沒有營收）：已經有上個月的就用快取，還沒公布的每天查一次
    y, m = int(today[:4]), int(today[5:7])
    target = f"{y if m > 1 else y - 1}-{(m - 1 or 12):02d}"
    n_rev = 0
    for sid, (a, _, _) in results.items():
        if sid.startswith("0"):
            continue
        c = rcache.get(sid)
        fresh = c and ((c.get("stats") or {}).get("rym", "") >= target or c["at"] == today) and days_since(c["at"]) < 40
        if not fresh:
            try:
                c = {"at": today, "stats": revenue_stats(get("TaiwanStockMonthRevenue", data_id=sid, start_date=ago(520)))}
            except Quota:
                partial = True
                print("額度用完，月營收停在", sid)
                break
            rcache[sid] = c
            n_rev += 1
            time.sleep(0.3 if TOKEN else 1.0)
        if c.get("stats"):
            a.update(c["stats"])
    print("月營收今天重新查詢", n_rev, "檔")
    write_json(cache_path, cache, separators=(",", ":"))

    # 最後用同一套規則（與網頁 score.js 相同）把法人、相對強弱、營收一起算進分數
    for sid, (a, px, inst) in list(results.items()):
        b = analyse(px, inst, tx_ret20, a.get("ryoy"))
        b.update({k: a[k] for k in ("id", "name", "adjusted", "inst", "rym", "rev", "ryoy", "rmom", "ryoy3") if k in a})
        results[sid] = (b, px, inst)

    def with_prev(a):
        p = prev.get(a["id"])
        if p and prev_date and prev_date != a["date"]:
            a["prev_score"], a["prev_verdict"] = p.get("score"), p.get("verdict")
        elif p:
            a["prev_score"], a["prev_verdict"] = p.get("prev_score"), p.get("prev_verdict")
        return a

    watch_out = [with_prev(results[s][0]) for s in watch if s in results]
    scan = [with_prev(a) for s, (a, _, _) in results.items() if s not in watch]
    scan.sort(key=lambda a: (len(a["signals"]) > 0, a["ratio"]), reverse=True)
    if not results and prev:
        # 一檔都沒掃到：保留上一份報告的內容，標明是舊資料
        old["stale_at"] = datetime.now(TW).strftime("%Y-%m-%d %H:%M")  # generated 保留原本的產生時間
        old["partial"], old["stale"], old["errors"] = True, True, errors + ["這次沒有掃到任何股票，內容是上一次的報告"]
        write_json(out_path, old, indent=1)
        print("沒有掃到股票，保留舊報告")
        return
    dates = [a["date"] for a, _, _ in results.values()]
    report = {
        "generated": datetime.now(TW).strftime("%Y-%m-%d %H:%M"),
        "partial": partial,
        "pool": pool_src,
        "errors": errors,
        "date": max(dates) if dates else None,
        "market": market,
        "watch": watch_out,
        "scan": scan,
        "breadth": {
            "up": sum(1 for a, _, _ in results.values() if a["chg"] > 0),
            "down": sum(1 for a, _, _ in results.values() if a["chg"] < 0),
            "bull": sum(1 for a, _, _ in results.values() if a["verdict"] == "偏多"),
            "bear": sum(1 for a, _, _ in results.values() if a["verdict"] == "偏空"),
            "total": len(results),
        },
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    write_json(out_path, report, indent=1)
    print("done", report["date"], len(results), "stocks")


if __name__ == "__main__":
    main()
