"""到港表快照加單位：千桶（kb）之外可以另存千噸（kt）的一份

2026-12-23：拿同一份到港表的千桶版和千噸版相除，每個油種每一周的比值都一樣：兩者之間是每個油種一個固定密度。
（當時以為重量是原始量、桶數是折出來的，12-24 拿真實數據驗過是反的：Kpler 存的是整數立方米，噸數是乘它自己的
密度表得來的，見 docs/handoff.md。）要和海關、國內的萬噸口徑比，下載千噸版省得我們自己折。
已有的快照都是千桶。

降級會刪掉千噸版的快照（舊版程序會把它們當成千桶讀），見 downgrade。只回退程序、不降級數據庫的話，
要先在後台把千噸版的導入批次撤銷，否則舊版程序會把最新的千噸版當成千桶顯示。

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
    # 舊版程序只認千桶：千噸版的快照留着會被當成千桶讀（數小七倍），再升回來也會被一律標成 kb。
    # 所以降級時把千噸版的快照連同它們的格子刪掉，對應的導入批次標成已撤銷（原文件還在，升回來之後重新導入就行）。
    bind = op.get_bind()
    kt = "SELECT {} FROM kpler_arrival_snapshot WHERE unit = 'kt'"
    bind.execute(sa.text("UPDATE import_batch SET status = 'reverted', reverted_at = CURRENT_TIMESTAMP, "
                         f"reverted_by = 'downgrade-0036' WHERE status = 'committed' AND id IN ({kt.format('batch_id')})"))
    bind.execute(sa.text(f"DELETE FROM kpler_arrival WHERE snapshot_id IN ({kt.format('id')})"))
    bind.execute(sa.text("DELETE FROM kpler_arrival_snapshot WHERE unit = 'kt'"))
    with op.batch_alter_table('kpler_arrival_snapshot') as batch:
        batch.drop_column('unit')
