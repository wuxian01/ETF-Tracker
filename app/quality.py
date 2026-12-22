"""v2 证据、选值与排除原因。写操作使用调用者事务，冲突时同步撤回有效值。"""
import hashlib
import json
from datetime import datetime
from decimal import Decimal

from .source_check.normalize import SCHEMA, iso, normalize, symbol
from .source_check.plan import SOURCES
from .store import SHANGHAI

# 只允许已审核的字段语义。同一交易所的原表和 SDK 并非两个独立来源。
UNITS = {"sse": "万份", "szse": "份", "sh": "份", "sz": "份",
         "nav": "元/份", "ths": "元/份", "js": "元/份",
         "sina": "份", "em": "手"}
PRIORITY = ("sse", "szse", "sh", "sz", "nav", "js", "ths", "sina", "em", "minute")
KEY = "code=%s AND kind=%s AND ts=%s AND freq=%s AND adj=%s"


def encode(value):
    """用稳定字段顺序编码原行，保留十进制文本，禁止在 JSON 中写非有限浮点数。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, allow_nan=False)


def issue(c, code, kind, key, reason, evidence):
    """按业务键和证据去重登记异常；同一问题再次出现时取消此前的解决标记。"""
    c.exec_driver_sql("""INSERT INTO quality_issue(code,kind,key_text,method,reason,evidence)
        VALUES (%s,%s,%s,'v2',%s,%s) ON CONFLICT (code,kind,key_text,method,reason,evidence)
        DO UPDATE SET resolution=NULL""", (code, kind, str(key), reason, str(evidence)))


def save(c, code, kind, ts, endpoint, batch, locator, raw, unit, *,
         value=None, payload=None, reason=None, supersedes=None, fetched=None):
    """追加一行有来源的观测，返回证据编号。缺日期或字段无效仍保留原值。

    ts 为上海业务时间，locator 为批次内的请求与行位置。重复写入相同内容复用
    原编号。supersedes 必须显式引用同来源同业务键的旧证据，不能以抓取较晚
    推断历史修订。调用者负责事务及后续选值。
    """
    provider = SOURCES.get(endpoint, ("unknown",))[0]
    freq = {"minute": "1m", "quote": "spot"}.get(kind, "1d")
    # 旧混合来源无法靠代码前缀证明，保留标签但不将其提升为交易所数据。
    if provider == "unknown":
        reason = "来源待核"
    if not ts:
        reason = reason or "日期未知"
    if value is None and not reason:
        raise ValueError("缺少有效值或拒绝依据")
    if supersedes is not None:
        prior = c.exec_driver_sql(f"""SELECT id FROM source_observation
            WHERE {KEY} AND provider=%s AND id=%s AND rejection IS NULL""",
            (code, kind, ts, freq, "none", provider, supersedes)).first()
        if not prior or reason:
            raise ValueError("修订依据不匹配")

    # 因子对应原行中要换算的字段。10000 份乘 0.01 得到 100 手；未知单位不填。
    factor = {"万份": "10000", "手": "1", "元/份": "1", "元": "1"}.get(unit)
    if unit == "份":
        factor = "0.01" if kind in ("日线", "minute") else "1"
    body = encode(raw)
    # 对源字段取摘要，避免不同原值换算后相同，导致证据被误合并。
    digest = hashlib.sha256(body.encode()).hexdigest()
    row = c.exec_driver_sql("""INSERT INTO source_observation
        (code,kind,ts,freq,adj,provider,endpoint,batch,locator,digest,raw,unit,factor,
         fetched_at,value,payload,rejection,supersedes)
        VALUES (%s,%s,%s,%s,'none',%s,%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s::jsonb,%s,%s)
        ON CONFLICT DO NOTHING RETURNING id""",
        (code, kind, ts, freq, provider, endpoint, batch, locator, digest, body, unit, factor,
         fetched or datetime.now(SHANGHAI), value, encode(payload), reason, supersedes)).first()
    if not row:
        row = c.exec_driver_sql("""SELECT id FROM source_observation WHERE
            batch=%s AND provider=%s AND endpoint=%s AND code=%s AND kind=%s
            AND locator=%s AND digest=%s""", (batch, provider, endpoint, code, kind, locator, digest)).one()
    if reason:
        issue(c, code, kind, ts, reason, row.id)
    return row.id


def observe(c, code, endpoint, raw, batch, locator, expected, **metadata):
    """从候选原表提取真实所属日和字段，返回观测编号，拒绝行也留存。

    expected 为允许的 ISO 交易日集合。上交所 5993238.77 万份精确转为
    59932387700 份，SDK 尾差不能取整。只接受单位净值对应日期，不能使用
    查询日期代替。实际取值和复验共用相同十进制规则。
    """
    kind, field, _ = SCHEMA[endpoint]
    day = iso(raw.get(field))
    data = normalize(endpoint, raw, {})
    reason = data.get("reason")
    # 全市场表必须校验行代码；单产品返回没有代码时按请求身份归属。
    actual = raw.get("SEC_CODE", raw.get("基金代码", raw.get("代码", code)))
    if symbol(actual) != code:
        reason = "代码不符"
    elif not day or day not in expected or day > datetime.now(SHANGHAI).date().isoformat():
        reason = "所属日不符" if day else "日期未知"
    elif endpoint in ("js", "ths") and not reason:
        # 对照接口能发现异值，但未被批准替代天天基金的历史单位净值。
        reason = "仅作净值对照"
    payload = data.get("value")
    field = {"份额": "份", "净值": "元/份", "日线": "收"}[kind]
    return save(c, code, kind, day, endpoint, batch, locator, raw, UNITS[endpoint],
                value=None if reason else Decimal(payload[field]), payload=payload,
                reason=reason, **metadata)


def rank(row):
    """等值候选先按入口质量与业务优先级，再按抓取时间降序和稳定证据键排序。"""
    return (PRIORITY.index(row.endpoint), -row.fetched_at.timestamp(), row.provider,
            row.digest, row.locator, row.batch)


def resolve(c, code, kind, ts):
    """选择同一业务键的 v2 记录，返回选中行，缺失或冲突时返回 None。

    当前接口没有经核实的舍入步长，因此只接受各字段十进制等值。显式修订
    淘汰旧编号，其余异值不得被来源顺序掩盖。调用者须持有采集锁和写事务。
    """
    key = (code, kind, ts, "1m" if kind == "minute" else "1d", "none")
    rows = c.exec_driver_sql(f"""SELECT * FROM source_observation WHERE {KEY}
        AND rejection IS NULL""", key).all()
    replaced = {r.supersedes for r in rows}
    eligible = [r for r in rows if r.id not in replaced]
    # 整行逐列核对，例如收盘相同但成交额不同也不能直接合并。
    signatures = {(r.value, tuple(sorted((k, Decimal(v)) for k, v in (r.payload or {}).items())))
                  for r in eligible}
    old = c.exec_driver_sql(f"""DELETE FROM effective_record WHERE {KEY} AND method='v2'
        RETURNING value""", key).scalar()
    # 在独立采集与完整重算之间禁止读取失效金额。净值只影响当日，份额还影响下一开市日。
    if kind in ("份额", "净值") and (not eligible or len(signatures) != 1 or old != eligible[0].value):
        c.exec_driver_sql("""UPDATE flow_daily SET flow=NULL,cover=0
            WHERE method='v2' AND code=%s AND (trade_date=%s::date OR
            (%s='份额' AND trade_date=(SELECT min(trade_date) FROM flow_daily
              WHERE method='v2' AND code=%s AND trade_date>%s::date)))""",
            (code, ts, kind, code, ts))
    # 缺口记录稳定引用候选编号，重复重算不会为同一组异值新增问题。
    if len(signatures) != 1:
        reason = "来源冲突" if eligible else "无有效值"
        issue(c, code, kind, ts, reason, encode(sorted(r.id for r in eligible)))
        return None

    best = min(eligible, key=rank)
    c.exec_driver_sql("""INSERT INTO effective_record
        (code,kind,ts,freq,adj,method,observation_id,value,payload)
        VALUES (%s,%s,%s,%s,%s,'v2',%s,%s,%s::jsonb)""",
        (*key, best.id, best.value, encode(best.payload)))
    # 只解决选值类缺口，原始拒绝原因始终保留用于复查。
    c.exec_driver_sql("""UPDATE quality_issue SET resolution=%s WHERE code=%s AND kind=%s
        AND key_text=%s AND method='v2' AND reason IN ('来源冲突','无有效值','缺日','缺分钟')""",
        (f"采用证据 {best.id}", code, kind, str(ts)))
    return best


def source_time(value):
    """解析带完整日期的行情时间，返回上海时区时刻，纯日期或只有时分时返回空。

    来源省略时区时按本地市场解释。不能把跨日迟到的 15:00 拼上抓取日，
    否则上一交易日收盘行情会覆盖今天早盘。
    """
    text = str(value).strip()
    if len(text) < 16 or text[10] not in (" ", "T"):
        return None
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp.astimezone(SHANGHAI) if stamp.tzinfo else stamp.replace(tzinfo=SHANGHAI)


def minute_values(row, unit, cumulative=False):
    """校验一根分钟线，返回收盘价、整行标准值与拒绝原因。原始量和单位另存。

    已确认的 10000 份与 100 手均换成 100 手，40000 元对应均价 4 元。
    量价只用于反证字段声明，不能靠一个价格阈值猜单位。累计快照不参与。
    """
    if cumulative:
        return None, None, "累计量"
    if unit not in ("手", "份"):
        return None, None, "分钟单位待核"
    try:
        values = [Decimal(str(row[k])) for k in ("开盘", "收盘", "最高", "最低", "成交量", "成交额")]
    except (KeyError, ArithmeticError, ValueError):
        return None, None, "分钟字段缺失"
    if not all(v.is_finite() for v in values):
        return None, None, "分钟字段非法"
    opening, close, high, low, volume, amount = values
    if not (0 < low <= close <= high and low <= opening <= high and volume >= 0 and amount >= 0):
        return None, None, "分钟量价非法"

    # 无成交时只能确认量额同时为零。非零时要求仅声明的量纲能落在高低价之间。
    factor = 100 if unit == "份" else 1
    if volume == 0:
        if amount:
            return None, None, "零量非零额"
    else:
        matches = {f for f in (1, 100) if low <= amount * f / (volume * 100) <= high}
        if matches != {factor}:
            return None, None, "分钟量价不符"
    return close, {"开": str(opening), "高": str(high), "低": str(low),
                   "手": str(volume / factor), "元": str(amount)}, None
