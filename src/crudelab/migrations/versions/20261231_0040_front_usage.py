"""前台的取數記錄：每個帳號每天一行（front_usage）

倉庫主人要的：平台給同事用以後，不能讓人在前台把數據庫扒走。前台按帳號限速、限每天看多少個指標（access.py），
這張表記每個帳號每天發了多少請求、看了哪些指標的歷史、被拒絕幾次：後台看得到是誰在大量取數，
「每天的上限」重啟之後也接得上。只在開了登錄時才有記錄。

降級：表刪掉，記錄沒了；限制還在（只是重啟以後當天的計數從頭算）。

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-31 12:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0040'
down_revision = '0039'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'front_usage',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('actor', sa.String(length=64), nullable=False),
        sa.Column('requests', sa.Integer(), nullable=False),
        sa.Column('histories', sa.JSON(), nullable=False),
        sa.Column('limited', sa.Integer(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_front_usage')),
        sa.UniqueConstraint('day', 'actor', name=op.f('uq_front_usage_day')),
    )
    op.create_index(op.f('ix_front_usage_day'), 'front_usage', ['day'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_front_usage_day'), table_name='front_usage')
    op.drop_table('front_usage')
