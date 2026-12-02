"""去掉 series.published_with：鋼聯導出的空值是 =NA() 公式，按公式認就夠了，不需要靠另一條序列猜

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-02 14:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('series') as batch:
        batch.drop_column('published_with')


def downgrade() -> None:
    op.add_column('series', sa.Column('published_with', sa.String(length=64), nullable=True))
