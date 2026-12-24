"""導入台賬：每次文件入庫、撤銷導入、清除數據源各記一行（import_ledger）

倉庫主人要的：每個導入過的文件都留一份可靠的記錄，數據庫壞了能馬上補回來。原文件一直都留着（data/raw），
缺的是「哪些文件入過庫、先後順序、當時用的選項」：恢復到昨晚的備份之後，今天導入、撤銷、清除過什麼，庫裡查不到了。
這張表記這些；同樣的內容另存文件在 data/ledger/（跟着備份走），crudelab replay 照文件重做（見 ledger.py）。
有這張表之前入庫的批次，啟動時按批次記錄補記（ledger.backfill），不在遷移裡做：補記要寫文件。

降級：表刪掉。data/ledger/ 裡的文件不動。升回來之後啟動時補記：同一次操作已經有文件的按那個文件的編號記
（ledger.backfill 先認文件），不會多出一份、也不會被當成沒做過的再做一遍。

Revision ID: 0039
Revises: 0038
Create Date: 2026-12-25 16:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0039'
down_revision = '0038'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'import_ledger',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('entry_id', sa.String(length=32), nullable=False),
        sa.Column('op', sa.String(length=8), nullable=False),
        sa.Column('at', sa.DateTime(), nullable=False),
        sa.Column('actor', sa.String(length=64), nullable=False),
        sa.Column('batch_id', sa.Integer(), nullable=True),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('filed', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint("op IN ('import', 'revert', 'purge')", name='ck_import_ledger_op'),
        sa.ForeignKeyConstraint(['batch_id'], ['import_batch.id'], name=op.f('fk_import_ledger_batch_id_import_batch')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_import_ledger')),
        sa.UniqueConstraint('entry_id', name=op.f('uq_import_ledger_entry_id')),
    )


def downgrade() -> None:
    op.drop_table('import_ledger')
