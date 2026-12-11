"""notification.event 允許 'news'：金十快訊提醒（例如 IEA 月報發佈）發出後要記一條通知

0021 建約束時只有 failure / reminder / recovery / test，後來加的快訊提醒寫 'news' 會被數據庫拒絕，
任務每次命中都失敗。允許的值寫死在這裡（遷移自包含）。

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-11 21:00:00
"""
from alembic import op

revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None

NAME = 'ck_notification_event'
OLD = "event IN ('failure', 'reminder', 'recovery', 'test')"
NEW = "event IN ('failure', 'reminder', 'recovery', 'test', 'news')"


def upgrade() -> None:
    with op.batch_alter_table('notification') as batch:
        batch.drop_constraint(NAME, type_='check')
        batch.create_check_constraint(NAME, NEW)


def downgrade() -> None:
    op.execute("DELETE FROM notification WHERE event = 'news'")
    with op.batch_alter_table('notification') as batch:
        batch.drop_constraint(NAME, type_='check')
        batch.create_check_constraint(NAME, OLD)
