"""中國稅費裡 6 個參數標成已核對

2026-12-21 逐個對過官方文件（增值稅、汽柴油消費稅、城建及教育附加、原油和 PX 的進口關稅，出處見 config/parameters/china.yaml）。
配置裡的 verified 只在參數第一次建出來時用；已經有庫的要在這裡改一次。之後在後台改回「待核對」的不會再被覆蓋。
原油到廠雜費（CN_PORT_MISC）是估計值，公開資料對不了，不在裡面。

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-21 13:30:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0034'
down_revision = '0033'
branch_labels = None
depends_on = None

KEYS = ['CN_VAT_RATE', 'CN_CT_GASOLINE', 'CN_CT_DIESEL', 'CN_SURCHARGE_RATE', 'CN_CRUDE_TARIFF', 'CN_PX_TARIFF']
PARAMETER = sa.table('parameter', sa.column('key', sa.String), sa.column('verified', sa.Boolean))


def upgrade() -> None:
    op.execute(PARAMETER.update().where(PARAMETER.c.key.in_(KEYS)).values(verified=True))


def downgrade() -> None:
    # 改回待核對。升級前就在後台標過已核對的那幾個也會一起變回去（升級時沒有記下誰原來就是已核對），要再點一次
    op.execute(PARAMETER.update().where(PARAMETER.c.key.in_(KEYS)).values(verified=False))
