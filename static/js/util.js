/* 通用工具：格式化与图表 option 构造（涨红跌绿） */
/** 封装看板数字格式、涨跌配色和 ECharts 图表配置。 */
(function () {
  'use strict';

  var RED = '#c8322b', GREEN = '#1a8a5a', INK = '#1f2d3d', INK2 = '#4a5a6c', MUTED = '#6b7a8c', LINE = '#dfe6ee';
  var BLUE = '#2b6cb0', AMBER = '#b7791f', BAR = '#9db7d4';
  var PALETTE = ['#2b6cb0', '#b7791f', '#1a8a5a', '#c8322b', '#6b46c1', '#dd6b20', '#2c7a7b', '#702459', '#718096', '#d53f8c', '#319795'];

  /** 按指定位数格式化数值，缺失或非法时返回占位符。 */
  function fmtNum(v, d) {
    if (v === null || v === undefined || isNaN(v)) return '--';
    return Number(v).toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  /** 在正数前添加加号并保留指定小数位。 */
  function fmtSigned(v, d) {
    if (v === null || v === undefined || isNaN(v)) return '--';
    return (v > 0 ? '+' : '') + fmtNum(v, d);
  }

  /** 按正负返回涨跌样式，零值或无效值不着色。 */
  function pctClass(v) {
    if (v === null || v === undefined || isNaN(v)) return '';
    return v > 0 ? 'up' : (v < 0 ? 'down' : '');
  }

  /** 按非负红、负绿返回图表颜色，缺值用中性色。 */
  function colorOf(v) {
    if (v === null || v === undefined) return MUTED;
    return v >= 0 ? RED : GREEN;
  }

  /** 保留四位小数并保持空值语义。 */
  function round4(v) { return v === null || v === undefined ? null : Math.round(v * 10000) / 10000; }

  /** 返回共享的轴触发提示框配置。 */
  function tooltipStyle() {
    return {
      trigger: 'axis', backgroundColor: '#ffffff', borderColor: LINE, borderWidth: 1,
      textStyle: { color: INK, fontSize: 12 }, extraCssText: 'box-shadow:0 4px 16px rgba(20,40,70,.12)'
    };
  }

  /** 构建分类轴并合并调用方的自定义配置。 */
  function catAxis(labels, extra) {
    return Object.assign({
      type: 'category', data: labels, boundaryGap: true,
      axisLine: { lineStyle: { color: LINE } }, axisTick: { show: false },
      axisLabel: { color: MUTED, fontSize: 11, hideOverlap: true }
    }, extra || {});
  }

  /** 构建数值轴并应用局部配置。 */
  function valAxis(extra) {
    return Object.assign({
      type: 'value', scale: true, axisLine: { show: false }, axisTick: { show: false },
      splitLine: { lineStyle: { color: '#eef2f7' } }, axisLabel: { color: MUTED, fontSize: 11 }
    }, extra || {});
  }

  /** 生成可覆盖的图例配置。 */
  function legend(extra) {
    return Object.assign({ top: 0, textStyle: { color: INK2, fontSize: 11 }, itemWidth: 14, itemHeight: 8 }, extra || {});
  }

  /** 按绝对值缩短较大的刻度标签，保留原始正负号。 */
  function fmtAxis(v) {
    var a = Math.abs(v);
    if (a >= 10000) return (v / 10000).toFixed(1).replace(/\.0$/, '') + '万';
    if (a >= 1000) return (v / 1000).toFixed(1).replace(/\.0$/, '') + 'k';
    return String(Math.round(v * 100) / 100);
  }

  /* ---------- 持仓池综合成交：日度（成交量柱 + 成交额线，双轴） ---------- */
  /** 构建持仓池日成交量柱形图和成交额折线图的双轴配置。 */
  function poolVolumeDailyOption(d) {
    return {
      animation: false,
      tooltip: Object.assign(tooltipStyle(), { formatter: /* 汇总同一交易日的量额提示 */ function (ps) {
        var out = '<b>' + ps[0].axisValue + '</b>';
        ps.forEach(/* 按系列追加对应的数值和单位 */ function (p) {
          out += '<br/>' + p.marker + p.seriesName + '：' + (p.seriesType === 'bar' ? fmtNum(p.value, 0) + ' 万手' : fmtNum(p.value, 1) + ' 亿元');
        });
        return out;
      } }),
      legend: legend(),
      grid: { left: 60, right: 72, top: 40, bottom: 32 },
      xAxis: catAxis(d.dates),
      yAxis: [
        valAxis({ name: '成交量(万手)', nameTextStyle: { color: MUTED, fontSize: 11 }, axisLabel: { color: MUTED, fontSize: 11, formatter: fmtAxis } }),
        valAxis({ name: '成交额(亿元)', nameTextStyle: { color: MUTED, fontSize: 11 }, splitLine: { show: false }, axisLabel: { color: MUTED, fontSize: 11, formatter: fmtAxis } })
      ],
      series: [
        { name: '成交量', type: 'bar', data: d.volume, barMaxWidth: 10, itemStyle: { color: BAR } },
        { name: '成交额', type: 'line', yAxisIndex: 1, data: d.amount, showSymbol: false,
          lineStyle: { color: AMBER, width: 1.6 }, itemStyle: { color: AMBER } }
      ]
    };
  }

  /* ---------- 持仓池综合成交：按跟踪指数拆分（堆叠面积，成交额口径） ---------- */
  /** 按指定指数顺序构建成交拆分图。 */
  function poolSplitOption(d, order) {
    var keys = (order || []).filter(/* 只保留数据中存在的指数 */ function (k) { return d.byIndex[k]; });
    var series = keys.map(/* 为每个指数分配颜色并创建堆叠系列 */ function (k, i) {
      var c = PALETTE[i % PALETTE.length];
      return { name: k, type: 'line', stack: 'total', data: d.byIndex[k], showSymbol: false,
        lineStyle: { width: 0.8, color: c }, areaStyle: { color: c, opacity: 0.85 }, itemStyle: { color: c }, emphasis: { focus: 'series' } };
    });
    return {
      animation: false,
      tooltip: Object.assign(tooltipStyle(), { formatter: /* 展示当前日期的分项贡献和合计 */ function (ps) {
        var total = 0, rows = [];
        ps.forEach(/* 收集有效分量并累计总额 */ function (p) { if (p.value !== null && p.value !== undefined) { rows.push(p); total += p.value; } });
        rows.sort(/* 按金额降序展示 */ function (a, b) { return b.value - a.value; });
        var out = '<b>' + ps[0].axisValue + '</b><br/>合计 ' + fmtNum(total, 1) + ' 亿元';
        rows.forEach(/* 追加对应颜色的指数明细 */ function (p) { out += '<br/>' + p.marker + p.seriesName + '：' + fmtNum(p.value, 1) + ' 亿（' + fmtNum(p.value / total * 100, 1) + '%）'; });
        return out;
      } }),
      legend: legend({ type: 'scroll', data: keys }),
      grid: { left: 60, right: 24, top: 56, bottom: 32 },
      xAxis: catAxis(d.dates),
      yAxis: valAxis({ name: '成交额(亿元)', nameTextStyle: { color: MUTED, fontSize: 11 }, axisLabel: { color: MUTED, fontSize: 11, formatter: fmtAxis } }),
      series: series
    };
  }

  /* ---------- 持仓池综合成交：分时（每分钟成交额柱 + 累计成交额线，双轴） ---------- */
  /** 构建分钟成交额与日内累计成交额的双轴图。 */
  function poolVolumeMinuteOption(d) {
    var times = d.bars.map(/* 提取分钟刻度 */ function (b) { return b.t; });
    var per = d.bars.map(/* 将单分钟成交额保留四位小数 */ function (b) { return round4(b.amount); });
    var cum = [], s = 0;
    d.bars.forEach(/* 按时间累计成交额，展示时取整到四位小数 */ function (b) { s += b.amount; cum.push(round4(s)); });
    return {
      animation: false,
      tooltip: Object.assign(tooltipStyle(), { formatter: /* 按悬停位置显示单分钟和累计成交额 */ function (ps) {
        var i = ps[0].dataIndex, b = d.bars[i], total = cum[cum.length - 1] || 0;
        return '<b>' + b.t + '</b><br/>每分钟成交额 ' + fmtNum(b.amount, 3) + ' 亿元<br/>每分钟成交量 ' + fmtNum(b.volume, 2) + ' 万手' +
          '<br/>累计成交额 ' + fmtNum(cum[i], 1) + ' 亿元（占全天 ' + fmtNum(cum[i] / total * 100, 1) + '%）';
      } }),
      legend: legend(),
      grid: { left: 60, right: 72, top: 40, bottom: 32 },
      xAxis: catAxis(times, { boundaryGap: false }),
      yAxis: [
        valAxis({ name: '每分钟(亿元)', nameTextStyle: { color: MUTED, fontSize: 11 }, axisLabel: { color: MUTED, fontSize: 11, formatter: fmtAxis } }),
        valAxis({ name: '累计(亿元)', nameTextStyle: { color: MUTED, fontSize: 11 }, splitLine: { show: false }, axisLabel: { color: MUTED, fontSize: 11, formatter: fmtAxis } })
      ],
      series: [
        { name: '每分钟成交额', type: 'bar', data: per, barMaxWidth: 4, itemStyle: { color: BAR } },
        { name: '累计成交额', type: 'line', yAxisIndex: 1, data: cum, showSymbol: false,
          lineStyle: { color: AMBER, width: 1.6 }, itemStyle: { color: AMBER } }
      ]
    };
  }

  /* ---------- 单只 ETF：份额走势（折线 + 右轴单位净值，留存期前留空） ---------- */
  /** 生成份额和单位净值的双轴趋势配置。 */
  function shareTrendOption(d) {
    var shares = d.shares.map(/* 将有效份额与日期配对，保留缺口 */ function (v, i) { return v === null ? null : [d.dates[i], round4(v)]; });
    var nav = d.nav.map(/* 将净值与对应份额日期配对 */ function (v, i) { return [d.dates[i], round4(v)]; });
    return {
      animation: false,
      tooltip: Object.assign(tooltipStyle(), { formatter: /* 展示同一日期的份额和净值 */ function (ps) {
        var out = '<b>' + ps[0].axisValue + '</b>';
        ps.forEach(/* 按系列精度格式化数值，缺失时显示占位符 */ function (p) {
          if (!p.value || p.value[1] === null || p.value[1] === undefined) { out += '<br/>' + p.marker + p.seriesName + '：--'; return; }
          out += '<br/>' + p.marker + p.seriesName + '：' + fmtNum(p.value[1], p.seriesName === '份额' ? 2 : 4) + (p.seriesName === '份额' ? ' 亿份' : '');
        });
        return out;
      } }),
      legend: legend(),
      grid: { left: 60, right: 64, top: 40, bottom: 32 },
      xAxis: catAxis(d.dates),
      yAxis: [
        valAxis({ name: '份额(亿份)', nameTextStyle: { color: MUTED, fontSize: 11 }, axisLabel: { color: MUTED, fontSize: 11, formatter: fmtAxis } }),
        valAxis({ name: '单位净值', nameTextStyle: { color: MUTED, fontSize: 11 }, scale: false, splitLine: { show: false }, axisLabel: { color: MUTED, fontSize: 11, formatter: /* 净值坐标刻度固定三位小数 */ function (v) { return v.toFixed(3); } } })
      ],
      series: [
        { name: '份额', type: 'line', data: shares, showSymbol: false, connectNulls: false,
          lineStyle: { width: 1.8, color: BLUE }, itemStyle: { color: BLUE }, areaStyle: { color: 'rgba(43,108,176,.08)' } },
        { name: '单位净值', type: 'line', yAxisIndex: 1, data: nav, showSymbol: false, connectNulls: false,
          lineStyle: { width: 1.2, color: AMBER, type: 'dashed' }, itemStyle: { color: AMBER } }
      ]
    };
  }

  /* ---------- 单只 ETF：净申赎估算（柱，正红负绿，留存期前留空） ---------- */
  /** 构建按净申购和净赎回方向着色的金额图。 */
  function flowTrendOption(d) {
    var data = d.flow.map(/* 将有效净额与交易日配对，保留未覆盖日 */ function (v, i) { return v === null ? null : [d.dates[i], round4(v)]; });
    return {
      animation: false,
      tooltip: Object.assign(tooltipStyle(), { formatter: /* 展示选中交易日的净额，未覆盖时返回空提示 */ function (ps) {
        var p = ps[0];
        if (!p || !p.value || p.value[1] === null || p.value[1] === undefined) return null;
        var v = p.value[1];
        return '<b>' + p.axisValue + '</b><br/>' + (v >= 0 ? '净申购' : '净赎回') + '估算：' + fmtNum(Math.abs(v), 2) + ' 亿元';
      } }),
      grid: { left: 60, right: 24, top: 28, bottom: 32 },
      xAxis: catAxis(d.dates),
      yAxis: valAxis({ name: '净申赎估算(亿元)', nameTextStyle: { color: MUTED, fontSize: 11 }, axisLabel: { color: MUTED, fontSize: 11, formatter: fmtAxis }, scale: false }),
      series: [{ type: 'bar', name: '净申赎估算', data: data, barMaxWidth: 10,
        itemStyle: { color: /* 按净额方向选择柱形颜色 */ function (p) { return colorOf(p.value && p.value[1]); }, borderRadius: [1, 1, 0, 0] } }]
    };
  }

  window.UTIL = {
    RED: RED, GREEN: GREEN, INK: INK, MUTED: MUTED, BLUE: BLUE, AMBER: AMBER, PALETTE: PALETTE,
    fmtNum: fmtNum, fmtSigned: fmtSigned, pctClass: pctClass, colorOf: colorOf, round4: round4,
    tooltipStyle: tooltipStyle, catAxis: catAxis, valAxis: valAxis, legend: legend, fmtAxis: fmtAxis,
    poolVolumeDailyOption: poolVolumeDailyOption, poolSplitOption: poolSplitOption, poolVolumeMinuteOption: poolVolumeMinuteOption,
    shareTrendOption: shareTrendOption, flowTrendOption: flowTrendOption
  };
})();
