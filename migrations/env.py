"""唯一的数据库结构升级入口。测试可以注入已隔离的连接。"""
from alembic import context
from app.store import get_engine


def migrate(conn):
    """使用传入连接在 Alembic 事务上下文中执行数据库迁移。"""
    context.configure(connection=conn)
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if connection is not None:
    migrate(connection)
else:
    with get_engine().connect() as conn:
        migrate(conn)
