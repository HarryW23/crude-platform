"""化工換算的 PTA 的 PX 單耗標成已核對

2026-12-21 核對：0.655 是國內算 PTA 加工費通用的係數（出處見 config/parameters/china.yaml）。
配置裡的 verified 只在參數第一次建出來時用；已經有庫的要在這裡改一次。之後在後台改回「待核對」的不會再被覆蓋。

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-21 14:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0035'
down_revision = '0034'
branch_labels = None
depends_on = None

KEYS = ['PTA_PX_RATIO']
PARAMETER = sa.table('parameter', sa.column('key', sa.String), sa.column('verified', sa.Boolean))


def upgrade() -> None:
    op.execute(PARAMETER.update().where(PARAMETER.c.key.in_(KEYS)).values(verified=True))


def downgrade() -> None:
    # 改回待核對。升級前就在後台標過已核對的那幾個也會一起變回去（升級時沒有記下誰原來就是已核對），要再點一次
    op.execute(PARAMETER.update().where(PARAMETER.c.key.in_(KEYS)).values(verified=False))
