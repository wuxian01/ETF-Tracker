"""追加机构、报告版本、复核历史和持仓。保留已有日频业务表。"""
from alembic import op

revision = "0004_disclosure"
down_revision = "0003_history_coverage"


def upgrade():
    """在 0003 基础上创建披露档案，静态标签只提供机构身份。

    机构名称固定在本次迁移，避免将来修改配置后重建出不同的历史库。
    报告身份、复核前序和决定内机构分别去重，任一约束失败由迁移事务回滚。
    """
    op.execute("CREATE TABLE institution (id text PRIMARY KEY, name text UNIQUE NOT NULL)")
    op.execute("""INSERT INTO institution VALUES ('huijin_inv','中央汇金投资有限责任公司'),
                ('huijin_am','中央汇金资产管理有限责任公司')""")
    # 同公告异文必须并存以供核查。只有日期的公告保留空时刻，不捏造午夜。
    op.execute("""CREATE TABLE disclosure_report (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        code text NOT NULL REFERENCES instrument, kind text NOT NULL CHECK(kind IN ('annual','interim')),
        period_start date NOT NULL, period_end date NOT NULL, announced date NOT NULL,
        published timestamptz, acquired timestamptz NOT NULL,
        platform text NOT NULL, notice text NOT NULL, title text NOT NULL, batch text NOT NULL,
        directory text NOT NULL, url text NOT NULL, source text NOT NULL, mirror_check text,
        digest text NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'), pages integer NOT NULL CHECK(pages>0),
        corrects bigint REFERENCES disclosure_report, correction_reason text,
        CHECK(period_start <= period_end AND period_end <= announced),
        CHECK(published IS NULL OR (published AT TIME ZONE 'Asia/Shanghai')::date=announced),
        CHECK(source='official' OR (source='mirror' AND nullif(trim(mirror_check),'') IS NOT NULL)),
        CHECK((corrects IS NULL) = (correction_reason IS NULL)),
        UNIQUE(code,kind,period_start,period_end,platform,notice,digest))""")
    # 前序只能指向本报告。NULLS NOT DISTINCT 阻止两个并发的首次签认。
    op.execute("""CREATE TABLE disclosure_review (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        report_id bigint NOT NULL REFERENCES disclosure_report, previous bigint,
        reviewer text NOT NULL CHECK(trim(reviewer)<>''), reason text NOT NULL CHECK(trim(reason)<>''),
        reviewed_at timestamptz NOT NULL DEFAULT now(), digest text NOT NULL,
        action text NOT NULL CHECK(action IN ('approve','return','revoke','exclude')),
        UNIQUE(report_id,digest), UNIQUE(report_id,id),
        UNIQUE NULLS NOT DISTINCT(report_id,previous),
        FOREIGN KEY(report_id,previous) REFERENCES disclosure_review(report_id,id))""")
    # 明列零份与未披露分开存放，禁止在未披露行残留名次、数量或比例。
    op.execute("""CREATE TABLE institutional_holding (
        review_id bigint NOT NULL REFERENCES disclosure_review, institution text NOT NULL REFERENCES institution,
        state text NOT NULL CHECK(state IN ('listed','absent','no_table')),
        section text NOT NULL, first_page integer NOT NULL, last_page integer NOT NULL,
        name text, rank integer CHECK(rank BETWEEN 1 AND 10), quantity text, unit text,
        shares numeric, percent numeric CHECK(percent BETWEEN 0 AND 100), basis text, note text,
        PRIMARY KEY(review_id,institution), CHECK(first_page>0 AND last_page>=first_page),
        CHECK((state='listed' AND name IS NOT NULL AND quantity IS NOT NULL AND unit IS NOT NULL
               AND unit IN ('份','万份','亿份') AND shares IS NOT NULL AND shares>=0 AND shares<'Infinity'
               AND ((percent IS NULL AND note IS NOT NULL) OR (percent IS NOT NULL AND basis IS NOT NULL)))
            OR (state<>'listed' AND note IS NOT NULL AND name IS NULL AND rank IS NULL AND quantity IS NULL
               AND unit IS NULL AND shares IS NULL AND percent IS NULL AND basis IS NULL)))""")


def downgrade():
    """仅在已保全档案的副本逆序撤销四表，原件和 0003 的业务数据不动。"""
    for table in ("institutional_holding", "disclosure_review", "disclosure_report", "institution"):
        op.drop_table(table)
