"""Kpler 到港表：某個卸貨地按日的到港量（已到和在途），每次下載存一份快照

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-14 18:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0031'
down_revision = '0030'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'kpler_arrival_snapshot',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('batch_id', sa.Integer(), nullable=False),
        sa.Column('zone', sa.String(length=64), nullable=False),
        sa.Column('split', sa.String(length=64), nullable=False),
        sa.Column('as_of', sa.Date(), nullable=False),
        sa.Column('downloaded', sa.String(length=16), nullable=False),
        sa.Column('first_date', sa.Date(), nullable=False),
        sa.Column('last_date', sa.Date(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['batch_id'], ['import_batch.id'],
                                name=op.f('fk_kpler_arrival_snapshot_batch_id_import_batch')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_kpler_arrival_snapshot')),
        sa.UniqueConstraint('batch_id', name=op.f('uq_kpler_arrival_snapshot_batch_id')),
    )
    with op.batch_alter_table('kpler_arrival_snapshot', schema=None) as batch_op:
        batch_op.create_index('ix_kpler_arrival_snapshot_zone_split', ['zone', 'split', 'as_of'], unique=False)
    op.create_table(
        'kpler_arrival',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('snapshot_id', sa.Integer(), nullable=False),
        sa.Column('arrival_date', sa.Date(), nullable=False),
        sa.Column('key', sa.String(length=128), nullable=False),
        sa.Column('kb', sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(['snapshot_id'], ['kpler_arrival_snapshot.id'],
                                name=op.f('fk_kpler_arrival_snapshot_id_kpler_arrival_snapshot')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_kpler_arrival')),
        sa.UniqueConstraint('snapshot_id', 'arrival_date', 'key', name=op.f('uq_kpler_arrival_snapshot_id')),
    )


def downgrade() -> None:
    op.drop_table('kpler_arrival')
    with op.batch_alter_table('kpler_arrival_snapshot', schema=None) as batch_op:
        batch_op.drop_index('ix_kpler_arrival_snapshot_zone_split')
    op.drop_table('kpler_arrival_snapshot')
