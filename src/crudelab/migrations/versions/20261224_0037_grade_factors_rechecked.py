"""三個油種的桶/噸改數：卡塔爾海上、加里寧格勒、拉斯加里卜

2026-12-24 對着 Kpler 自己的桶噸比把差得多的二十來個油種重新查了一遍公開資料（見 docs/handoff.md），
只有這三個該改，理由寫在 config/parameters/crude_grades.yaml 各自的說明裡。
配置裡的初始值只在參數第一次建出來時寫進庫；已經有庫的要在這裡補一條。參數值只增不改：加一條同一個生效日的
更正（同一天有多條時以後加的為準）。只給還是配置初始值的參數加：在後台改過的不動。

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-24 12:00:00
"""
import sqlalchemy as sa
from alembic import op

revision = '0037'
down_revision = '0036'
branch_labels = None
depends_on = None

CHANGES = {'BBL_PER_T_QATAR_MARINE': (7.30, 7.23), 'BBL_PER_T_KALININGRAD': (7.25, 7.53),
           'BBL_PER_T_RAS_GHARIB': (6.93, 6.82)}
NOTE = '配置初始值更正（2026-12-24 複查）'


def upgrade() -> None:
    bind = op.get_bind()
    for key, (old, new) in CHANGES.items():
        rows = bind.execute(sa.text("SELECT valid_from, value, created_by FROM parameter_version WHERE key = :key"),
                            {"key": key}).all()
        if len(rows) == 1 and rows[0].created_by == 'config' and abs(rows[0].value - old) < 1e-9:
            bind.execute(sa.text("INSERT INTO parameter_version (key, valid_from, value, note, created_at, created_by) "
                                 "VALUES (:key, :valid_from, :value, :note, CURRENT_TIMESTAMP, 'config')"),
                         {"key": key, "valid_from": rows[0].valid_from, "value": new, "note": NOTE})


def downgrade() -> None:
    op.get_bind().execute(sa.text("DELETE FROM parameter_version WHERE note = :note AND created_by = 'config'"),
                          {"note": NOTE})
