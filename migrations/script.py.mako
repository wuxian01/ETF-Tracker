"""${message}"""
from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade():
    """应用本次修订，将数据库从上一个版本升级到当前版本。"""
    ${upgrades if upgrades else "pass"}


def downgrade():
    """撤销本次修订，将数据库回退到上一个版本。"""
    ${downgrades if downgrades else "pass"}
