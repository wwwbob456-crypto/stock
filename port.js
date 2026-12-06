// 組合回測的計算（網頁「組合回測」分頁用）。和畫面分開，才能用 tests/test_port.py 自動測試。
// D 是 data/port.json：months[i]＝第 i 個月底日期；rows[i]＝那個月的股票
//   [代號, 成交值排名, 到下次成交的報酬%, 近3月%, 近6月%, 近12月%, 月波動%, 營收年增%, 之後下市(0/1)]
(function (root) {
  const PF = { m3: 3, m6: 4, m12: 5, vol: 6, rev: 7 };
  const FEE = 0.001425, TAX = 0.003, ETAX = 0.001, K = '__0050';

  // 第 i 個月底依設定 o 選出的股票
  function pickAt(D, i, o) {
    const pool = D.rows[i].filter(r => r[1] <= o.pool); let c;
    if (o.f === 'tv') c = pool.slice().sort((a, b) => a[1] - b[1]);
    else { const k = PF[o.f]; c = pool.filter(r => r[k] != null).sort((a, b) => o.f === 'vol' ? a[k] - b[k] : b[k] - a[k]) }
    return c.slice(0, o.n);
  }

  // 區間統計。arr＝每個月 {t:月底, a:策略, b:0050, c:同池平均} 的報酬；start＝區間開始的月底日期
  // 「輸 0050 的年數」只算 12 個月都在區間裡的完整年度；不完整的年度另外列在 partial
  function per(arr, start) {
    const g = k => { let v = 1, pk = 1, mdd = 0; arr.forEach(x => { v *= 1 + x[k]; pk = Math.max(pk, v); mdd = Math.min(mdd, v / pk - 1) });
      const yrs = (new Date(arr[arr.length - 1].t) - new Date(start)) / 31557600000; return { tot: (v - 1) * 100, cagr: (Math.pow(v, 1 / yrs) - 1) * 100, mdd: mdd * 100 } };
    const ys = {}; arr.forEach(x => { const y = x.t.slice(0, 4); const e = (ys[y] ??= { a: 1, b: 1, n: 0, from: x.t, to: x.t }); e.a *= 1 + x.a; e.b *= 1 + x.b; e.n++; e.to = x.t });
    const full = Object.entries(ys).filter(([, e]) => e.n === 12);
    return { A: g('a'), B: g('b'), P: g('c'), start, end: arr[arr.length - 1].t,
      lost: full.filter(([, e]) => e.a < e.b).length, years: full.length, lostYears: full.filter(([, e]) => e.a < e.b).map(([y]) => y),
      partial: Object.entries(ys).filter(([, e]) => e.n < 12).map(([y, e]) => ({ y, from: +e.from.slice(5, 7), to: +e.to.slice(5, 7), a: e.a, b: e.b })) };
  }

  // o：{pool, f, n, reb(1|3), cap, from(年), core(0~1), cash50(bool), dl(下市報酬，0 或 -1)}
  function runPort(D, o) {
    const T = D.months.length;
    let s = D.months.findIndex(d => d.slice(0, 4) >= o.from); if (s < 0) return null;
    while (s < T - 1 && pickAt(D, s, o).length < o.n) s++;
    if (s >= T - 2) return null;
    let eq = 1, e50 = 1, eP = 1, w = {}, cost = 0, sold = 0, nreb = 0, keep = 1, dlHit = 0; const C = [{ t: D.months[s], a: 1, b: 1, c: 1 }], yr = {}, M = [];
    for (let i = s; i < T - 1; i++) {
      // r[2]＝到下次成交（隔天開盤）的報酬；r[8]＝之後下市，報酬用選項 o.dl
      const b = (D.b50[i] ?? 0) / 100, fm = {}, gone = {};
      D.rows[i].forEach(r => { fm[r[0]] = r[2] != null ? r[2] / 100 : r[8] ? o.dl : 0; if (r[8]) gone[r[0]] = 1 }); fm[K] = b; let c = 0;
      if ((i - s) % o.reb === 0) {
        // 衛星（策略選股）占 1-core；沒分配到的錢（單檔上限、選不滿）留現金或放 0050
        const pick = pickAt(D, i, o), sat = 1 - o.core, wt = pick.length ? Math.min(1 / pick.length, o.cap) * sat : 0, tg = {}; pick.forEach(r => tg[r[0]] = wt);
        const k50 = o.core + (o.cash50 ? sat - wt * pick.length : 0); if (k50 > 1e-9) tg[K] = k50;
        new Set([...Object.keys(w), ...Object.keys(tg)]).forEach(k => { const d = (tg[k] || 0) - (w[k] || 0); if (d > 0) c += d * FEE; else { c += -d * (FEE + (k === K ? ETAX : TAX)); if (k !== K) sold += -d } });
        cost += c; keep *= 1 - c; nreb++; w = tg;
      }
      for (const k in w) if (gone[k] && w[k] > 0) dlHit++;
      let R = 0; for (const k in w) R += w[k] * (fm[k] || 0);
      for (const k in w) w[k] = w[k] * (1 + (fm[k] || 0)) / (1 + R);
      const mA = (1 - c) * (1 + R);
      const pr = D.rows[i].filter(r => r[1] <= o.pool && (r[2] != null || r[8])), pR = pr.reduce((a, r) => a + fm[r[0]], 0) / Math.max(1, pr.length);
      eq *= mA; e50 *= 1 + b; eP *= 1 + pR; C.push({ t: D.months[i + 1], a: eq, b: e50, c: eP }); M.push({ t: D.months[i + 1], a: mA - 1, b, c: pR });
      const y = D.months[i + 1].slice(0, 4); (yr[y] ??= [1, 1, 1]); yr[y][0] *= mA; yr[y][1] *= 1 + b; yr[y][2] *= 1 + pR;
    }
    const all = per(M, D.months[s]);
    const ex = M.map(x => x.a - x.b), mu = ex.reduce((a, x) => a + x, 0) / ex.length, sd = Math.sqrt(ex.reduce((a, x) => a + (x - mu) ** 2, 0) / (ex.length - 1)), tstat = mu / (sd / Math.sqrt(ex.length));
    const r3 = M.length > 36 ? per(M.slice(-36), M[M.length - 37].t) : null;
    // 分段：起點到 2018、2019 到最後；起點在 2019 以後就只有一段，標實際起點
    const periods = [], cut = M.findIndex(x => x.t >= '2019-01'), y0 = D.months[s].slice(0, 4), yN = M[M.length - 1].t.slice(0, 4);
    if (cut > 0) periods.push([`${y0}–2018`, per(M.slice(0, cut), D.months[s])]);
    if (cut >= 0) periods.push([`${cut > 0 ? '2019' : M[0].t.slice(0, 4)}–${yN}`, per(M.slice(cut), cut > 0 ? M[cut - 1].t : D.months[s])]);
    return { C, s, dlHit, A: all.A, B: all.B, P: all.P, lost: all.lost, years: all.years, lostYears: all.lostYears, partial: all.partial, tstat, r3, periods,
      cost: cost * 100, avgCost: cost / nreb * 100, drag: (1 - keep) * 100, nreb, turn: sold / nreb * 100, yr, months: M.length };
  }

  // 判定：win＝年化較高、每月超額報酬 t≥2、最大回落不比 0050 深超過 10 點、輸 0050 的完整年度不超過一半
  function judge(R) {
    const higher = R.A.cagr > R.B.cagr;
    const why = [];
    if (!(R.tstat >= 2)) why.push({ k: 'sig', t: R.tstat });
    if (!(R.A.mdd >= R.B.mdd - 10)) why.push({ k: 'mdd', d: R.B.mdd - R.A.mdd });
    if (!(R.lost <= R.years / 2)) why.push({ k: 'yrs', lost: R.lost, years: R.years });
    return { level: !higher ? 'lose' : why.length ? 'mixed' : 'win', why, diff: R.A.cagr - R.B.cagr };
  }

  // 最後一年沒滿 12 個月時加註「截至 N 月」
  function yearTag(lastMonth) {
    const pm = +lastMonth.slice(5, 7), py = pm < 12 ? lastMonth.slice(0, 4) : null;
    return y => y === py ? `${y}（截至 ${pm} 月）` : y;
  }

  const api = { PF, pickAt, runPort, judge, yearTag, per };
  if (typeof module !== 'undefined') module.exports = api; else root.PORT = api;
})(this);
