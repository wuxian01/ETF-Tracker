"""v2 隔离采集。日频命令共享交易日清单，候选选值与结果失效在同一事务内完成。"""
import time
from datetime import date, datetime, timedelta

from .. import calendar, config, quality, store, writers
from ..source_check.capture import failure, fetch
from ..source_check.normalize import SCHEMA, iso, symbol
from ..source_check.plan import SOURCES


def windows(days):
    """将有序交易日切为最长 31 个自然日的闭区间，返回每段实际应测日。

    例如 1 月 1 日和 2 月 1 日不能放进同段。按源请求自然日跨度切分，
    不用固定行数猜测长假，也不产生重复端点。
    """
    segment = []
    for day in days:
        if segment and (date.fromisoformat(day) - date.fromisoformat(segment[0])).days >= 31:
            yield segment
            segment = []
        segment.append(day)
    if segment:
        yield segment


def targets(conn, codes, count, end, *, with_base=True):
    """为每个实际市场取 count 个开市日，默认额外取一日基期，拒绝不完整日历。

    返回市场到（代码列表、升序日期）的映射。基期只用于取得份额，
    例如 catchup 5 只计五日覆盖，但需六个开市日的份额证据。
    """
    # 纯净值、日线与分钟任务不依赖份额基期，首日就可以取样。
    rows = store.query(conn, "SELECT code,market FROM instrument WHERE code=ANY(%s) ORDER BY code",
                       (list(codes),)).all()
    by_market = {}
    for row in rows:
        by_market.setdefault(row["market"], []).append(row["code"])
    if sum(map(len, by_market.values())) != len(set(codes)):
        raise ValueError("存在未初始化的标的")
    return {m: (pool, calendar.verified_days(conn, m, count + int(with_base), end))
            for m, pool in by_market.items()}


class Round:
    """同一轮共享限流状态及原始行定位，避免对同一市场逐只重复请求。"""

    def __init__(self, conn, request=fetch):
        """为调用方已持有作业锁的连接分配批次，测试可注入离线表。"""
        self.conn = conn
        self.request = request
        self.batch = store.new_batch_id()
        self.stopped = set()
        self.errors = []
        self.calls = 0
        self.found = set()

    def read(self, endpoint, args):
        """按提供者串行请求原表，返回列名与行数据，受限或异常时返回空表。

        同轮一个接口明确限流后停用该提供者全部入口，仅记录异常类型。
        网络请求发生在写事务之外，避免等待上游时阻塞读写。
        """
        provider = SOURCES[endpoint][0]
        if provider in self.stopped:
            return []
        # 各入口共享请求间隔，下限两秒。已停用的来源在等待之前直接跳过。
        if self.calls:
            time.sleep(max(2, config.REQUEST_INTERVAL_SEC))
        self.calls += 1
        try:
            table = self.request(endpoint, args)
            return [dict(zip(table["columns"], r, strict=True)) for r in table["data"]]
        except Exception as exc:
            reason = failure(exc)
            self.errors.append(f"{endpoint}/{self.calls} {reason} {type(exc).__name__}")
            if reason in ("限流", "拒绝访问"):
                self.stopped.add(provider)
            return []

    def ingest(self, endpoint, args, codes, days):
        """按源所属日保存候选并选值，返回本次有合格输入且未冲突的代码日期。

        全市场表必须显式命中代码。新浪全量只取目标范围；区间接口错日则
        保存拒绝依据。按整次响应处理同键异值，不能用最后一行冒充修订。
        """
        records = self.read(endpoint, args)
        kind, field, _ = SCHEMA[endpoint]
        wanted, touched, good = set(days), set(), set()
        single = codes[0] if endpoint in ("nav", "sina", "em") else None
        with store.transaction(self.conn):
            for i, row in enumerate(records):
                code = symbol(row.get("SEC_CODE", row.get("基金代码", row.get("代码", single))))
                if code not in codes:
                    continue
                day = iso(row.get(field))
                if endpoint == "sina" and day and day not in wanted:
                    continue
                ref = quality.observe(self.conn, code, endpoint, row, self.batch,
                                      f"{self.calls}/{i}", wanted)
                if day in wanted:
                    touched.add((code, day))
                    if self.conn.exec_driver_sql(
                            "SELECT rejection IS NULL FROM source_observation WHERE id=%s", (ref,)).scalar():
                        good.add((code, day))

            # 同一来源批次内缺日不能靠数据库中的旧值掩盖。
            for code, day in sorted(touched):
                best = quality.resolve(self.conn, code, kind, day)
                key = (kind, code, day)
                if best is None:
                    self.found.discard(key)
                elif (code, day) in good:
                    self.found.add(key)

    def shares(self, market, pool, dates):
        """沪市取每日万份原表，深市合并请求，截断后只补缺口一次。

        每段最多 31 个自然日。若深市七日只返回前四个开市日，
        就按缺失日合并两只基金的单日请求，限流后不再重试。
        """
        # 沪市原表只有单日入口。同一日一次请求覆盖全市场，不按基金重复抓取。
        if market == "SH":
            for d in dates:
                self.ingest("sse", {"date_string": d.replace("-", "")}, pool, [d])
            return
        # 深市先拉区间，再按天合并缺失代码。单日请求已经执行过的区间不再重试。
        for segment in windows(dates):
            self.ingest("szse", bounds(segment), pool, segment)
            if len(segment) == 1:
                continue
            for day in segment:
                missing = [c for c in pool if ("份额", c, day) not in self.found]
                if missing and "深交所" not in self.stopped:
                    self.ingest("szse", bounds([day]), missing, [day])

    def daily(self, code, dates):
        """按基金代码读取新浪未复权全量日线，在目标日期内保留整行证据。

        主源缺失时以首末缺日请求东财。只选择缺失日期，不允许拿备源某列
        拼接主源的 OHLC。两个来源都失败时交给 collect 登记缺口。
        """
        prefix = "sh" if code.startswith("5") else "sz"
        self.ingest("sina", dict(symbol=prefix + code), [code], dates)
        # 只给尚未成功的业务键降级，即使备源区间中夹有主源已成功的日期。
        missing = [d for d in dates if ("日线", code, d) not in self.found]
        if missing:
            self.ingest("em", dict(symbol=code, period="daily", adjust="", **bounds(missing)),
                        [code], missing)


