"""查询层：把 PostgreSQL 数据组装为 API 返回结构。与原型 DAO 的字段对齐，前端可直接替换。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection

from .. import config, flow_v2
from ..calendar import last_completed_trading_day, verified_days
from ..store import query
from ..flows import flow_summaries


def bar_query(conn, sql, params=()):
    """在同一快照下按选定版本读整行行情，兼容 v1 的 bar 字段与展示单位。

    v2 使用已选择的标准值，原始成交量不能再次除以 100。只对内部固定行情
    查询使用此公共表表达式，客户端参数仍交给驱动绑定。
    """
    if config.FLOW_METHOD_VERSION == "v2":
        # 用投影隔离旧行情主键，避免试算改写 v1 正在使用的日线与分钟行。
        # 日线的业务键是当天零点，必须推迟至收盘后可见，分钟按结束时刻直接比较。
        sql = """WITH bar AS (
            SELECT code,ts,freq,adj,value AS close,
              (payload->>'开')::numeric AS open,(payload->>'高')::numeric AS high,
              (payload->>'低')::numeric AS low,(payload->>'手')::numeric AS volume,
              (payload->>'元')::numeric AS amount
            FROM effective_record WHERE method='v2' AND kind IN ('日线','minute')
              AND adj='none' AND ts + CASE WHEN freq='1d' THEN interval '15 hours'
                  ELSE interval '0' END <= transaction_timestamp() AT TIME ZONE 'Asia/Shanghai'
        ) """ + sql
    return query(conn, sql, params)


def _number(value: Decimal | None) -> float | None:
    """保留原 API 的 JSON 数值类型，仅在响应边界转换 NUMERIC。"""
    return float(value) if value is not None else None


def _yuan_to_yi(v: Decimal | None) -> float | None:
    """将元换算为亿元并保留两位小数，缺失金额仍为空。"""
    return float(round(v / 100_000_000, 2)) if v is not None else None


def _fen_to_yishou(v: Decimal | None) -> float | None:
    """入库单位是手；页面按万手展示。"""
    return float(round(v / 10_000, 2)) if v is not None else None


def _fen_to_yi(v: Decimal | None) -> float | None:
    """份额入库单位是份；页面按亿份展示。"""
    return float(round(v / 100_000_000, 4)) if v is not None else None


def _meta(conn: Connection) -> dict:
    """按最新日线和应有开市日判断滞后，最多显示 60 日，附已结束的任务数。

    v2 使用上海收盘时点和已确认的完整日历。无法证实时返回 unknown，
    区别于已核实没有滞后的 fresh。旧版本继续按现有日历估算。
    """
    row = bar_query(conn, "SELECT MAX(ts)::date::text d FROM bar WHERE freq='1d'").fetchone()
    last = row["d"] if row else None
    runs = query(conn, "SELECT status, COUNT(*) n FROM ingest_run WHERE finished_at IS NOT NULL GROUP BY status").fetchall()
    # 数据新鲜度：最新数据日 vs 应有交易日，按交易日历计滞后天数
    if config.FLOW_METHOD_VERSION == "v2":
        # 未公布的日历不能作为新鲜度依据。无法确认截止日或中间日时返回未知。
        end = flow_v2.cutoff(conn)
        try:
            expected = verified_days(conn, "SH", 1, end)[0]
        except ValueError:
            expected = None
    else:
        expected = last_completed_trading_day(conn)
    stale_days = None
    stale_level = "unknown"
    if last and expected and config.FLOW_METHOD_VERSION == "v2":
        # 日期连续性检查包括休市日，避免漏一条日历就少算一天滞后。
        span = query(conn, """SELECT count(*) AS days, count(*) FILTER
            (WHERE is_open=1 AND trade_date>%s) AS lag FROM trading_calendar
            WHERE market='SH' AND confidence='verified' AND trade_date BETWEEN %s AND %s""",
            (last, last, expected)).one()
        if last <= expected and span["days"] == (datetime.fromisoformat(expected) - datetime.fromisoformat(last)).days + 1:
            stale_days = min(60, span["lag"])
    elif last and expected:
        cur = last
        stale_days = 0
        for _ in range(60):
            nxt = query(conn, "SELECT MIN(trade_date)::text d FROM trading_calendar WHERE market='SH' AND is_open=1 AND trade_date>%s",
                (cur,)).fetchone()["d"]
            if not nxt or nxt > expected:
                break
            stale_days += 1
            cur = nxt
    if stale_days is not None:
        stale_level = "fresh" if stale_days == 0 else ("stale" if stale_days >= 3 else "lagging")
    return {
        "asOf": last,
        "expectedDate": expected,
        "staleDays": stale_days,
        "staleLevel": stale_level,
        "fetchedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": "真实数据：新浪（日线）/ 深交所・上交所（份额）/ 东财（净值）",
        "isMock": False,
        "runs": {r["status"]: r["n"] for r in runs},
    }


def list_pool(conn: Connection) -> list[dict]:
    """返回在池基金及披露主体，按配置的指数顺序和代码排列。"""
    rows = query(conn, "SELECT code, name, index_name, holders FROM instrument WHERE in_pool=1 ORDER BY code").fetchall()
    import json
    out = []
    for r in rows:
        out.append({"code": r["code"], "name": r["name"], "index": r["index_name"], "holders": json.loads(r["holders"] or "[]")})
    # 按指数顺序排序，同指数内按代码
    order = {k: i for i, k in enumerate(config.INDEX_ORDER)}
    # 未配置的指数放在最后，同一指数内按代码稳定排列。
    out.sort(key=lambda x: (order.get(x["index"], 99), x["code"]))
    return out


def _pct(a: Decimal | None, b: Decimal | None) -> float | None:
    """计算相对基准 b 的涨跌百分比，缺值或基准为零时返回空值。"""
    return float(round((a / b - 1) * 100, 2)) if a is not None and b else None


def quote(conn: Connection, code: str) -> dict:
    """优先返回源时间可核实的快照，缺少有效快照时回退日线；抓取时间不代表成交时点。"""
    q = query(conn, "SELECT * FROM quote_latest WHERE code=%s", (code,)).fetchone()
    d1 = bar_query(conn, "SELECT ts::date::text AS ts, close, volume, amount FROM bar WHERE freq='1d' AND code=%s ORDER BY ts DESC LIMIT 2", (code,)).fetchall()
    # 旧库的纯时分无法证明业务日期，v2 不把它作为可靠的盘中报价。
    if q and q["price"] is not None and (config.FLOW_METHOD_VERSION != "v2" or q["observed_at"]):
        return {"code": code, "price": _number(q["price"]), "prevClose": _number(q["prev_close"]), "pct": _number(q["pct"]), "iopv": _number(q["iopv"]),
                "premium": _number(q["premium"]), "volume": _fen_to_yishou(q["volume"]), "amount": _yuan_to_yi(q["amount"]),
                "quoteTime": q["quote_time"] or None, "source": q["source"], "status": q["status"]}
    if len(d1) >= 1:
        cur = d1[0]
        prev = d1[1]["close"] if len(d1) >= 2 else None
        return {"code": code, "price": _number(cur["close"]), "prevClose": _number(prev), "pct": _pct(cur["close"], prev), "iopv": None, "premium": None,
                "volume": _fen_to_yishou(cur["volume"]), "amount": _yuan_to_yi(cur["amount"]), "quoteTime": cur["ts"] + " 15:00:00",
                "source": "daily_bar", "status": "ok"}
    return {"code": code, "price": None, "prevClose": None, "pct": None, "iopv": None, "premium": None, "volume": None,
            "amount": None, "quoteTime": None, "source": None, "status": "missing"}


def pool_daily(conn: Connection, n: int = 60) -> dict:
    """按当前版本的日线汇总全池成交量和成交额，按跟踪指数拆分成交额。

    n 为有行情的日期数。先累计手和元，再换算成万手与亿元，避免逐只舍入。
    """
    dates = [r["d"] for r in bar_query(conn, "SELECT DISTINCT ts::date::text d FROM bar WHERE freq='1d' ORDER BY d DESC LIMIT %s", (n,)).fetchall()][::-1]
    if not dates:
        return {"label": "no_data", "dates": [], "volume": [], "amount": [], "byIndex": {}, "count": 0}
    rows = bar_query(conn, "SELECT b.ts::date::text AS ts, b.volume, b.amount, i.index_name FROM bar b JOIN instrument i ON i.code=b.code "
        "WHERE b.freq='1d' AND b.ts>=%s AND i.in_pool=1", (dates[0],)).fetchall()
    vol, amt = {d: Decimal(0) for d in dates}, {d: Decimal(0) for d in dates}
    by_idx: dict[str, dict[str, Decimal]] = {k: {d: Decimal(0) for d in dates} for k in config.INDEX_ORDER}
    # 先按原始精度累计，再统一换算单位，避免逐只取整放大误差。
    for r in rows:
        vol[r["ts"]] += r["volume"] or 0
        amt[r["ts"]] += r["amount"] or 0
        if r["index_name"] in by_idx:
            by_idx[r["index_name"]][r["ts"]] += r["amount"] or 0
    return {
        "label": "真实数据", "dates": dates,
        "volume": [_fen_to_yishou(vol[d]) for d in dates],
        "amount": [_yuan_to_yi(amt[d]) for d in dates],
        "byIndex": {k: [_yuan_to_yi(v) for v in m.values()] for k, m in by_idx.items()},
        "indexOrder": config.INDEX_ORDER,
        "count": len(list_pool(conn)),
    }


def pool_minute(conn: Connection, day_offset: int = 0) -> dict:
    """按有分钟数据的日期倒序选日，汇总同一分钟的成交量额，越界返回空序列。

    day_offset 为零时取最近一天。仅纳入分钟明细，绝不叠加盘中累计快照。
    """
    dates = [r["d"] for r in bar_query(conn, "SELECT DISTINCT ts::date::text d FROM bar WHERE freq='1m' ORDER BY d DESC LIMIT 5").fetchall()]
    if day_offset >= len(dates):
        return {"label": "no_data", "date": None, "bars": [], "count": 0}
    d = dates[day_offset]
    rows = bar_query(conn, "SELECT to_char(ts, 'HH24:MI') t, SUM(volume) v, SUM(amount) a FROM bar WHERE freq='1m' AND ts::date=%s GROUP BY t ORDER BY t",
        (d,)).fetchall()
    return {"label": "真实数据", "date": d,
            "bars": [{"t": r["t"], "volume": _fen_to_yishou(r["v"]), "amount": _yuan_to_yi(r["a"])} for r in rows],
            "count": len(list_pool(conn))}


def pool_flow(conn: Connection, n: int = 60) -> dict:
    """按当前版本汇总最近 n 个交易日，金额先按元合计再换算为亿元。

    v2 采用经核实的开市日轴。无人覆盖的末日显示空值，真实零元保留覆盖；
    旧版本保留原先只显示有覆盖日期的契约。空库不合成历史记录。
    """
    method = config.FLOW_METHOD_VERSION
    end = flow_v2.cutoff(conn)
    # 同时约束日期选择和求和，避免未选版本把最新交易日向后推移。
    if method == "v2":
        # 在已入池的首笔历史之后补出空白开市日，LEFT JOIN 才能保留无人覆盖的末日。
        rows = query(conn, """WITH selected AS (
                SELECT f.* FROM flow_daily f JOIN instrument i USING(code)
                WHERE i.in_pool=1 AND f.method=%s AND f.trade_date<=%s
            ), days AS (
                SELECT trade_date FROM selected
                UNION SELECT trade_date FROM trading_calendar
                WHERE market IN (SELECT market FROM instrument WHERE in_pool=1)
                  AND is_open=1 AND confidence='verified'
                  AND trade_date BETWEEN (SELECT min(trade_date) FROM selected) AND %s
            )
            SELECT d.trade_date::text AS d,sum(f.flow) AS amount,count(DISTINCT f.code) AS covered
            FROM days d LEFT JOIN selected f ON d.trade_date=f.trade_date AND f.cover=1 AND f.flow IS NOT NULL
            GROUP BY d.trade_date ORDER BY d.trade_date DESC LIMIT %s""",
            (method, end, end, n)).all()[::-1]
    else:
        rows = query(conn, """
            SELECT trade_date::text AS d,sum(flow) AS amount,count(DISTINCT code) AS covered
            FROM flow_daily WHERE method=%s AND cover=1 AND trade_date<=%s
            GROUP BY trade_date ORDER BY trade_date DESC LIMIT %s""", (method, end, n)).all()[::-1]
    if not rows:
        return {"label": "no_data", "dates": [], "flow": [], "cover": [], "count": 0, "retainFrom": None}
    retain = query(conn, """SELECT MIN(f.trade_date)::text m FROM flow_daily f JOIN instrument i USING(code)
        WHERE method=%s AND trade_date<=%s AND (i.in_pool=1 OR %s='v1')""", (method, end, method)).one()["m"]
    return {"label": "真实数据", "dates": [r["d"] for r in rows],
            "flow": [_yuan_to_yi(r["amount"]) for r in rows],
            "cover": [r["covered"] for r in rows], "count": len(list_pool(conn)), "retainFrom": retain}


def daily_bars(conn: Connection, code: str, n: int = 120) -> dict:
    """读取当前版本最近 n 条日线并按升序输出。成交量用万手、成交额用亿元。

    先倒序限定条数再反转，确保日期数组与价格逐项对应；没有记录时均返回空数组。
    """
    rows = bar_query(conn, "SELECT ts::date::text AS ts, open, high, low, close, volume, amount FROM bar WHERE freq='1d' AND code=%s ORDER BY ts DESC LIMIT %s",
        (code, n)).fetchall()[::-1]
    return {"code": code, "label": "真实数据", "dates": [r["ts"] for r in rows],
            "bars": [{"open": _number(r["open"]), "high": _number(r["high"]), "low": _number(r["low"]), "close": _number(r["close"]),
                      "volume": _fen_to_yishou(r["volume"]), "amount": _yuan_to_yi(r["amount"])} for r in rows]}


def minute_bars(conn: Connection, code: str, day_offset: int = 0) -> dict:
    """按有记录的日期倒序选日，保留完整时刻以输出时分，缺分钟不补零。"""
    dates = [r["d"] for r in bar_query(conn, "SELECT DISTINCT ts::date::text d FROM bar WHERE freq='1m' AND code=%s ORDER BY d DESC LIMIT 5", (code,)).fetchall()]
    if day_offset >= len(dates):
        return {"code": code, "label": "no_data", "date": None, "bars": []}
    d = dates[day_offset]
    rows = bar_query(conn, "SELECT ts::text AS ts, open, high, low, close, volume, amount FROM bar WHERE freq='1m' AND code=%s AND ts::date=%s ORDER BY ts",
        (code, d)).fetchall()
    return {"code": code, "label": "真实数据", "date": d,
            "bars": [{"t": r["ts"][11:16], "price": _number(r["close"]), "volume": _fen_to_yishou(r["volume"]),
                      "amount": _yuan_to_yi(r["amount"])} for r in rows]}


def share_nav(conn: Connection, code: str) -> dict:
    """按日期输出份额（亿份）和单位净值（元每份），空字段不补零。

    v2 额外提供与净申赎相同口径的份额变化，缺失基期或事件待核时返回空值。
    v1 继续读取原表，以保留历史接口行为。
    """
    if config.FLOW_METHOD_VERSION == "v2":
        data = flow_v2.series(conn, code)
        dates = [str(r["day"]) for r in data]
        return dict(code=code, label="真实数据", dates=dates,
                    shares=[_fen_to_yi(r["shares"]) for r in data],
                    shareChange=[_fen_to_yi(r["delta"]) for r in data],
                    nav=[_number(r["nav"]) for r in data],
                    retainFrom=next((str(r["day"]) for r in data if r["shares"] is not None), None),
                    shareDays=sum(r["shares"] is not None for r in data),
                    navDays=sum(r["nav"] is not None for r in data))
    sh = query(conn, "SELECT trade_date::text AS trade_date, shares FROM share_daily WHERE code=%s AND shares IS NOT NULL ORDER BY trade_date", (code,)).fetchall()
    # 以份额行作为横轴，同日多来源行会保留，展示天数可能包含重复日期。
    nv = query(conn, "SELECT trade_date::text AS trade_date, nav FROM nav_daily WHERE code=%s AND nav IS NOT NULL ORDER BY trade_date", (code,)).fetchall()
    nav_map = {r["trade_date"]: r["nav"] for r in nv}
    # 以份额日期为主轴，对齐净值
    dates = [r["trade_date"] for r in sh]
    return {"code": code, "label": "真实数据", "dates": dates, "shares": [_fen_to_yi(r["shares"]) for r in sh],
            "nav": [_number(nav_map.get(d)) for d in dates], "retainFrom": dates[0] if dates else None,
            "shareDays": len(dates), "navDays": sum(1 for d in dates if d in nav_map)}


def flow(conn: Connection, code: str) -> dict:
    """返回同一版本的日序列与窗口，按元累计后仅在接口边界转换为亿元。

    v2 以交易日补齐尚未重算的空位；若末日缺源，昨日有效值不能移为今日。
    无历史时仍返回空序列。
    """
    method = config.FLOW_METHOD_VERSION
    end = flow_v2.cutoff(conn)
    rows = query(conn, """SELECT trade_date::text AS trade_date,flow,cover FROM flow_daily
        WHERE code=%s AND method=%s AND trade_date<=%s ORDER BY trade_date""",
        (code, method, end)).all()
    by_day = {r["trade_date"]: r["flow"] if r["cover"] else None for r in rows}
    # 先补齐开市日再截取窗口。例如末日缺失仍占近五日的一格，不能向前多取一天。
    if by_day and method == "v2":
        for r in query(conn, """SELECT trade_date::text AS d FROM trading_calendar JOIN instrument USING(market)
            WHERE code=%s AND confidence='verified' AND is_open=1 AND trade_date BETWEEN %s AND %s""",
            (code, min(by_day), end)):
            by_day.setdefault(r["d"], None)
    dates = sorted(by_day)
    values = [by_day[d] for d in dates]
    values_yi = [_yuan_to_yi(v) for v in values]
    s = flow_summaries(values)
    return {"code": code, "label": "真实数据", "dates": dates,
            "flow": values_yi,
            "today": _win(s["today"]), "yesterday": _win(s["yesterday"]), "d5": _win(s["d5"]), "d20": _win(s["d20"]),
            "retainFrom": rows[1]["trade_date"] if len(rows) > 1 else None}


def _win(w: dict) -> dict:
    """将窗口元合计转为亿元，保留有效天数并区分无数据和真实零元。"""
    return {"value": _yuan_to_yi(w["value"]), "days": w["days"], "window": w["window"]}


def ingest_runs(conn: Connection, limit: int = 20) -> list[dict]:
    """读取最近的任务日志，将数据库日期与起止时间转换为接口字符串。"""
    rows = query(conn, "SELECT id, job, target_date, source, status, rows, note, started_at, finished_at FROM ingest_run ORDER BY id DESC LIMIT %s",
        (limit,)).fetchall()
    return [{**dict(r), "target_date": r["target_date"].isoformat(),
             **{key: r[key].strftime("%Y-%m-%d %H:%M:%S") if r[key] else None
                for key in ("started_at", "finished_at")}} for r in rows]


def pool_table(conn: Connection) -> list[dict]:
    """按基金组装最新报价、份额和估算汇总，末日不可比时隐藏份额变化。"""
    out = []
    for e in list_pool(conn):
        q = quote(conn, e["code"])
        f = flow(conn, e["code"])
        sn = share_nav(conn, e["code"])
        last_share = next((v for v in reversed(sn["shares"]) if v is not None), None)
        # v2 不能跳过缺口寻找任意更早的非空份额，折算也必须由服务端处理。
        if "shareChange" in sn:
            d_share = sn["shareChange"][-1] if sn["shareChange"] else None
        else:
            tail = sn["shares"][-2:]
            d_share = tail[1] - tail[0] if len(tail) == 2 and None not in tail else None
        out.append({**e, "quote": q, "flow": f, "lastShare": last_share, "shareChange": round(d_share, 4) if d_share is not None else None})
    return out
