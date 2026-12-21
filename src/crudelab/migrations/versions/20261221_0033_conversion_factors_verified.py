"""單位換算裡 18 個桶/噸係數標成已核對

2026-12-21 逐個對過出處（成品油對 ICE 合約規格，原油對各家化驗表的 API 度，見 config/parameters/conversion.yaml）。
配置裡的 verified 只在參數第一次建出來時用；已經有庫的要在這裡改一次。之後在後台改回「待核對」的不會再被覆蓋。
亞洲石腦油（BBL_PER_T_NAPHTHA，9.0）沒有通過核對，不在裡面。

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-21 12:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0033'
down_revision = '0032'
branch_labels = None
depends_on = None

KEYS = ['BBL_PER_T_GASOIL', 'BBL_PER_T_GASOLINE', 'BBL_PER_T_JET', 'BBL_PER_T_NAPHTHA_NWE', 'BBL_PER_T_FUELOIL',
        'BBL_PER_T_CRUDE', 'BBL_PER_T_ESPO', 'BBL_PER_T_ARAB_MEDIUM', 'BBL_PER_T_ARAB_LIGHT', 'BBL_PER_T_BONNY_LIGHT',
        'BBL_PER_T_WTI_MIDLAND', 'BBL_PER_T_IRAN_LIGHT', 'BBL_PER_T_IRAN_HEAVY', 'BBL_PER_T_OMAN', 'BBL_PER_T_TUPI',
        'BBL_PER_T_DJENO', 'BBL_PER_T_JOHAN_SVERDRUP', 'BBL_PER_T_MEREY']


PARAMETER = sa.table('parameter', sa.column('key', sa.String), sa.column('verified', sa.Boolean))


def upgrade() -> None:
    op.execute(PARAMETER.update().where(PARAMETER.c.key.in_(KEYS)).values(verified=True))


def downgrade() -> None:
    # 改回待核對。升級前就在後台標過已核對的那幾個也會一起變回去（升級時沒有記下誰原來就是已核對），要再點一次
    op.execute(PARAMETER.update().where(PARAMETER.c.key.in_(KEYS)).values(verified=False))