def bounds(days):
    """将升序交易日的首尾转为上游闭区间参数，保留节假日造成的自然日跨度。"""
    return dict(start_date=days[0].replace("-", ""), end_date=days[-1].replace("-", ""))


def collect(conn, command, count, end, codes, request=fetch):
    """运行一次 v2 日频任务，返回应测数量、有效数量、基期及逐日缺口。

    end 是已收盘的上海日期。请求前核验日历，未核实日期拒绝写入。
    日线与净值只采目标日，份额额外采基期。缺口不补零，失败任务另记状态。
    """
    session = Round(conn, request)
    kinds = {"daily": ("日线",), "shares": ("份额",), "backfill-shares": ("份额",),
             "navs": ("净值",)}.get(command, ("日线", "份额", "净值"))
    groups = targets(conn, codes, count, end, with_base="份额" in kinds)
    expected, base = set(), set()
    run = writers.start_run(conn, command, str(end), "v2", session.batch)
    try:
        # 分市场建立分母。份额接口共享市场请求，净值和日线入口按单只调用。
        for market, (pool, days) in groups.items():
            dates = days[1:] if "份额" in kinds else days
            expected.update((k, c, d) for k in kinds for c in pool for d in dates)
            if "份额" in kinds:
                base.update(("份额", c, days[0]) for c in pool)
                session.shares(market, pool, days)
            for code in pool:
                if "日线" in kinds:
                    session.daily(code, dates)
                if "净值" in kinds:
                    session.ingest("nav", dict(fund=code, **bounds(dates)), [code], dates)

        # 目标统计不包含基期。缺基期时，即使目标数已齐也须标为部分完成。
        missing = sorted((expected | base) - session.found)
        total = len(expected & session.found)
        status = "failed" if not total else "partial" if missing else "ok"
        with store.transaction(conn):
            for kind, code, day in missing:
                # 重跑时沿用同一问题键，批次及失败入口可由 ingest_run 单独追溯。
                quality.issue(conn, code, kind, day, "缺日", "采集")
            writers.finish_run(conn, run, status, total,
                               f"缺口 {len(missing)} " + "、".join(session.errors)[:400])
        return dict(status=status, expected=len(expected), rows=total, missing=missing,
                    base=sorted(base), errors=session.errors, requests=session.calls)
    except Exception as exc:
        with store.transaction(conn):
            writers.finish_run(conn, run, "failed", 0, type(exc).__name__)
        raise


