/* ETF-Tracker 数据访问层：从 /api/v1/* 加载真实数据。
 * 页面加载时一次性预取全部数据，之后 DAO 方法同步返回，保持 app.js 的调用方式不变。
 * 数据所属日期、来源、抓取时间由 /api/v1/meta 提供。 */
(function () {
  'use strict';

  var state = { ready: false, error: null, data: {} };
  var DTO = null;

  function get(url) {
    return fetch(url).then(function (r) {
      if (!r.ok) throw new Error(url + ' → HTTP ' + r.status);
      return r.json();
    });
  }

  /* 预取：meta、持仓池、池级序列、每只 ETF 的份额/净值/流量 */
  function preload() {
    var poolP = get('/api/v1/pool');
    return Promise.all([get('/api/v1/meta'), poolP, get('/api/v1/pool/volume?n=260'), get('/api/v1/pool/flow?n=260'),
      get('/api/v1/pool/minute?day_offset=0'), get('/api/v1/runs?limit=40')])
      .then(function (r) {
        var meta = r[0], pool = r[1], d = r[2], f = r[3], m = r[4], runs = r[5];
        state.data.meta = meta; state.data.pool = pool; state.data.runs = runs;
        state.data.poolDaily = {}; state.data.poolDaily[260] = d;
        state.data.poolFlow = f; state.data.poolMinute = { 0: m };
        var per = pool.items.map(function (e) { return e.code; }).map(function (c) {
          return Promise.all([get('/api/v1/instruments/' + c + '/share-nav'), get('/api/v1/instruments/' + c + '/flow'),
            get('/api/v1/instruments/' + c + '/bars?n=260')])
            .then(function (x) {
              state.data['shareNav:' + c] = x[0]; state.data['flow:' + c] = x[1]; state.data['bars:' + c] = x[2];
            });
        });
        return Promise.all(per).then(function () { state.ready = true; });
      })
      .catch(function (e) { state.error = String(e && e.message || e); throw e; });
  }

  function require_() {
    if (!state.ready) throw new Error('数据尚未加载');
    return state.data;
  }

  function build() {
    var D = state.data;
    var pool = D.pool.items;
    var codes = pool.map(function (e) { return e.code; });
    var holderKeys = Object.keys(D.pool.holders || {});
    var DAO = {
      label: '真实数据', isMock: false, asOf: D.meta.asOf, fetchedAt: D.meta.fetchedAt, source: D.meta.source,
      expectedDate: D.meta.expectedDate, staleDays: D.meta.staleDays, staleLevel: D.meta.staleLevel,
      holderNames: D.pool.holders || {}, holderKeys: holderKeys,
      tradingDates: function () { return D.poolDaily[260].dates.slice(); },
      listPool: function () {
        return pool.map(function (e) { return { code: e.code, name: e.name, index: e.index, holders: e.holders }; });
      },
      indexOrder: function () { return D.pool.indexOrder.slice(); },

      poolDaily: function (n) {
        n = n || 60;
        var full = D.poolDaily[260];
        var len = Math.min(n, full.dates.length), from = full.dates.length - len;
        var k = Object.keys(full.byIndex), byVol = {};
        k.forEach(function (key) { byVol[key] = []; });
        for (var i = 0; i < len; i++) {
          var date = full.dates[from + i], sums = {};
          k.forEach(function (key) { sums[key] = 0; });
          pool.forEach(function (e) {
            var bd = D['bars:' + e.code];
            if (!bd) return;
            var pos = bd.dates.indexOf(date);
            if (pos >= 0) sums[e.index] += bd.bars[pos].volume || 0;
          });
          k.forEach(function (key) { byVol[key].push(Math.round(sums[key] * 10) / 10); });
        }
        return { label: full.label, dates: full.dates.slice(from), volume: full.volume.slice(from), amount: full.amount.slice(from),
          byIndex: k.reduce(function (o, key) { o[key] = full.byIndex[key].slice(from); return o; }, {}),
          byVolumeIndex: byVol, count: full.count };
      },
      poolMinute: function (off) {
        off = Math.max(0, Math.min(4, off || 0));
        if (D.poolMinute[off]) return D.poolMinute[off];
        return { label: '未加载', date: null, bars: [], count: 0 };
      },
      poolFlow: function (n) {
        n = n || 60;
        return { label: D.poolFlow.label, dates: D.poolFlow.dates.slice(-n), flow: D.poolFlow.flow.slice(-n),
          cover: D.poolFlow.cover.slice(-n), count: D.poolFlow.count, retainFrom: D.poolFlow.retainFrom };
      },

      quote: function (code) {
        var e = pool.filter(function (x) { return x.code === code; })[0];
        return e ? e.quote : { code: code, price: null, pct: null, volume: null, amount: null };
      },
      dailyBars: function (code, n) {
        n = n || 60;
        var full = D['bars:' + code] || { label: 'no_data', dates: [], bars: [] };
        if (!full.dates.length) return { label: full.label, dates: [], bars: [] };
        var k = Math.min(n, full.dates.length), i = full.dates.length - k;
        return { label: full.label, dates: full.dates.slice(i), bars: full.bars.slice(i) };
      },
      minuteBars: function (code, off) { return { code: code, bars: [] }; },
      shareNav: function (code) { return D['shareNav:' + code] || { dates: [], shares: [], nav: [] }; },
      flow: function (code) { return D['flow:' + code] || { dates: [], flow: [], today: { value: null, days: 0 }, d20: { value: null, days: 0 } }; },
      ingestRuns: function () {
        return D.runs.items.map(function (r) {
          var names = { daily_bars: '持仓池 ETF 日线行情', minute_bars: '持仓池 ETF 分钟线', quotes: '盘中快照', shares: '沪深 ETF 份额（盘后）',
            navs: 'ETF 单位净值', recompute_flow: '净申赎重算' };
          var st = { ok: 'ok', partial: 'partial', pending: 'pending', failed: 'failed' };
          return { job: names[r.job] || r.job, source: r.source, target: r.target_date, status: st[r.status] || r.status, rows: r.rows,
            note: r.note || '', startedAt: r.started_at, finishedAt: r.finished_at };
        });
      }
    };
    return DAO;
  }

  window.DAO = {
    label: '加载中', asOf: null,
    /* app.js 启动时调用：返回 Promise，完成后 window.DAO 被替换为真实 DAO */
    preload: function () {
      return preload().then(function () { window.DAO = build(); return window.DAO; });
    },
    getError: function () { return state.error; }
  };
})();
