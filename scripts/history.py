"""組合回測用的歷史資料，輸出 data/port.json 給網頁的「組合回測」分頁。

做法（去掉事後挑股偏差）：
- 每個月月底，從證交所抓「當天全部上市股票」的收盤價和成交金額（MI_INDEX），
  當月成交值前 200 名就是那個月的股票池；後來下市、變冷門的股票也都在裡面。
- 報酬用收盤價加回除權息（證交所 TWT49U）與股票分割（FinMind TaiwanStockSplitPrice）。
- 月營收（FinMind，逐檔查、存快取）：月底只用「上個月」的營收，因為上個月營收在本月 10 日前已公布，不會偷看未來。
成交：月底收盤後產生訊號，在「下一個交易日的開盤價」買賣（沒有開盤價就用那天收盤價）。
下市：之後的月底再也找不到的股票，標記 dl=1，報酬由網頁決定（預設以最後一個月底價出場，因為多半是合併或收購；−100% 是壓力測試選項）；暫停交易後又恢復的，報酬算到恢復那天。
股票分割存在 data/hist_split.json（只增不減）；查不到又沒有快取時不更新 port.json，避免 0050 一拆四這類事件沒還原。
每次執行的結果（成功或哪裡失敗）寫在 data/hist_status.json，網頁會顯示。
限制：只含上市股票（不含上櫃）；減資沒有還原（單月報酬異常的略過）。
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
MIN_ROWS = 700  # 2010 年起每天實際有 757–1,095 檔上市股票；少於這個數字代表資料不完整
_last_call = [0.0]


class FetchError(Exception):
    """證交所連不上或資料不完整：這次就停，下次排程再補，不默默改抓別天。"""


def load(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def save(path, obj):
    """先寫暫存檔再改名：中途被中斷也不會留下寫一半的 JSON。"""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def clean_tmp():
    """上次被強制中斷（例如 Actions 逾時）可能留下 .tmp，開始前清掉。"""
    for f in os.listdir(D()):
        if f.endswith(".tmp"):
            os.remove(D(f))


class SplitMissing(Exception):
    """股票分割資料查不到，也沒有快取。"""


def split_events(now):
    """股票分割事件：查到就和快取合併（只增不減）；查不到就沿用快取，連快取都沒有才失敗。"""
    cache = load(D("hist_split.json"), None)
    try:
        rows = daily.get("TaiwanStockSplitPrice", start_date=f"{START[0]}-01-01")
    except Exception as e:  # 額度用完（Quota）或其他錯誤
        rows, err = None, e
    if not rows:  # 2010 年以後一定有分割事件，回傳空的就是沒查到
        if cache and cache.get("events"):
            print("⚠️ 這次查不到股票分割，沿用快取（最後更新", cache.get("at"), "）", len(cache["events"]), "筆")
            return cache["events"], "快取 " + str(cache.get("at"))
        raise SplitMissing(f"查不到股票分割資料（{err if rows is None else '回傳空的'}），也沒有快取")
    merged = {(e[0], e[1]): e for e in (cache or {}).get("events", [])}
    for r in rows:
        if r.get("before_price") and r.get("after_price") and r["after_price"] != r["before_price"]:
            merged[(r["date"], r["stock_id"])] = [r["date"], r["stock_id"], float(r["before_price"]), float(r["after_price"])]
    ev = [merged[k] for k in sorted(merged)]
    at = now.strftime("%Y-%m-%d")
    if not cache or cache.get("events") != ev:  # 有新事件才重寫，at＝最後一次有變動的日期
        save(D("hist_split.json"), {"at": at, "events": ev})
    return ev, at


def sanity(out, allow=()):
    """明顯的資料錯誤：0050 單月報酬低於 −30%（2008 年金融海嘯最差的一個月也沒這麼慘），
    幾乎一定是分割或減資沒還原。回傳問題清單。
    allow：確認是真的大跌、要放行的月底日期（手動執行時填 allow_months，例如 2025-05-29）。"""
    bad = []
    for d, r in zip(out["months"], out["b50"]):
        if r is not None and r < -30 and d not in allow:
            bad.append(f"0050 在 {d} 之後一個月報酬 {r}%，資料可能少了股票分割"
                       f"（先查 data/hist_split.json；確認是真的大跌，手動執行時在 allow_months 填 {d} 放行）")
    return bad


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
    """回傳 {代號: [名稱, 收盤價, 成交金額, 開盤價]}；新舊兩種格式都支援。"""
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
        io = f.index("開盤價") if "開盤價" in f else None
        for row in t.get("data") or []:
            sid = str(row[ic]).strip()
            if not (len(sid) == 4 and sid.isdigit()):
                continue
            close = daily.num(row[ip])
            if close > 0:
                out[sid] = [str(row[iname]).strip(), close, daily.num(row[iv]), daily.num(row[io]) if io is not None else 0.0]
    return out


def mi_index(d):
    """抓某一天的全市場行情。連線錯誤重試 3 次，還是失敗就丟出 FetchError。
    回傳 None 代表那天沒有開市（證交所回「沒有符合條件的資料」）。"""
    url = f"https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d:%Y%m%d}&type=ALLBUT0999&response=json"
    err = None
    for k in range(3):
        try:
            j = twse(url)
            break
        except Exception as e:  # 連線錯誤、HTTP 錯誤、回應不是 JSON
            err = e
            time.sleep(5 * (k + 1))
    else:
        raise FetchError(f"{d} 連不到證交所（重試 3 次）：{err}")
    if j.get("stat") != "OK":
        return None
    rows = parse_mi_index(j)
    if len(rows) < MIN_ROWS:
        raise FetchError(f"{d} 只有 {len(rows)} 檔，少於 {MIN_ROWS}，資料可能不完整")
    return rows


def snapshot(y, m):
    """當月最後一個交易日的全市場資料（往前找沒開市的日子）。"""
    d = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
    for _ in range(12):
        if d.weekday() < 5:
            rows = mi_index(d)
            if rows:
                return d.isoformat(), rows
        d -= timedelta(days=1)
    raise FetchError(f"{y}-{m:02d} 最後 12 天都沒有行情")


def next_day(date_str):
    """月底之後的下一個交易日：回傳 (日期, {代號: [開盤, 收盤]})。"""
    d = date.fromisoformat(date_str) + timedelta(days=1)
    for _ in range(12):
        if d > date.today():
            return None, None  # 還沒到：下次再抓
        if d.weekday() < 5:
            rows = mi_index(d)
            if rows:
                return d.isoformat(), {k: [v[3], v[1]] for k, v in rows.items()}
        d += timedelta(days=1)
    raise FetchError(f"{date_str} 之後 12 天都沒有行情")


def revenue_todo(seen, rev, now, budget, listed=None):
    """這次要抓月營收的股票（最多 budget 檔）。
    優先：舊快取（只有 2018 年以後、缺 from）→ 沒有資料 → 還沒有上個月營收、3 天內沒查過的
    → 很久沒更新（最新營收比目標月份舊 4 個月以上，或第一次抓回空的）但還在上市的，每 30 天重試一次。
    很久沒更新、而且最新月底快照裡已經沒有這檔股票（下市或合併）的，就不再抓。
    listed：最新月底快照裡的股票代號；None 表示不知道，當作都還在上市。"""
    target = "%d-%02d" % prev_month(now.year, now.month)
    dead = "%d-%02d" % prev_month(now.year, now.month, 4)
    recent = (now - timedelta(days=3)).strftime("%Y-%m-%d")
    month_ago = (now - timedelta(days=30)).strftime("%Y-%m-%d")

    def rank(s):
        c = rev.get(s)
        if not c:
            return 1
        if c.get("from", "2018-01") > "2009-01":
            return 0
        last = max(c.get("m") or {"0000-00": 0})
        if last >= target or c.get("at", "") >= recent:
            return None
        if last < dead:
            if listed is not None and s not in listed:
                return None
            return 3 if c.get("at", "") < month_ago else None
        return 2

    pri = {s: rank(s) for s in seen}
    return sorted((s for s, r in pri.items() if r is not None), key=lambda s: (pri[s], s))[: max(0, int(budget))]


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

    def adj(sid, a, b):
        f = 1.0
        for d, fac in ev.get(sid, []):
            if a < d <= b:
                f *= fac
        return f

    def sig(i, sid):
        """訊號用：月底收盤到下個月底收盤（算動能、波動；不能偷看隔天）。"""
        if i >= T - 1 or sid not in px[i] or sid not in px[i + 1]:
            return None
        r = px[i + 1][sid][1] / px[i][sid][1] * adj(sid, dates[i], dates[i + 1]) - 1
        return r if -0.95 < r < 5 else None

    # 成交價：月底之後下一個交易日的開盤價（沒開盤價用收盤；沒有那天的資料就退回月底收盤）
    ex = [snaps[k].get("exec") for k in chain]
    exd = [e["date"] if e else dates[i] for i, e in enumerate(ex)]
    fallback = sum(1 for e in ex if not e)

    def price(i, sid):
        e = ex[i]
        if e and sid in e["px"]:
            o, c = e["px"][sid]
            return o if o > 0 else c
        if sid in px[i]:
            return px[i][sid][1]
        return None

    DL = [set() for _ in range(T)]

    def fwd(i, sid):
        """交易用：這次成交價到下次成交價。下市（之後再也找不到）回傳 None 並記在 DL。"""
        if i >= T - 1 or sid not in px[i]:
            return None
        p0 = price(i, sid)
        for k in range(i + 1, T):
            p1 = price(k, sid)
            if p1:
                r = p1 / p0 * adj(sid, exd[i], exd[k]) - 1  # 暫停交易後恢復：報酬算到恢復那次
                return r if -0.95 < r < 5 else None
        if not any(sid in px[k] for k in range(i + 1, T)):
            DL[i].add(sid)
        return None

    S = [{sid: sig(i, sid) for sid in px[i]} for i in range(T)]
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
            r = S[t].get(sid)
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
                      pct(momentum(i, s, 12)), pct(vol12(i, s)), pct(ryoy(i, s)), 1 if s in DL[i] else 0])
            names[s] = px[i][s][0]
        rows.append(R)
        top = [r for r in R if r[1] <= TOP]
        cover.append(round(sum(1 for r in top if r[7] is not None) / max(1, len(top)), 2))
    return {
        "generated": today or datetime.now(daily.TW).strftime("%Y-%m-%d %H:%M"),
        "months": dates, "rows": rows, "names": names, "rev_cover": cover,
        "b50": [pct(F[i].get("0050")) for i in range(T)],
        "gaps": gaps,
        "exec": "next_open", "exec_fallback": fallback,
        "fields": ["代號", "成交值排名", "到下次成交的報酬%（隔天開盤成交）", "近3月%", "近6月%", "近12月%", "月波動%", "營收年增%", "之後下市"],
    }


def main():
    os.makedirs(D(), exist_ok=True)
    clean_tmp()
    snaps = load(D("hist_snap.json"), {})
    now = datetime.now(daily.TW)
    last = prev_month(now.year, now.month)
    fetched = 0
    errors = []
    try:
        for y, m in month_iter(*START, *last):
            k = f"{y}-{m:02d}"
            if k in snaps:
                continue
            d, rows = snapshot(y, m)
            snaps[k] = {"date": d, "px": rows}
            fetched += 1
            if fetched % 12 == 0:
                save(D("hist_snap.json"), snaps)
    except FetchError as e:
        errors.append(str(e))
        print("⚠️ 月底快照中斷：", e)
    save(D("hist_snap.json"), snaps)
    print("月底快照", len(snaps), "個月，本次新增", fetched)
    nx = 0
    try:
        for k in sorted(snaps):
            if snaps[k].get("exec"):
                continue
            d, rows = next_day(snaps[k]["date"])
            if rows:
                snaps[k]["exec"] = {"date": d, "px": rows}
                nx += 1
                if nx % 12 == 0:
                    save(D("hist_snap.json"), snaps)
    except FetchError as e:
        errors.append(str(e))
        print("⚠️ 隔天行情中斷：", e)
    save(D("hist_snap.json"), snaps)
    print("隔天開盤成交價，本次新增", nx, "個月")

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
    split_ok, split_at = True, None
    try:
        sp, split_at = split_events(now)
        events += sp
    except SplitMissing as e:
        split_ok = False
        errors.append(str(e))
        print("⚠️", e)

    # 月營收：曾經進過股票池的股票，每次最多查 budget 檔
    rev = load(D("hist_rev.json"), {})
    seen = set()
    for k in snaps:
        p = snaps[k]["px"]
        top = sorted((s for s in p if not s.startswith("0")), key=lambda s: p[s][2], reverse=True)[:TOP]
        seen.update(top)
    today = now.strftime("%Y-%m-%d")
    listed = set(snaps[max(snaps)]["px"]) if snaps else None
    todo = revenue_todo(seen, rev, now, os.environ.get("REV_BUDGET") or 60, listed)
    print("月營收這次要抓", len(todo), "檔")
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

    wrote = False
    if len(snaps) >= 14 and split_ok:
        out = build(snaps, events, rev)
        allow = [x.strip() for x in (os.environ.get("SANITY_ALLOW") or "").split(",") if x.strip()]
        bad = sanity(out, allow)
        if bad:
            errors += bad
            print("⚠️ 資料檢查沒過，不更新 port.json：", bad)
            out = None
    else:
        out = None
        if not split_ok:
            print("⚠️ 沒有股票分割資料，不更新 port.json（沿用上一版）")
    if out:
        out["errors"] = errors
        old = load(D("port.json"), {})
        same = {k: v for k, v in old.items() if k != "generated"} == {k: v for k, v in out.items() if k != "generated"}  # port.json 不放任何「每次執行都會變」的欄位
        if same:
            print("port.json 內容沒有變，不重寫（避免 git 歷史每天多一份）")
        else:
            save(D("port.json"), out)
            wrote = True
            print("port.json：", out["months"][0], "到", out["months"][-1], len(out["months"]), "個月")
    # 這次執行的結果，網頁「組合回測」分頁會顯示
    save(D("hist_status.json"), {"at": now.strftime("%Y-%m-%d %H:%M"), "ok": not errors, "errors": errors,
                                  "port_updated": wrote, "split_at": split_at})
    if errors:
        raise SystemExit("組合回測資料有問題：" + "；".join(errors) + "（已抓到的已存檔，下次排程會接著補）")


def status(**kw):
    save(D("hist_status.json"), {"at": datetime.now(daily.TW).strftime("%Y-%m-%d %H:%M"), **kw})


def run():
    """包住 main()：開始時先把狀態標成「執行中」，中途出現沒處理的錯誤或被中止（逾時），
    狀態就會留下錯誤訊息，網頁會警告，不會還是上一次的 ok。"""
    import signal
    os.makedirs(D(), exist_ok=True)
    status(ok=False, running=True, errors=["上一次更新沒有正常結束（可能逾時或被中止），結果可能不完整"], port_updated=False)

    def stop(sig, frame):
        raise KeyboardInterrupt(f"收到中止訊號 {sig}（可能是 Actions 逾時）")
    signal.signal(signal.SIGTERM, stop)
    try:
        main()
    except SystemExit:
        raise  # main() 自己已經寫好狀態
    except BaseException as e:
        status(ok=False, errors=[f"程式中途停止：{type(e).__name__}: {e}"], port_updated=False)
        raise


if __name__ == "__main__":
    run()
