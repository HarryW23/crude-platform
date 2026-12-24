"""Kpler 逐筆清單：照真實導出的列重建 kpler_cargo，加 kpler_trade_list；到港快照可以由清單算出來

2026-12-24 拿真實的導出文件驗過：逐筆清單一格不差地重算出五種拆分的到港表（桶和噸）。所以以後只下逐筆清單
加一張按船貨狀態的日表，其餘四種拆分和全部千噸版由平台從清單算（cargo.rebuild）。

  - kpler_cargo 原來的列是照猜的表頭定的（China Trades 模板），和真實導出對不上，沒有人導入過真實數據。
    這裡整張表重建。萬一庫裡有按舊模板導入的批次：行刪掉，批次標成已撤銷（原文件還在 data/raw）。
  - kpler_trade_list：一份清單一行，記它和哪一份按船貨狀態的到港表對上了、核對過哪些日子。
  - kpler_arrival_snapshot：加 derived_from：空 = 從下載的到港表讀的，有值 = 由清單算出來的。
    「一次導入只能有一份快照」改成只管從文件讀的（一份清單要算出九份）；算出來的另有一條：
    一份表名下每種拆分、每種單位只能有一份。

降級：由清單算出來的快照、清單和它們的行都刪掉，對應的批次標成已撤銷（原文件還在，升回來之後重新導入就行）。

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-25 10:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0038'
down_revision = '0037'
branch_labels = None
depends_on = None


def _retire(marker: str, by: str) -> None:
    """把 mapping 裡記號是 marker 的已入庫批次標成已撤銷。mapping 是 JSON，兩種數據庫的寫法不一樣，逐行看。"""
    import json
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, mapping FROM import_batch WHERE status = 'committed' "
                                "AND source_code = 'kpler_xls'")).all()
    ids = []
    for batch_id, mapping in rows:
        if isinstance(mapping, str):
            try:
                mapping = json.loads(mapping)
            except ValueError:
                continue
        if isinstance(mapping, dict) and mapping.get("__arrivals__") == marker:
            ids.append(batch_id)
    for batch_id in ids:
        bind.execute(sa.text("UPDATE import_batch SET status = 'reverted', reverted_at = CURRENT_TIMESTAMP, "
                             "reverted_by = :by WHERE id = :id"), {"by": by, "id": batch_id})


def upgrade() -> None:
    _retire("china_trades", "upgrade-0038")
    op.drop_table('kpler_cargo')
    with op.batch_alter_table('kpler_arrival_snapshot', schema=None) as batch_op:
        batch_op.drop_constraint('uq_kpler_arrival_snapshot_batch_id', type_='unique')
        batch_op.add_column(sa.Column('derived_from', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(batch_op.f('fk_kpler_arrival_snapshot_derived_from_kpler_arrival_snapshot'),
                                    'kpler_arrival_snapshot', ['derived_from'], ['id'])
        batch_op.create_index(batch_op.f('ix_kpler_arrival_snapshot_batch_id'), ['batch_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_kpler_arrival_snapshot_derived_from'), ['derived_from'], unique=False)
        # 直接讀文件的快照，一次導入仍然只能有一份；由清單算出來的，一份表名下每種拆分、每種單位一份
        batch_op.create_index('uq_kpler_arrival_snapshot_file_batch', ['batch_id'], unique=True,
                              sqlite_where=sa.text('derived_from IS NULL'),
                              postgresql_where=sa.text('derived_from IS NULL'))
        batch_op.create_unique_constraint(batch_op.f('uq_kpler_arrival_snapshot_derived_from'),
                                          ['derived_from', 'split', 'unit'])
    op.create_table(
        'kpler_trade_list',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('batch_id', sa.Integer(), nullable=False),
        sa.Column('zone', sa.String(length=64), nullable=False),
        sa.Column('anchor_id', sa.Integer(), nullable=False),
        sa.Column('as_of', sa.Date(), nullable=False),
        sa.Column('downloaded', sa.String(length=16), nullable=False),
        sa.Column('first_date', sa.Date(), nullable=False),
        sa.Column('last_date', sa.Date(), nullable=False),
        sa.Column('cargoes', sa.Integer(), nullable=False),
        sa.Column('dropped', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(['anchor_id'], ['kpler_arrival_snapshot.id'],
                                name=op.f('fk_kpler_trade_list_anchor_id_kpler_arrival_snapshot')),
        sa.ForeignKeyConstraint(['batch_id'], ['import_batch.id'],
                                name=op.f('fk_kpler_trade_list_batch_id_import_batch')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_kpler_trade_list')),
        sa.UniqueConstraint('batch_id', name=op.f('uq_kpler_trade_list_batch_id')),
    )
    with op.batch_alter_table('kpler_trade_list', schema=None) as batch_op:
        batch_op.create_index('ix_kpler_trade_list_anchor', ['anchor_id'], unique=False)
    op.create_table(
        'kpler_cargo',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('batch_id', sa.Integer(), nullable=False),
        sa.Column('source_row', sa.Integer(), nullable=False),
        sa.Column('trade_id', sa.String(length=32), nullable=False),
        sa.Column('shipment_id', sa.String(length=32), nullable=False),
        sa.Column('vessel', sa.String(length=128), nullable=False),
        sa.Column('imo', sa.String(length=16), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('destination_date', sa.Date(), nullable=False),
        sa.Column('destination_at', sa.DateTime(), nullable=False),
        sa.Column('eta', sa.DateTime(), nullable=True),
        sa.Column('start', sa.DateTime(), nullable=True),
        sa.Column('m3', sa.Float(), nullable=False),
        sa.Column('tonnes', sa.Float(), nullable=False),
        sa.Column('product', sa.String(length=128), nullable=False),
        sa.Column('grade', sa.String(length=128), nullable=False),
        sa.Column('api', sa.Float(), nullable=True),
        sa.Column('sulfur', sa.Float(), nullable=True),
        sa.Column('origin', sa.String(length=128), nullable=False),
        sa.Column('origin_port', sa.String(length=128), nullable=False),
        sa.Column('origin_terminal', sa.String(length=128), nullable=False),
        sa.Column('port', sa.String(length=128), nullable=False),
        sa.Column('terminal', sa.String(length=128), nullable=False),
        sa.Column('sources', sa.String(length=128), nullable=False),
        sa.Column('buyer', sa.Text(), nullable=False),
        sa.Column('seller', sa.Text(), nullable=False),
        sa.Column('forecast_confidence', sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(['batch_id'], ['import_batch.id'], name=op.f('fk_kpler_cargo_batch_id_import_batch')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_kpler_cargo')),
        sa.UniqueConstraint('batch_id', 'trade_id', 'shipment_id', name=op.f('uq_kpler_cargo_batch_id')),
    )
    with op.batch_alter_table('kpler_cargo', schema=None) as batch_op:
        batch_op.create_index('ix_kpler_cargo_batch_day', ['batch_id', 'destination_date'], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    derived = "SELECT id FROM kpler_arrival_snapshot WHERE derived_from IS NOT NULL"
    bind.execute(sa.text(f"DELETE FROM kpler_arrival WHERE snapshot_id IN ({derived})"))
    bind.execute(sa.text("DELETE FROM kpler_arrival_snapshot WHERE derived_from IS NOT NULL"))
    bind.execute(sa.text("UPDATE import_batch SET status = 'reverted', reverted_at = CURRENT_TIMESTAMP, "
                         "reverted_by = 'downgrade-0038' WHERE status = 'committed' "
                         "AND id IN (SELECT batch_id FROM kpler_trade_list)"))
    op.drop_table('kpler_cargo')
    op.drop_table('kpler_trade_list')
    with op.batch_alter_table('kpler_arrival_snapshot', schema=None) as batch_op:
        batch_op.drop_constraint(batch_op.f('uq_kpler_arrival_snapshot_derived_from'), type_='unique')
        batch_op.drop_index('uq_kpler_arrival_snapshot_file_batch')
        batch_op.drop_index(batch_op.f('ix_kpler_arrival_snapshot_derived_from'))
        batch_op.drop_index(batch_op.f('ix_kpler_arrival_snapshot_batch_id'))
        batch_op.drop_constraint(batch_op.f('fk_kpler_arrival_snapshot_derived_from_kpler_arrival_snapshot'),
                                 type_='foreignkey')
        batch_op.drop_column('derived_from')
        batch_op.create_unique_constraint('uq_kpler_arrival_snapshot_batch_id', ['batch_id'])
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
