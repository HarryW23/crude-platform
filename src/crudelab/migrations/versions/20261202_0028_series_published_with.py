"""series.published_with：和哪條序列一起發佈，用來分辨導出時補的 0

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-02 10:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('series', sa.Column('published_with', sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('series') as batch:
        batch.drop_column('published_with')
