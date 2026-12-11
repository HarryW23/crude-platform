"""通知記錄的 event 允許 news：金十快訊命中提醒規則（例如 IEA 月報發佈）時發的通知

0021 給 notification.event 加取值約束時只列了 failure / reminder / recovery / test，後來加的快訊提醒用的是 news，
記錄寫不進去，整個快訊任務跟著失敗。這裡把約束換成帶 news 的。

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-11 10:00:00
"""
from alembic import op

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None

NAME = 'ck_notification_event'
OLD = ['failure', 'reminder', 'recovery', 'test']
NEW = [*OLD, 'news']


def _in(values):
    return f"event IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    with op.batch_alter_table('notification') as batch:
        batch.drop_constraint(NAME, type_='check')
        batch.create_check_constraint(NAME, _in(NEW))


def downgrade() -> None:
    op.execute("DELETE FROM notification WHERE event = 'news'")
    with op.batch_alter_table('notification') as batch:
        batch.drop_constraint(NAME, type_='check')
        batch.create_check_constraint(NAME, _in(OLD))
