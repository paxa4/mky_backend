"""add email_send_throttle (cooldown for emails, keyed by address)

Время последнего письма хранится по адресу email и назначению письма
(verify — подтверждение почты, reset — сброс пароля), а не в строке пользователя.
Так сервер может одинаково отвечать «повторно можно через N секунд»
и для зарегистрированных, и для незарегистрированных адресов.

Revision ID: c1d2e3f4a5b6
Revises: e7c4a2b9d1f0
Create Date: 2026-11-30
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c1d2e3f4a5b6"
down_revision: Union[str, Sequence[str], None] = "e7c4a2b9d1f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(table_name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table_name)


def upgrade() -> None:
    if not _table_exists("email_send_throttle"):
        op.create_table(
            "email_send_throttle",
            sa.Column("email", sa.String(320), primary_key=True),
            sa.Column("purpose", sa.String(32), primary_key=True),
            sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    if _table_exists("email_send_throttle"):
        op.drop_table("email_send_throttle")
