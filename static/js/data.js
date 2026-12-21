/* ETF-Tracker 数据访问层：从 /api/v1/* 加载真实数据。
 * 页面加载时一次性预取全部数据，之后 DAO 方法同步返回，保持 app.js 的调用方式不变。
 * 数据所属日期、来源、抓取时间由 /api/v1/meta 提供。 */
/** 封装请求状态和缓存，向看板提供预加载入口。 */
(function () {
  'use strict';

  var state = { ready: false, error: null, data: {} };
  var DTO = null;

  /** 请求 JSON 资源，非成功状态交给统一错误处理。 */
  function get(url) {
    return fetch(url).then(/* 检查响应状态后解析 JSON */ function (r) {
      if (!r.ok) throw new Error(url + ' → HTTP ' + r.status);
      return r.json();
    });
  }

  /* 预取：meta、持仓池、池级序列、每只 ETF 的份额/净值/流量 */
  /** 先加载池级数据，再并发获取各基金序列，返回整体加载进度的 Promise。 */
  function preload() {
    var poolP = get('/api/v1/pool');
    return Promise.all([get('/api/v1/meta'), poolP, get('/api/v1/pool/volume?n=260'), get('/api/v1/pool/flow?n=260'),
      get('/api/v1/pool/minute?day_offset=0'), get('/api/v1/runs?limit=40')])
      .then(/* 按请求顺序解包结果并建立池级缓存 */ function (r) {
        var meta = r[0], pool = r[1], d = r[2], f = r[3], m = r[4], runs = r[5];
        state.data.meta = meta; state.data.pool = pool; state.data.runs = runs;
        state.data.poolDaily = {}; state.data.poolDaily[260] = d;
        state.data.poolFlow = f; state.data.poolMinute = { 0: m };
        var per = pool.items.map(/* 提取需要预取的基金代码 */ function (e) { return e.code; }).map(/* 并行加载本基金的份额净值、申赎和日线 */ function (c) {
          return Promise.all([get('/api/v1/instruments/' + c + '/share-nav'), get('/api/v1/instruments/' + c + '/flow'),
            get('/api/v1/instruments/' + c + '/bars?n=260')])
            .then(/* 按代码保存三组返回值 */ function (x) {
              state.data['shareNav:' + c] = x[0]; state.data['flow:' + c] = x[1]; state.data['bars:' + c] = x[2];
            });
        });
        return Promise.all(per).then(/* 所有基金数据齐备后才允许同步读取 */ function () { state.ready = true; });
      })
      .catch(/* 保存错误信息并继续向上抛出 */ function (e) { state.error = String(e && e.message || e); throw e; });
  }

  /** 数据未就绪时抛出异常，否则返回缓存。 */
  function require_() {
    if (!state.ready) throw new Error('数据尚未加载');
    return state.data;
  }

  /** 将预加载结果封装为看板使用的同步查询接口。 */
  function build() {
    var D = state.data;
    var pool = D.pool.items;
    var codes = pool.map(/* 提取池内代码 */ function (e) { return e.code; });
    var holderKeys = Object.keys(D.pool.holders || {});
    var DAO = {
      label: '真实数据', isMock: false, asOf: D.meta.asOf, fetchedAt: D.meta.fetchedAt, source: D.meta.source,
      expectedDate: D.meta.expectedDate, staleDays: D.meta.staleDays, staleLevel: D.meta.staleLevel,
      holderNames: D.pool.holders || {}, holderKeys: holderKeys,
      /** 返回缓存日线的日期列表。 */
      tradingDates: function () { return D.poolDaily[260].dates.slice(); },
      /** 返回持仓池的基础信息列表。 */
      listPool: function () {
        return pool.map(/* 提取基金标识与披露信息 */ function (e) { return { code: e.code, name: e.name, index: e.index, holders: e.holders }; });
      },
      /** 复制指数展示顺序，避免调用方修改缓存。 */
      indexOrder: function () { return D.pool.indexOrder.slice(); },

      /** 截取最近 n 日成交量额，并按日期从各基金日线汇总指数成交量。 */
      poolDaily: function (n) {
        n = n || 60;
        var full = D.poolDaily[260];
        var len = Math.min(n, full.dates.length), from = full.dates.length - len;
        var k = Object.keys(full.byIndex), byVol = {};
        k.forEach(/* 为每个指数创建独立序列 */ function (key) { byVol[key] = []; });
        for (var i = 0; i < len; i++) {
          var date = full.dates[from + i], sums = {};
          k.forEach(/* 每个交易日重新累计各指数成交量 */ function (key) { sums[key] = 0; });
          pool.forEach(/* 按日期匹配单只基金日线后计入所属指数 */ function (e) {
            var bd = D['bars:' + e.code];
            if (!bd) return;
            // 基金的历史长度和缺口可能不同，按日期对齐才能避免错位汇总。
            var pos = bd.dates.indexOf(date);
            if (pos >= 0) sums[e.index] += bd.bars[pos].volume || 0;
          });
          k.forEach(/* 将当日合计按一位小数追加到序列 */ function (key) { byVol[key].push(Math.round(sums[key] * 10) / 10); });
        }
        return { label: full.label, dates: full.dates.slice(from), volume: full.volume.slice(from), amount: full.amount.slice(from),
          byIndex: k.reduce(/* 用相同起点截取各指数成交额 */ function (o, key) { o[key] = full.byIndex[key].slice(from); return o; }, {}),
          byVolumeIndex: byVol, count: full.count };
      },
      /** 读取指定偏移日的分钟缓存，未预取的日期返回空结果。 */
      poolMinute: function (off) {
        off = Math.max(0, Math.min(4, off || 0));
        if (D.poolMinute[off]) return D.poolMinute[off];
        return { label: '未加载', date: null, bars: [], count: 0 };
      },
      /** 按同一窗口截取净申赎序列和覆盖数。 */
      poolFlow: function (n) {
        n = n || 60;
        return { label: D.poolFlow.label, dates: D.poolFlow.dates.slice(-n), flow: D.poolFlow.flow.slice(-n),
          cover: D.poolFlow.cover.slice(-n), count: D.poolFlow.count, retainFrom: D.poolFlow.retainFrom };
      },

      /** 按代码读取报价，未知代码返回空字段。 */
      quote: function (code) {
        var e = pool.filter(/* 筛选代码匹配的持仓 */ function (x) { return x.code === code; })[0];
        return e ? e.quote : { code: code, price: null, pct: null, volume: null, amount: null };
      },
      /** 截取最近 n 条日线并保持日期与行情一一对应。 */
      dailyBars: function (code, n) {
        n = n || 60;
        var full = D['bars:' + code] || { label: 'no_data', dates: [], bars: [] };
        if (!full.dates.length) return { label: full.label, dates: [], bars: [] };
        var k = Math.min(n, full.dates.length), i = full.dates.length - k;
        return { label: full.label, dates: full.dates.slice(i), bars: full.bars.slice(i) };
      },
      /** 为尚未接入的单只基金分钟查询返回空序列。 */
      minuteBars: function (code, off) { return { code: code, bars: [] }; },
      /** 按代码查询份额净值，缺数据时返回空数组。 */
      shareNav: function (code) { return D['shareNav:' + code] || { dates: [], shares: [], nav: [] }; },
      /** 读取基金净申赎及窗口摘要，缺数据时返回空序列和无效窗口。 */
      flow: function (code) { return D['flow:' + code] || { dates: [], flow: [], today: { value: null, days: 0 }, d20: { value: null, days: 0 } }; },
      /** 将采集日志转换成状态页使用的字段。 */
      ingestRuns: function () {
        return D.runs.items.map(/* 翻译任务名称并保留原始状态和时间 */ function (r) {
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
    /** 返回加载完成后可用的数据访问对象。 */
    preload: function () {
      return preload().then(/* 缓存就绪后挂载同步查询接口 */ function () { window.DAO = build(); return window.DAO; });
    },
    /** 返回最近一次加载错误。 */
    getError: function () { return state.error; }
  };
})();
