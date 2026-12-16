"""赴華逐筆船貨清單：每導入一份存一批快照（kpler_cargo）。只加這一張表，不動已有的到港快照和序列數據

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-15 20:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0032'
down_revision = '0031'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kpler_cargo",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("import_batch.id"), nullable=False),
        sa.Column("captured", sa.DateTime(), nullable=False),
        sa.Column("cargo_id", sa.String(128), nullable=False),
        sa.Column("vessel", sa.String(128), nullable=False),
        sa.Column("imo", sa.String(7), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("barrels", sa.Float(), nullable=False),
        sa.Column("grade", sa.String(128), nullable=False),
        sa.Column("quality", sa.String(128), nullable=False),
        sa.Column("origin", sa.String(128), nullable=False),
        sa.Column("port", sa.String(128), nullable=False),
        sa.Column("terminal", sa.String(128), nullable=False),
        sa.Column("destination_date", sa.Date(), nullable=True),
        sa.Column("refinery", sa.String(128), nullable=False),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.UniqueConstraint("batch_id", "cargo_id"),
    )
    op.create_index("ix_kpler_cargo_captured", "kpler_cargo", ["captured", "batch_id"])


def downgrade() -> None:
    op.drop_table("kpler_cargo")
