// 綜合判讀的評分規則：網頁（個股分析、持股速算）用這個檔案；scripts/daily.py 的 analyse() 是同一套規則的 Python 版。
// 兩邊是否一致由 tests/test_parity.py 自動比對（每天掃描前在 GitHub Actions 執行）。
(function (root) {
  const sma = (a, n) => { let s = 0; return a.map((x, i) => { s += x; if (i >= n) s -= a[i - n]; return i >= n - 1 ? s / n : null }) };
  const ema = (a, n) => { const k = 2 / (n + 1); let e = null; return a.map(x => (e = e === null ? x : x * k + e * (1 - k))) };
  function kd(h, l, c, n = 9) {
    let K = 50, D = 50;
    return c.map((x, i) => {
      const s = Math.max(0, i - n + 1), hh = Math.max(...h.slice(s, i + 1)), ll = Math.min(...l.slice(s, i + 1));
      const rsv = hh === ll ? 50 : (x - ll) / (hh - ll) * 100;
      K = K * 2 / 3 + rsv / 3; D = D * 2 / 3 + K / 3; return { K, D };
    });
  }
  function rsi(c, n = 14) {
    let g = 0, l = 0; const out = [null];
    for (let i = 1; i < c.length; i++) {
      const d = c[i] - c[i - 1], up = Math.max(d, 0), dn = Math.max(-d, 0);
      if (i <= n) { g += up / n; l += dn / n; out.push(i < n ? null : 100 - 100 / (1 + g / (l || 1e-9))) }
      else { g = (g * (n - 1) + up) / n; l = (l * (n - 1) + dn) / n; out.push(100 - 100 / (1 + g / (l || 1e-9))) }
    }
    return out;
  }
  function macdOsc(c) { const a = ema(c, 12), b = ema(c, 26), dif = a.map((x, i) => x - b[i]), sig = ema(dif, 9); return dif.map((x, i) => x - sig[i]) }

  // c/h/l：收盤、最高、最低；v：成交量（張，不要四捨五入）
  // 可選：inst5 近 5 日法人合計（張）、rs20 近 20 日報酬減大盤（百分點）、ryoy 最新月營收年增率（%）
  function scoreCore({ c, h, l, v, inst5 = null, rs20 = null, ryoy = null }) {
    const n = c.length - 1, S = [];
    const add = (key, name, score) => S.push({ key, name, score });
    const m5 = sma(c, 5), m20 = sma(c, 20), m60 = sma(c, 60), vm20 = sma(v, 20), K = kd(h, l, c), R = rsi(c), O = macdOsc(c);
    const bull = m5[n] > m20[n] && m20[n] > m60[n], bear = m5[n] < m20[n] && m20[n] < m60[n];
    add('ma', '均線', bull ? 2 : bear ? -2 : 0);
    add('ma60', '季線', c[n] > m60[n] ? 1 : -1);
    const k = K[n], kp = K[n - 1]; let ks = 0;
    if (kp.K <= kp.D && k.K > k.D) ks = 1; else if (kp.K >= kp.D && k.K < k.D) ks = -1;
    if (k.K > 80) ks -= 0.5; else if (k.K < 20) ks += 0.5;
    add('kd', 'KD', ks);
    const r = R[n];
    add('rsi', 'RSI', r > 70 ? -1 : r < 30 ? 1 : r > 50 ? 0.5 : -0.5);
    add('macd', 'MACD', O[n] > 0 ? (O[n] > O[n - 1] ? 1 : 0.5) : (O[n] < O[n - 1] ? -1 : -0.5));
    let sd = 0; for (let i = n - 19; i <= n; i++) sd += (c[i] - m20[n]) ** 2; sd = Math.sqrt(sd / 20);
    const up = m20[n] + 2 * sd, lo = m20[n] - 2 * sd, pos = up > lo ? (c[n] - lo) / (up - lo) : 0.5;
    add('boll', '布林', pos > 1 ? -0.5 : pos < 0 ? 0.5 : 0);
    const vr = vm20[n] ? v[n] / vm20[n] : 1, chg = c[n] - c[n - 1];
    add('vol', '成交量', vr > 1.5 ? (chg >= 0 ? 1 : -1) : 0);
    const bias = (c[n] - m20[n]) / m20[n] * 100;
    add('bias', '乖離率', bias > 10 ? -1 : bias < -10 ? 1 : 0);
    if (inst5 != null) add('inst', '法人', inst5 > 0 ? 1 : inst5 < 0 ? -1 : 0);
    if (rs20 != null) add('rs', '相對強弱', rs20 > 3 ? 1 : rs20 < -3 ? -1 : 0);
    if (ryoy != null) add('rev', '營收', ryoy > 15 ? 1 : ryoy < -10 ? -1 : ryoy > 0 ? 0.5 : -0.5);
    const score = S.reduce((a, x) => a + x.score, 0), ratio = Math.max(-1, Math.min(1, score / (S.length * 1.5)));
    return { S, score, ratio, verdict: ratio > 0.25 ? '偏多' : ratio < -0.25 ? '偏空' : '中性',
      vals: { m5: m5[n], m20: m20[n], m60: m60[n], K: k.K, D: k.D, rsi: r, osc: O[n], oscPrev: O[n - 1], pos, vr, bias } };
  }
  const api = { scoreCore, sma, ema, kd, rsi, macdOsc };
  if (typeof module !== 'undefined') module.exports = api; else root.SCORE = api;
})(this);
