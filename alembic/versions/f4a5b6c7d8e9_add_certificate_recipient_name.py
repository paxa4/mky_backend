"""Store recipient names for the certificate issuance history.

Revision ID: f4a5b6c7d8e9
Revises: e3f4a5b6c7d8
"""

from alembic import op
import sqlalchemy as sa

revision = "f4a5b6c7d8e9"
down_revision = "e3f4a5b6c7d8"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("generated_certificates") and "recipient_name" not in {
        column["name"] for column in inspector.get_columns("generated_certificates")
    }:
        op.add_column("generated_certificates", sa.Column("recipient_name", sa.Text(), nullable=True))


def downgrade():
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("generated_certificates") and "recipient_name" in {
        column["name"] for column in inspector.get_columns("generated_certificates")
    }:
        op.drop_column("generated_certificates", "recipient_name")
