"""series.rescale：數據商寫錯單位的時段，導入時換算

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-01 10:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('series', sa.Column('rescale', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('series') as batch:
        batch.drop_column('rescale')
