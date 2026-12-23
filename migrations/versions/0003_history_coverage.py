"""冻结历史批次的范围、资料版本、请求断点和报告输入。"""
from alembic import op

revision = "0003_history_coverage"
down_revision = "0002_quality"


def upgrade():
    """追加历史作业的独立表，原有 15 张业务表及历史金额均不需重写。

    plan 保存建单时的日历与区间资料，snapshot 在生成报告时冻结业务输入。
    同一请求键只有一个完成位置，断线重试沿用已分配的编号。
    """
    op.execute("""CREATE TABLE history_plan (
        id text PRIMARY KEY, definition jsonb NOT NULL, baseline jsonb NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now())""")
    op.execute("""CREATE TABLE history_request (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        plan text NOT NULL REFERENCES history_plan, task jsonb NOT NULL,
        state text NOT NULL DEFAULT 'pending', attempts integer NOT NULL DEFAULT 0,
        history jsonb NOT NULL DEFAULT '[]', evidence jsonb, task_key text NOT NULL, UNIQUE(plan,task_key))""")
    op.execute("""CREATE TABLE history_snapshot (
        digest text PRIMARY KEY, plan text NOT NULL REFERENCES history_plan,
        payload jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""")


def downgrade():
    """在已保全批次证据的环境逆序撤销三张表，保留 v2 数据和历史账目。"""
    for table in ("history_snapshot", "history_request", "history_plan"):
        op.drop_table(table)
