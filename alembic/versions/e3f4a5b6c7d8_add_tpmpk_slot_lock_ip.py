"""add tpmpk_slot_lock.locked_by_ip (limit of held slots per IP)

Адрес, с которого удерживается слот. Нужен, чтобы один посетитель
не мог анонимно занять все свободные слоты записи на ТПМПК.

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
Create Date: 2026-12-10
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e3f4a5b6c7d8"
down_revision: Union[str, Sequence[str], None] = "d2e3f4a5b6c7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(table_name: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table_name)


def _column_exists(table_name: str, column_name: str) -> bool:
    return column_name in {
        column["name"]
        for column in sa.inspect(op.get_bind()).get_columns(table_name)
    }


def upgrade() -> None:
    if _table_exists("tpmpk_slot_lock") and not _column_exists("tpmpk_slot_lock", "locked_by_ip"):
        op.add_column("tpmpk_slot_lock", sa.Column("locked_by_ip", sa.String(length=45), nullable=True))
        op.create_index("tpmpk_slot_lock_ip_idx", "tpmpk_slot_lock", ["locked_by_ip"], unique=False)


def downgrade() -> None:
    if _table_exists("tpmpk_slot_lock") and _column_exists("tpmpk_slot_lock", "locked_by_ip"):
        op.drop_index("tpmpk_slot_lock_ip_idx", table_name="tpmpk_slot_lock")
        op.drop_column("tpmpk_slot_lock", "locked_by_ip")
