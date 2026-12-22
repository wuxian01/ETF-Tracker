/* 页面逻辑：路由、渲染、图表 */
/** 初始化看板状态、路由和事件，数据加载完成后渲染当前页面。 */
(function () {
  'use strict';
  var U = window.UTIL;
  /* DAO 在数据预加载完成后才可用；通过 getter 始终取到最新实例 */
  var state = { page: 'pool', poolRange: 60, poolMinuteOff: 0, splitRange: 60, splitMetric: 'amount', etf: '510300', etfRange: 60 };
  var charts = {};
  /** 按需读取预加载后挂载的数据访问对象。 */
  function DAO() { return window.DAO; }

  /* ---------- 通用 ---------- */
  /** 按元素 ID 查找节点，找不到时返回 null。 */
  function $(id) { return document.getElementById(id); }
  /** 创建元素并按需设置类名和 HTML 内容。 */
  function el(tag, cls, html) { var e = document.createElement(tag); if (cls) e.className = cls; if (html !== undefined) e.innerHTML = html; return e; }
  /** 将动态文本转义后再拼入 HTML。 */
  function esc(s) { return String(s).replace(/[&<>"']/g, /* 替换单个 HTML 特殊字符 */ function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); }
  /** 短暂显示提示消息，再自动隐藏。 */
  function toast(msg) { var t = $('toast'); t.textContent = msg; t.classList.add('show'); clearTimeout(toast._t); toast._t = setTimeout(/* 到时移除提示的可见状态 */ function () { t.classList.remove('show'); }, 1800); }
  /** 按容器 ID 复用图表实例，避免重复初始化。 */
  function chart(id) { if (!charts[id]) charts[id] = echarts.init($(id)); return charts[id]; }
  /** 将指标列表拼成卡片区域的 HTML。 */
  function kpiHtml(list) {
    return list.map(/* 生成一张指标卡片 */ function (x) {
      return '<div class="kpi"><div class="k">' + esc(x.k) + '</div><div class="v ' + (x.cls || '') + '">' + x.v + '</div><div class="s">' + esc(x.s == null ? '' : x.s) + '</div></div>';
    }).join('');
  }
  /** 将任务状态转换成带颜色的标签。 */
  function statusTag(s) {
    var map = { ok: ['ok', '已完成'], partial: ['partial', '部分完成'], pending: ['pending', '待披露'], failed: ['missing', '失败'] };
    var m = map[s] || ['', s];
    return '<span class="tag ' + m[0] + '">' + m[1] + '</span>';
  }
  /** 绑定标签组，切换选中样式后将指定属性值传给调用方。 */
  function bindTabs(id, attr, fn) {
    var box = $(id);
    box.querySelectorAll('.tab').forEach(/* 为每个标签注册切换操作 */ function (b) {
      b.addEventListener('click', /* 点击后同步组内状态并通知调用方 */ function () {
        box.querySelectorAll('.tab').forEach(/* 仅高亮当前标签 */ function (x) { x.classList.toggle('active', x === b); });
        fn(b.getAttribute(attr));
      });
    });
  }

  /* ---------- 路由 ---------- */
  /** 切换页面并按需同步地址片段，静默模式用于响应浏览器导航。 */
  function go(page, silent) {
    state.page = page;
    if (!silent && location.hash !== '#' + page) location.hash = page;
    document.querySelectorAll('.page').forEach(/* 只显示目标页面 */ function (p) { p.classList.toggle('active', p.id === 'page-' + page); });
    document.querySelectorAll('.nav a').forEach(/* 同步导航高亮 */ function (a) { a.classList.toggle('active', a.getAttribute('data-page') === page); });
    if (page === 'pool') renderPool();
    if (page === 'etf') renderEtf();
    if (page === 'status') renderStatus();
    window.scrollTo(0, 0);
    requestAnimationFrame(/* 等待页面可见后重新测量图表容器 */ function () { Object.keys(charts).forEach(/* 按可见容器尺寸重排图表 */ function (k) { charts[k].resize(); }); });
  }
  document.querySelectorAll('.nav a').forEach(/* 为各导航项注册页内跳转 */ function (a) {
    a.addEventListener('click', /* 拦截默认跳转并切换页面 */ function (e) { e.preventDefault(); go(a.getAttribute('data-page')); });
  });
  window.addEventListener('hashchange', /* 按地址片段恢复页面，避免重复写入历史 */ function () {
    var p = location.hash.replace('#', '');
    if (['pool', 'etf', 'status'].indexOf(p) >= 0 && p !== state.page) go(p, true);
  });

  /* ---------- 数据状态页 ---------- */
  /** 渲染行情时效、最近任务明细及各状态计数。 */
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
    runs.forEach(/* 生成一条采集任务记录 */ function (r) {
      var tr = el('tr');
      tr.innerHTML = '<td>' + esc(r.job) + '</td><td class="muted" style="text-align:left">' + esc(r.source) + '</td><td class="num">' + esc(r.target) + '</td>' +
        '<td style="text-align:left">' + statusTag(r.status) + '</td><td class="num">' + (r.rows === null ? '--' : U.fmtNum(r.rows, 0)) + '</td><td class="muted" style="text-align:left">' + esc(r.note) + '</td>';
      tb.appendChild(tr);
    });
    var k = { ok: 0, partial: 0, pending: 0, failed: 0 };
    runs.forEach(/* 按执行状态累计任务数 */ function (r) { k[r.status] = (k[r.status] || 0) + 1; });
    $('statusKpis').innerHTML = kpiHtml([
      { k: '已完成', v: k.ok, s: '采集任务成功', cls: 'up' }, { k: '部分完成', v: k.partial, s: '部分标的缺失' },
      { k: '待披露', v: k.pending, s: '等待上游披露' }, { k: '失败', v: k.failed, s: '需检查说明列', cls: 'down' }
    ]);
  }

  /* ---------- 持仓池综合成交页 ---------- */
  /** 按披露主体是否在名单中返回勾选标记或占位符。 */
  function holderMarks(h, key) { return h.indexOf(key) >= 0 ? '<span class="up">✓</span>' : '<span class="muted">--</span>'; }
  /** 生成带正负颜色的净额单元格，无有效日时显示占位符。 */
  function flowCell(o, n) {
    if (!o || o.days === 0) return '<td class="num muted">--</td>';
    var cls = o.value > 0 ? 'up' : (o.value < 0 ? 'down' : '');
    return '<td class="num ' + cls + '">' + U.fmtSigned(o.value, 1) + '</td>';
  }

  /** 渲染持仓池指标、成交图表和可跳转的基金列表。 */
  function renderPool() {
    var pool = DAO().listPool(), n = state.poolRange;
    var d = DAO().poolDaily(n);
    var len = d.dates.length;
    var totalAmt = d.amount.reduce(/* 累计窗口成交额 */ function (a, b) { return a + b; }, 0);
    var lastAmt = d.amount[len - 1], prevAmt = len > 1 ? d.amount[len - 2] : null;
    var chg = prevAmt ? (lastAmt / prevAmt - 1) * 100 : null;
    var prev5 = d.amount.slice(Math.max(0, len - 6), len - 1);
    var avg5 = prev5.length ? prev5.reduce(/* 累计比较期成交额以计算均值 */ function (a, b) { return a + b; }, 0) / prev5.length : null;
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
    pool.forEach(/* 显示单只基金的报价、持有主体和成交占比 */ function (e) {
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
      tr.addEventListener('click', /* 点击行进入详情，按钮自行处理跳转 */ function (ev) { if (ev.target.tagName === 'BUTTON') return; state.etf = e.code; go('etf'); });
      tb.appendChild(tr);
    });
    tb.querySelectorAll('.goto').forEach(/* 为每个份额按钮绑定跳转 */ function (b) {
      b.addEventListener('click', /* 读取按钮的基金代码并打开详情页 */ function () { state.etf = b.getAttribute('data-code'); go('etf'); });
    });
  }

  /** 展示选定交易日的分钟成交额，缺数据时清除上一张图。 */
  function renderPoolMinute() {
    var off = state.poolMinuteOff;
    var m = DAO().poolMinute(off);
    if (!m.bars.length) {
      chart('poolMinuteChart').clear();
      $('poolMinuteNote').textContent = '分钟线暂无数据。分钟线仅东财一个来源，需在限流恢复后执行 python -m app minute 采集；采集后仅保留最近 ' + 5 + ' 个交易日。';
      return;
    }
    chart('poolMinuteChart').setOption(U.poolVolumeMinuteOption(m), true);
    var total = m.bars.reduce(/* 累计当日分钟成交额 */ function (a, b) { return a + b.amount; }, 0);
    $('poolMinuteNote').textContent = m.date + ' 全天累计成交额 ' + U.fmtNum(total, 1) + ' 亿元；数据：' + m.label + '。';
  }

  /** 根据当前指标和区间绘制各指数的成交分布。 */
  function renderPoolSplit() {
    var d = DAO().poolDaily(state.splitRange);
    var src = state.splitMetric === 'volume' ? { dates: d.dates, byIndex: d.byVolumeIndex } : d;
    var opt = U.poolSplitOption(src, DAO().indexOrder());
    opt.yAxis.name = state.splitMetric === 'volume' ? '成交量(万手)' : '成交额(亿元)';
    opt.tooltip.formatter = (/* 为拆分图创建与当前计量单位匹配的提示函数 */ function (base) {
      return /* 按贡献排序显示各指数及合计 */ function (ps) {
        var unit = state.splitMetric === 'volume' ? ' 万手' : ' 亿';
        var total = 0, rows = [];
        ps.forEach(/* 跳过缺值并累计有效分量 */ function (p) { if (p.value !== null && p.value !== undefined) { rows.push(p); total += p.value; } });
        rows.sort(/* 按贡献从大到小排序 */ function (a, b) { return b.value - a.value; });
        var out = '<b>' + ps[0].axisValue + '</b><br/>合计 ' + U.fmtNum(total, 1) + unit;
        rows.forEach(/* 追加一条指数明细 */ function (p) { out += '<br/>' + p.marker + p.seriesName + '：' + U.fmtNum(p.value, 1) + unit + '（' + U.fmtNum(p.value / total * 100, 1) + '%）'; });
        return out;
      };
    })(opt.tooltip.formatter);
    chart('poolSplitChart').setOption(opt, true);
  }

  bindTabs('poolRange', 'data-n', /* 切换持仓池日线区间并重绘 */ function (v) { state.poolRange = Number(v); renderPool(); });
  bindTabs('poolMinuteDay', 'data-off', /* 按交易日偏移刷新分钟图 */ function (v) { state.poolMinuteOff = Number(v); renderPoolMinute(); });
  bindTabs('poolSplitRange', 'data-n', /* 切换指数拆分区间 */ function (v) { state.splitRange = Number(v); renderPoolSplit(); });
  $('poolSplitMetric').addEventListener('change', /* 切换成交量或成交额口径 */ function () { state.splitMetric = this.value; renderPoolSplit(); });

  /* ---------- ETF 份额与申赎页 ---------- */
  /**
   * 返回最近一次披露的份额和当前交易日可比变化，单位均为亿份。
   * v2 的折算和缺口由后端判断，明确返回 null 时不能重新相减。
   * 仅旧接口没有 shareChange 字段时沿用相邻位置差分。
   */
  function shareSummary(sn) {
    var last = sn.shares.length - 1;
    var idx = last;
    while (idx >= 0 && sn.shares[idx] === null) { idx--; }
    var delta = null;
    if (idx >= 0 && idx === last) {
      if (Array.isArray(sn.shareChange)) { delta = sn.shareChange[idx]; }
      else if (idx > 0 && sn.shares[idx - 1] !== null) { delta = sn.shares[idx] - sn.shares[idx - 1]; }
    }
    return { index: idx, value: idx >= 0 ? sn.shares[idx] : null, delta: delta };
  }

  /** 构建基金选择器及对比表，同详情页共用后端可比份额变化。 */
  function renderEtf() {
    var pool = DAO().listPool();
    var sel = $('etfSelect');
    if (sel.options.length !== pool.length) {
      sel.innerHTML = pool.map(/* 创建基金下拉选项 */ function (e) { return '<option value="' + esc(e.code) + '">' + esc(e.code) + ' ' + esc(e.name) + '</option>'; }).join('');
    }
    sel.value = state.etf;
    renderEtfDetail();

    var tb = $('etfTable').querySelector('tbody');
    tb.innerHTML = '';
    pool.forEach(/* 按基金生成份额和多窗口净申赎行 */ function (e) {
      var f = DAO().flow(e.code), sn = DAO().shareNav(e.code);
      var summary = shareSummary(sn), last = summary.value, dShare = summary.delta;
      var tr = el('tr', 'clickable' + (e.code === state.etf ? ' selected' : ''));
      tr.innerHTML =
        '<td class="num">' + esc(e.code) + '</td>' +
        '<td>' + esc(e.name) + '</td>' +
        '<td class="muted">' + esc(e.index) + '</td>' +
        '<td class="num">' + U.fmtNum(last, 2) + '</td>' +
        '<td class="num ' + U.pctClass(dShare) + '">' + U.fmtSigned(dShare, 2) + '</td>' +
        flowCell(f.today, 1) + flowCell(f.yesterday, 1) + flowCell(f.d5, 5) + flowCell(f.d20, 20);
      tr.addEventListener('click', /* 同步当前基金和下拉框并刷新详情 */ function () { state.etf = e.code; sel.value = e.code; renderEtf(); });
      tb.appendChild(tr);
    });
  }

  /** 按业务日对齐单只基金的份额、净值与估算，缺日不移动后续数据。 */
  function renderEtfDetail() {
    var code = state.etf, n = state.etfRange;
    var e = DAO().listPool().filter(/* 按当前代码匹配基金资料 */ function (x) { return x.code === code; })[0] || { code: code, name: code, index: '' };
    var sn = DAO().shareNav(code), f = DAO().flow(code), q = DAO().quote(code);
    var name = esc(e.name) + '（' + esc(code) + '）';

    // 份额披露可能晚于行情，展示最后一次非空披露及其实际日期。
    var summary = shareSummary(sn), lastShare = summary.value, lastIdx = summary.index;
    var dShare = summary.delta;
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

    // 份额和估算的起点可能不同。按业务日期关联，缺失日不能挤占下一笔数据。
    var flowByDate = new Map();
    for (var j = 0; j < f.dates.length; j++) { flowByDate.set(f.dates[j], f.flow[j]); }
    var axis = sub.dates.length ? sub.dates : f.dates.slice(-n);
    var fsub = { dates: axis, flow: axis.map(/* 未披露当日保留空值 */ function (d) {
      return flowByDate.has(d) ? flowByDate.get(d) : null;
    }) };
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
    cmp.series.push({ name: '成交额', type: 'line', yAxisIndex: 1, showSymbol: false, data: bars.map(/* 为对比图提取成交额并保留四位小数 */ function (b) { return U.round4(b.amount); }),
      lineStyle: { color: U.AMBER, width: 1.4 }, itemStyle: { color: U.AMBER } });
    var baseTip = cmp.tooltip.formatter;
    /** 在申赎提示中追加成交额，保留缺值日的日期。 */
    cmp.tooltip.formatter = function (ps) {
      var out = baseTip(ps);
      if (out === null) out = '<b>' + ps[0].axisValue + '</b>';
      ps.forEach(/* 只追加成交额系列 */ function (p) { if (p.seriesName === '成交额') out += '<br/>' + p.marker + '成交额：' + U.fmtNum(p.value, 2) + ' 亿'; });
      return out;
    };
    chart('etfCompareChart').setOption(cmp, true);
  }

  $('etfSelect').addEventListener('change', /* 按下拉选择切换基金 */ function () { state.etf = this.value; renderEtf(); });
  bindTabs('etfRange', 'data-n', /* 更新详情图表的显示区间 */ function (v) { state.etfRange = Number(v); renderEtfDetail(); });

  /* ---------- 启动：先预加载真实数据，再渲染 ---------- */
  /** 展示请求失败原因并重置数据状态提示。 */
  function showLoadError(msg) {
    var n = $('poolKpis');
    if (n) n.innerHTML = '<div class="kpi" style="grid-column:1/-1"><div class="k">数据加载失败</div><div class="v" style="font-size:15px">' + esc(msg) + '</div><div class="s">请确认服务已启动并已执行 python -m app init 与采集任务</div></div>';
    document.querySelectorAll('.badge.mock').forEach(/* 将数据标识置为未加载 */ function (b) { b.textContent = '数据未加载'; });
  }
  window.addEventListener('resize', /* 窗口大小变化时重排所有已初始化图表 */ function () { Object.keys(charts).forEach(/* 按新容器大小调整实例 */ function (k) { charts[k].resize(); }); });
  document.querySelectorAll('.badge.mock').forEach(/* 在请求完成前标记加载状态 */ function (b) { b.textContent = '加载中…'; });
  window.DAO.preload().then(/* 预加载成功后更新数据日期并进入目标页面 */ function (dao) {
    $('metaDate').textContent = dao.asOf || '--';
    $('metaFetched').textContent = dao.fetchedAt || '--';
    document.querySelectorAll('.badge.mock').forEach(/* 根据最新数据日期刷新来源标识 */ function (b) { b.textContent = dao.asOf ? '真实数据 · ' + dao.asOf : '等待行情采集'; b.classList.remove('mock'); if (dao.asOf) b.classList.add('ok'); b.insertAdjacentHTML('afterbegin', '<span class="dot"></span>'); });
    var initial = location.hash.replace('#', '');
    go(['pool', 'etf', 'status'].indexOf(initial) >= 0 ? initial : 'pool', true);
  }).catch(/* 显示缓存的加载错误或原始异常 */ function (e) {
    showLoadError((window.DAO.getError && window.DAO.getError()) || (e && e.message) || String(e));
  });
})();
