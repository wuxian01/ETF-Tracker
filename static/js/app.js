/* 页面逻辑：路由、渲染、图表 */
(function () {
  'use strict';
  var U = window.UTIL;
  /* DAO 在数据预加载完成后才可用；通过 getter 始终取到最新实例 */
  var state = { page: 'pool', poolRange: 60, poolMinuteOff: 0, splitRange: 60, splitMetric: 'amount', etf: '510300', etfRange: 60 };
  var charts = {};
  function DAO() { return window.DAO; }

  /* ---------- 通用 ---------- */
  function $(id) { return document.getElementById(id); }
  function el(tag, cls, html) { var e = document.createElement(tag); if (cls) e.className = cls; if (html !== undefined) e.innerHTML = html; return e; }
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  function toast(msg) { var t = $('toast'); t.textContent = msg; t.classList.add('show'); clearTimeout(toast._t); toast._t = setTimeout(function () { t.classList.remove('show'); }, 1800); }
  function chart(id) { if (!charts[id]) charts[id] = echarts.init($(id)); return charts[id]; }
  function kpiHtml(list) {
    return list.map(function (x) {
      return '<div class="kpi"><div class="k">' + esc(x.k) + '</div><div class="v ' + (x.cls || '') + '">' + x.v + '</div><div class="s">' + esc(x.s == null ? '' : x.s) + '</div></div>';
    }).join('');
  }
  function statusTag(s) {
    var map = { ok: ['ok', '已完成'], partial: ['partial', '部分完成'], pending: ['pending', '待披露'], failed: ['missing', '失败'] };
    var m = map[s] || ['', s];
    return '<span class="tag ' + m[0] + '">' + m[1] + '</span>';
  }
  function bindTabs(id, attr, fn) {
    var box = $(id);
    box.querySelectorAll('.tab').forEach(function (b) {
      b.addEventListener('click', function () {
        box.querySelectorAll('.tab').forEach(function (x) { x.classList.toggle('active', x === b); });
        fn(b.getAttribute(attr));
      });
    });
  }

  /* ---------- 路由 ---------- */
  function go(page, silent) {
    state.page = page;
    if (!silent && location.hash !== '#' + page) location.hash = page;
    document.querySelectorAll('.page').forEach(function (p) { p.classList.toggle('active', p.id === 'page-' + page); });
    document.querySelectorAll('.nav a').forEach(function (a) { a.classList.toggle('active', a.getAttribute('data-page') === page); });
    if (page === 'pool') renderPool();
    if (page === 'etf') renderEtf();
    if (page === 'status') renderStatus();
    window.scrollTo(0, 0);
    requestAnimationFrame(function () { Object.keys(charts).forEach(function (k) { charts[k].resize(); }); });
  }
  document.querySelectorAll('.nav a').forEach(function (a) {
    a.addEventListener('click', function (e) { e.preventDefault(); go(a.getAttribute('data-page')); });
  });
  window.addEventListener('hashchange', function () {
    var p = location.hash.replace('#', '');
    if (['pool', 'etf', 'status'].indexOf(p) >= 0 && p !== state.page) go(p, true);
  });

  /* ---------- 数据状态页 ---------- */
  function renderStatus() {
    var dao = DAO();
    var bar = $('freshnessBar');
    if (bar && dao.asOf) {
      var lvl = dao.staleLevel, days = dao.staleDays;
      var map = {
        fresh: { cls: 'ok', txt: '数据已是最新', sub: '与应有交易日 ' + (dao.expectedDate || '—') + ' 一致' },
        lagging: { cls: 'pending', txt: '数据滞后 ' + days + ' 个交易日', sub: '最新 ' + dao.asOf + ' / 应有 ' + (dao.expectedDate || '—') + '，建议手动补采' },
        stale: { cls: 'stale', txt: '数据严重滞后 ' + days + ' 个交易日', sub: '最新 ' + dao.asOf + ' / 应有 ' + (dao.expectedDate || '—') + '，请检查定时任务' },
        unknown: { cls: 'pending', txt: '新鲜度未知', sub: '交易日历未覆盖，无法判断' }
      };
      var m = map[lvl] || map.unknown;
      bar.innerHTML = '<div class="badge ' + m.cls + '" style="font-size:13px;padding:8px 14px"><span class="dot"></span>' +
        esc(m.txt) + '<span class="muted" style="font-weight:400">' + esc(m.sub) + '</span></div>';
    }
    var runs = dao.ingestRuns();
    var tb = $('runTable').querySelector('tbody');
    tb.innerHTML = '';
    runs.forEach(function (r) {
      var tr = el('tr');
      tr.innerHTML = '<td>' + esc(r.job) + '</td><td class="muted" style="text-align:left">' + esc(r.source) + '</td><td class="num">' + esc(r.target) + '</td>' +
        '<td style="text-align:left">' + statusTag(r.status) + '</td><td class="num">' + (r.rows === null ? '--' : U.fmtNum(r.rows, 0)) + '</td><td class="muted" style="text-align:left">' + esc(r.note) + '</td>';
      tb.appendChild(tr);
    });
    var k = { ok: 0, partial: 0, pending: 0, failed: 0 };
    runs.forEach(function (r) { k[r.status] = (k[r.status] || 0) + 1; });
    $('statusKpis').innerHTML = kpiHtml([
      { k: '已完成', v: k.ok, s: '采集任务成功', cls: 'up' }, { k: '部分完成', v: k.partial, s: '部分标的缺失' },
      { k: '待披露', v: k.pending, s: '等待上游披露' }, { k: '失败', v: k.failed, s: '需检查说明列', cls: 'down' }
    ]);
  }

  /* ---------- 持仓池综合成交页 ---------- */
  function holderMarks(h, key) { return h.indexOf(key) >= 0 ? '<span class="up">✓</span>' : '<span class="muted">--</span>'; }
  function flowCell(o, n) {
    if (!o || o.days === 0) return '<td class="num muted">--</td>';
    var cls = o.value > 0 ? 'up' : (o.value < 0 ? 'down' : '');
    return '<td class="num ' + cls + '">' + U.fmtSigned(o.value, 1) + '</td>';
  }

  function renderPool() {
    var pool = DAO().listPool(), n = state.poolRange;
    var d = DAO().poolDaily(n);
    var len = d.dates.length;
    var totalAmt = d.amount.reduce(function (a, b) { return a + b; }, 0);
    var lastAmt = d.amount[len - 1], prevAmt = len > 1 ? d.amount[len - 2] : null;
    var chg = prevAmt ? (lastAmt / prevAmt - 1) * 100 : null;
    var prev5 = d.amount.slice(Math.max(0, len - 6), len - 1);
    var avg5 = prev5.length ? prev5.reduce(function (a, b) { return a + b; }, 0) / prev5.length : null;
    var vs5 = avg5 ? (lastAmt / avg5 - 1) * 100 : null;
    $('poolCountLabel').textContent = pool.length;
    $('poolKpis').innerHTML = kpiHtml([
      { k: '今日成交额合计', v: U.fmtNum(lastAmt, 1) + ' 亿', s: '较昨日 ' + U.fmtSigned(chg, 2) + '%', cls: U.pctClass(chg) },
      { k: '今日成交额 vs 前 5 日均值', v: U.fmtSigned(vs5, 2) + '%', s: '放量或缩水的直观参照', cls: U.pctClass(vs5) },
      { k: '今日成交量合计', v: U.fmtNum(d.volume[len - 1], 0) + ' 万手', s: '持仓池 ' + pool.length + ' 只 ETF 二级市场成交' },
      { k: '区间累计成交额（' + len + ' 日）', v: U.fmtNum(len ? totalAmt : null, 0) + ' 亿', s: len ? '数据：' + d.label : '等待行情采集' }
    ]);
    chart('poolDailyChart').setOption(U.poolVolumeDailyOption(d), true);
    $('poolDailyNote').textContent = !len ? '暂无日线行情。首次使用请按部署指南初始化并执行补采。' : '区间 ' + d.dates[0] + ' 至 ' + d.dates[len - 1] + '，共 ' + len + ' 个交易日；数据：' + d.label + '。成交为二级市场口径。';

    renderPoolMinute();
    renderPoolSplit();

    var tb = $('poolTable').querySelector('tbody');
    tb.innerHTML = '';
    pool.forEach(function (e) {
      var q = DAO().quote(e.code);
      var share = q.amount / lastAmt * 100;
      var tr = el('tr', 'clickable');
      tr.innerHTML =
        '<td class="num">' + esc(e.code) + '</td>' +
        '<td>' + esc(e.name) + '</td>' +
        '<td class="muted">' + esc(e.index) + '</td>' +
        '<td class="num">' + holderMarks(e.holders, 'huijin_inv') + '</td>' +
        '<td class="num">' + holderMarks(e.holders, 'huijin_am') + '</td>' +
        '<td class="num">' + U.fmtNum(q.price, 3) + '</td>' +
        '<td class="num ' + U.pctClass(q.pct) + '">' + U.fmtSigned(q.pct, 2) + '%</td>' +
        '<td class="num">' + U.fmtNum(q.volume, 0) + '</td>' +
        '<td class="num">' + U.fmtNum(q.amount, 2) + '</td>' +
        '<td class="num">' + U.fmtNum(share, 1) + '%</td>' +
        '<td><button class="goto" data-code="' + esc(e.code) + '">看份额</button></td>';
      tr.addEventListener('click', function (ev) { if (ev.target.tagName === 'BUTTON') return; state.etf = e.code; go('etf'); });
      tb.appendChild(tr);
    });
    tb.querySelectorAll('.goto').forEach(function (b) {
      b.addEventListener('click', function () { state.etf = b.getAttribute('data-code'); go('etf'); });
    });
  }

  function renderPoolMinute() {
    var off = state.poolMinuteOff;
    var m = DAO().poolMinute(off);
    if (!m.bars.length) {
      chart('poolMinuteChart').clear();
      $('poolMinuteNote').textContent = '分钟线暂无数据。分钟线仅东财一个来源，需在限流恢复后执行 python -m app minute 采集；采集后仅保留最近 ' + 5 + ' 个交易日。';
      return;
    }
    chart('poolMinuteChart').setOption(U.poolVolumeMinuteOption(m), true);
    var total = m.bars.reduce(function (a, b) { return a + b.amount; }, 0);
    $('poolMinuteNote').textContent = m.date + ' 全天累计成交额 ' + U.fmtNum(total, 1) + ' 亿元；数据：' + m.label + '。';
  }

  function renderPoolSplit() {
    var d = DAO().poolDaily(state.splitRange);
    var src = state.splitMetric === 'volume' ? { dates: d.dates, byIndex: d.byVolumeIndex } : d;
    var opt = U.poolSplitOption(src, DAO().indexOrder());
    opt.yAxis.name = state.splitMetric === 'volume' ? '成交量(万手)' : '成交额(亿元)';
    opt.tooltip.formatter = (function (base) {
      return function (ps) {
        var unit = state.splitMetric === 'volume' ? ' 万手' : ' 亿';
        var total = 0, rows = [];
        ps.forEach(function (p) { if (p.value !== null && p.value !== undefined) { rows.push(p); total += p.value; } });
        rows.sort(function (a, b) { return b.value - a.value; });
        var out = '<b>' + ps[0].axisValue + '</b><br/>合计 ' + U.fmtNum(total, 1) + unit;
        rows.forEach(function (p) { out += '<br/>' + p.marker + p.seriesName + '：' + U.fmtNum(p.value, 1) + unit + '（' + U.fmtNum(p.value / total * 100, 1) + '%）'; });
        return out;
      };
    })(opt.tooltip.formatter);
    chart('poolSplitChart').setOption(opt, true);
  }

  bindTabs('poolRange', 'data-n', function (v) { state.poolRange = Number(v); renderPool(); });
  bindTabs('poolMinuteDay', 'data-off', function (v) { state.poolMinuteOff = Number(v); renderPoolMinute(); });
  bindTabs('poolSplitRange', 'data-n', function (v) { state.splitRange = Number(v); renderPoolSplit(); });
  $('poolSplitMetric').addEventListener('change', function () { state.splitMetric = this.value; renderPoolSplit(); });

  /* ---------- ETF 份额与申赎页 ---------- */
  function renderEtf() {
    var pool = DAO().listPool();
    var sel = $('etfSelect');
    if (sel.options.length !== pool.length) {
      sel.innerHTML = pool.map(function (e) { return '<option value="' + esc(e.code) + '">' + esc(e.code) + ' ' + esc(e.name) + '</option>'; }).join('');
    }
    sel.value = state.etf;
    renderEtfDetail();

    var tb = $('etfTable').querySelector('tbody');
    tb.innerHTML = '';
    pool.forEach(function (e) {
      var f = DAO().flow(e.code), sn = DAO().shareNav(e.code);
      var last = null, prev = null;
      for (var i = sn.shares.length - 1; i >= 0; i--) { if (sn.shares[i] !== null) { last = sn.shares[i]; prev = i > 0 ? sn.shares[i - 1] : null; break; } }
      var dShare = last !== null && prev !== null ? last - prev : null;
      var tr = el('tr', 'clickable' + (e.code === state.etf ? ' selected' : ''));
      tr.innerHTML =
        '<td class="num">' + esc(e.code) + '</td>' +
        '<td>' + esc(e.name) + '</td>' +
        '<td class="muted">' + esc(e.index) + '</td>' +
        '<td class="num">' + U.fmtNum(last, 2) + '</td>' +
        '<td class="num ' + U.pctClass(dShare) + '">' + U.fmtSigned(dShare, 2) + '</td>' +
        flowCell(f.today, 1) + flowCell(f.yesterday, 1) + flowCell(f.d5, 5) + flowCell(f.d20, 20);
      tr.addEventListener('click', function () { state.etf = e.code; sel.value = e.code; renderEtf(); });
      tb.appendChild(tr);
    });
  }

  function renderEtfDetail() {
    var code = state.etf, n = state.etfRange;
    var e = DAO().listPool().filter(function (x) { return x.code === code; })[0] || { code: code, name: code, index: '' };
    var sn = DAO().shareNav(code), f = DAO().flow(code), q = DAO().quote(code);
    var name = esc(e.name) + '（' + esc(code) + '）';

    var lastShare = null, lastIdx = -1;
    for (var i = sn.shares.length - 1; i >= 0; i--) { if (sn.shares[i] !== null) { lastShare = sn.shares[i]; lastIdx = i; break; } }
    var dShare = lastIdx > 0 && sn.shares[lastIdx - 1] !== null ? lastShare - sn.shares[lastIdx - 1] : null;
    $('etfKpis').innerHTML = kpiHtml([
      { k: name + ' 最新份额', v: U.fmtNum(lastShare, 2) + ' 亿份', s: lastIdx < 0 ? '份额待采集' : sn.dates[lastIdx] + ' 披露' },
      { k: '份额日变化', v: U.fmtSigned(dShare, 2) + ' 亿份', s: '较上一可比交易日', cls: U.pctClass(dShare) },
      { k: '今日净申赎估算', v: U.fmtSigned(f.today.days ? f.today.value : null, 2) + ' 亿', s: f.today.days ? '份额差 × 当日净值' : '今日份额待披露', cls: f.today.days ? U.pctClass(f.today.value) : '' },
      { k: '近 20 日净申赎合计', v: U.fmtSigned(f.d20.value, 1) + ' 亿', s: '有效 ' + f.d20.days + '/20 天' }
    ]);

    var from = Math.max(0, sn.dates.length - n);
    var sub = { dates: sn.dates.slice(from), shares: sn.shares.slice(from), nav: sn.nav.slice(from) };
    chart('etfShareChart').setOption(U.shareTrendOption(sub), true);
    $('etfShareNote').textContent = !sn.retainFrom ? '暂无份额记录。' : '份额自 ' + sn.retainFrom + ' 起留存，之前区间留空。数据：' + sn.label + '。';

    var fsub = { dates: f.dates.slice(from), flow: f.flow.slice(from) };
    chart('etfFlowChart').setOption(U.flowTrendOption(fsub), true);
    $('etfFlowNote').textContent = '净申赎 = 相邻可比交易日份额差 × 当日单位净值。数据：' + f.label + '。';
    $('etfFlowSummary').innerHTML = '汇总（亿元）：今日 ' + U.fmtSigned(f.today.days ? f.today.value : null, 2) +
      '　昨日 ' + U.fmtSigned(f.yesterday.days ? f.yesterday.value : null, 2) +
      '　近 5 日 ' + U.fmtSigned(f.d5.days ? f.d5.value : null, 2) + '（' + f.d5.days + '/5 天）' +
      '　近 20 日 ' + U.fmtSigned(f.d20.days ? f.d20.value : null, 2) + '（' + f.d20.days + '/20 天）';

    var bars = DAO().dailyBars(code, n).bars;
    var cmp = U.flowTrendOption(fsub);
    cmp.legend = U.legend();
    cmp.grid = { left: 60, right: 64, top: 40, bottom: 32 };
    cmp.yAxis = [cmp.yAxis, U.valAxis({ name: '成交额(亿)', nameTextStyle: { color: U.MUTED, fontSize: 11 }, splitLine: { show: false }, axisLabel: { color: U.MUTED, fontSize: 11, formatter: U.fmtAxis } })];
    cmp.series[0].name = '净申赎估算';
    cmp.series.push({ name: '成交额', type: 'line', yAxisIndex: 1, showSymbol: false, data: bars.map(function (b) { return U.round4(b.amount); }),
      lineStyle: { color: U.AMBER, width: 1.4 }, itemStyle: { color: U.AMBER } });
    var baseTip = cmp.tooltip.formatter;
    cmp.tooltip.formatter = function (ps) {
      var out = baseTip(ps);
      if (out === null) out = '<b>' + ps[0].axisValue + '</b>';
      ps.forEach(function (p) { if (p.seriesName === '成交额') out += '<br/>' + p.marker + '成交额：' + U.fmtNum(p.value, 2) + ' 亿'; });
      return out;
    };
    chart('etfCompareChart').setOption(cmp, true);
  }

  $('etfSelect').addEventListener('change', function () { state.etf = this.value; renderEtf(); });
  bindTabs('etfRange', 'data-n', function (v) { state.etfRange = Number(v); renderEtfDetail(); });

  /* ---------- 启动：先预加载真实数据，再渲染 ---------- */
  function showLoadError(msg) {
    var n = $('poolKpis');
    if (n) n.innerHTML = '<div class="kpi" style="grid-column:1/-1"><div class="k">数据加载失败</div><div class="v" style="font-size:15px">' + esc(msg) + '</div><div class="s">请确认服务已启动并已执行 python -m app init 与采集任务</div></div>';
    document.querySelectorAll('.badge.mock').forEach(function (b) { b.textContent = '数据未加载'; });
  }
  window.addEventListener('resize', function () { Object.keys(charts).forEach(function (k) { charts[k].resize(); }); });
  document.querySelectorAll('.badge.mock').forEach(function (b) { b.textContent = '加载中…'; });
  window.DAO.preload().then(function (dao) {
    $('metaDate').textContent = dao.asOf || '--';
    $('metaFetched').textContent = dao.fetchedAt || '--';
    document.querySelectorAll('.badge.mock').forEach(function (b) { b.textContent = dao.asOf ? '真实数据 · ' + dao.asOf : '等待行情采集'; b.classList.remove('mock'); if (dao.asOf) b.classList.add('ok'); b.insertAdjacentHTML('afterbegin', '<span class="dot"></span>'); });
    var initial = location.hash.replace('#', '');
    go(['pool', 'etf', 'status'].indexOf(initial) >= 0 ? initial : 'pool', true);
  }).catch(function (e) {
    showLoadError((window.DAO.getError && window.DAO.getError()) || (e && e.message) || String(e));
  });
})();