def minutes(conn, codes, now, request, unit=None):
    """逐只核验盘中已结束的分钟，返回有效根数及缺口，不将午休或未来分钟列入分母。

    now 使用上海时区。现场单位未复验前默认只保留原件。显式单位只供已验证的
    输入，时间按分钟结束标记，缺 09:32 时不得借用 09:31 或补写零成交。
    """
    day = now.date().isoformat()
    groups = targets(conn, codes, 1, now.date(), with_base=False)
    if any(days[-1] != day for _, days in groups.values()):
        return dict(status="skipped", reason="休市")
    # 以交易所本地时刻建立上午和下午两段闭合网格，开盘时刻本身还不是完整分钟。
    local = now.replace(tzinfo=None)
    expected = {local.replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(minutes=i)
                for h, m in ((9, 30), (13, 0)) for i in range(1, 121)}
    expected = {t for t in expected if t <= local}
    if not expected:
        return dict(status="skipped", reason="尚无完整分钟")

    session = Round(conn, request)
    run_id = writers.start_run(conn, "minute", day, "v2", session.batch)
    total = 0
    try:
        for code in codes:
            rows = session.read("minute", dict(symbol=code, period="1", adjust="",
                                start_date=day + " 09:30:00", end_date=day + " 15:00:00"))
            valid = set()
            with store.transaction(conn):
                for i, raw in enumerate(rows):
                    stamp = quality.source_time(raw.get("时间"))
                    ts = stamp.replace(tzinfo=None) if stamp else None
                    close, payload, reason = quality.minute_values(raw, unit)
                    if ts not in expected:
                        reason = "分钟时点不符"
                    quality.save(conn, code, "minute", ts, "minute", session.batch,
                                 f"{session.calls}/{i}", raw, unit or "未知",
                                 value=close, payload=payload, reason=reason)
                    if not reason:
                        valid.add(ts)
                # 先保存完整响应再选值，同一分钟多条冲突也只能计作一个缺口。
                chosen = {t for t in valid if quality.resolve(conn, code, "minute", t)}
                total += len(chosen)
                for t in expected - chosen:
                    quality.issue(conn, code, "minute", t, "缺分钟", "minute")
        count = len(codes) * len(expected)
        status = "ok" if total == count else "partial" if total else "failed"
        with store.transaction(conn):
            writers.finish_run(conn, run_id, status, total, f"缺分钟 {count-total} " + "、".join(session.errors))
        return dict(status=status, rows=total, missing=count-total, errors=session.errors)
    except Exception as exc:
        with store.transaction(conn):
            writers.finish_run(conn, run_id, "failed", 0, type(exc).__name__)
        raise


def run(conn, command, arg=None, force=False):
    """在 CLI 会话锁内选择 v2 采集窗口，返回本轮覆盖及必要的重算结果。

    日频命令的上界只到已收盘日。指定日期必须逐市场核实，不能把休市日悄悄
    替换成前一天。强制日更只跳过当天门禁，不跳过日历或字段校验。
    """
    from .. import flow_v2

    codes = config.pool_codes()
    now = datetime.now(store.SHANGHAI)
    if command == "minute":
        return minutes(conn, codes, now, fetch)
    # 14:59 仍以昨日为查询上界；15:00 起允许拉取当日，未披露的字段保留缺口。
    end = (now - timedelta(hours=15)).date()
    defaults = {"shares": 1, "backfill-shares": 120, "navs": config.NAV_INCREMENT_DAYS,
                "update": config.NAV_INCREMENT_DAYS}
    count = int(arg) if arg and command in ("backfill-shares", "catchup") else defaults.get(command, 30)
    if count < 1:
        raise ValueError("回看天数必须为正")
    if command == "shares" and arg:
        target = date.fromisoformat(arg)
        if target > end or any(days[-1] != arg for _, days in targets(conn, codes, 1, target, with_base=False).values()):
            raise ValueError("目标日尚未收盘或不是开市日")
        end = target
    if command == "update" and not force:
        if end != now.date() or any(days[-1] != str(end) for _, days in targets(conn, codes, 1, end, with_base=False).values()):
            return dict(status="skipped", reason="尚未收盘或休市")

    # 即使只有部分数据可用，也要撤回已失效的金额，不让旧估算填充缺口。
    result = collect(conn, command, count, end, codes, request=fetch)
    if command in ("update", "all", "catchup"):
        result["coverage"] = flow_v2.recompute(conn, codes, end)
    return result
