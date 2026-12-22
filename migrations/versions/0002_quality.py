"""增量保存来源证据和 v2 选择，旧表的行及 v1 金额保持原样。"""
from alembic import op

revision = "0002_quality"
down_revision = "0001_pg"


def upgrade():
    """在 Alembic 事务中扩展 0001_pg，已有日历没有来源证明，初始可信度为未知。

    原始观测允许所属时点缺失，以便记录拒绝原因。有效表的主键均非空，
    数值统一用 NUMERIC，行情整行引用同一证据，防止拼出跨源 OHLC。
    """
    op.execute("""ALTER TABLE trading_calendar ADD COLUMN source TEXT,
        ADD COLUMN confidence TEXT NOT NULL DEFAULT 'unknown'
        CHECK (confidence IN ('unknown','approximate','verified'))""")
    # 历史行情的文本时点保留给旧程序，新字段只接受能解析的带日期时刻。
    op.execute("ALTER TABLE quote_latest ADD COLUMN observed_at TIMESTAMPTZ")
    op.execute("""CREATE TABLE source_observation (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        code text NOT NULL REFERENCES instrument, kind text NOT NULL,
        ts timestamp, freq text NOT NULL, adj text NOT NULL,
        provider text NOT NULL, endpoint text NOT NULL, batch text NOT NULL,
        locator text NOT NULL, digest text NOT NULL, raw jsonb NOT NULL,
        unit text NOT NULL, factor numeric, fetched_at timestamptz NOT NULL, value numeric,
        payload jsonb, rejection text, supersedes bigint REFERENCES source_observation,
        UNIQUE(batch,provider,endpoint,code,kind,locator,digest))""")
    op.execute("CREATE INDEX observation_key ON source_observation(code,kind,ts,freq,adj)")
    op.execute("""CREATE TABLE effective_record (
        code text NOT NULL REFERENCES instrument, kind text NOT NULL, ts timestamp NOT NULL,
        freq text NOT NULL, adj text NOT NULL, method text NOT NULL,
        observation_id bigint NOT NULL REFERENCES source_observation,
        value numeric NOT NULL, payload jsonb,
        PRIMARY KEY(code,kind,ts,freq,adj,method))""")
    op.execute("""CREATE TABLE quality_issue (
        code text NOT NULL REFERENCES instrument, kind text NOT NULL, key_text text NOT NULL,
        method text NOT NULL, reason text NOT NULL, evidence text NOT NULL,
        resolution text, PRIMARY KEY(code,kind,key_text,method,reason,evidence))""")
    # 旧混合批次缺少可复核原件。只索引待查的旧业务键，不伪造抓取时间和来源。
    op.execute("""INSERT INTO quality_issue(code,kind,key_text,method,reason,evidence)
        SELECT code,'份额',trade_date::text,'v2','来源待核','share_daily/' || source
        FROM share_daily WHERE source IN ('sse+szse','szse+sse','sse/szse')""")
    # 同一生效日可保留多份待核证据，但确认过的比例只能有一个。
    op.execute("""CREATE TABLE share_event (
        code text NOT NULL REFERENCES instrument, effective_date date NOT NULL,
        announced date, reference text NOT NULL CHECK (length(trim(reference))>0),
        ratio numeric, status text NOT NULL CHECK(status IN ('pending','confirmed','dismissed')),
        CHECK(status <> 'confirmed' OR (announced IS NOT NULL AND ratio IS NOT NULL
            AND ratio>0 AND ratio<'Infinity'::numeric)),
        PRIMARY KEY(code,effective_date,reference))""")
    op.execute("""CREATE UNIQUE INDEX confirmed_event ON share_event(code,effective_date)
                  WHERE status='confirmed'""")


def downgrade():
    """仅用于已备份的隔离回退，删除 v2 专属结构，按引用逆序保留旧业务表。"""
    # v2 派生值依赖即将撤回的选择规则，旧库只恢复迁移前支持的版本。
    op.execute("DELETE FROM flow_daily WHERE method='v2'")
    for table in ("share_event", "quality_issue", "effective_record", "source_observation"):
        op.drop_table(table)
    op.drop_column("quote_latest", "observed_at")
    op.drop_column("trading_calendar", "confidence")
    op.drop_column("trading_calendar", "source")
