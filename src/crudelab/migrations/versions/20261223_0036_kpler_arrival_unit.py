"""到港表快照加單位：千桶（kb）之外可以另存千噸（kt）的一份

2026-12-23：拿同一份到港表的千桶版和千噸版相除，每個油種每一周的比值都一樣——Kpler 的重量是原始量，
桶數是按每個油種一個固定密度折出來的。要和海關、國內的萬噸口徑比，直接下載千噸版最準。
已有的快照都是千桶。

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-23 12:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0036'
down_revision = '0035'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('kpler_arrival_snapshot', sa.Column('unit', sa.String(length=8), nullable=False, server_default='kb'))


def downgrade() -> None:
    with op.batch_alter_table('kpler_arrival_snapshot') as batch:
        batch.drop_column('unit')
