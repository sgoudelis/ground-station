"""Add links from users to external OpenID Connect identities.

Revision ID: f3c8a1d6b2e4
Revises: e5b9c3d7f1a2
"""

import sqlalchemy as sa

from alembic import op

revision = "f3c8a1d6b2e4"
down_revision = "e5b9c3d7f1a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Only adds a table: the users table is left exactly as it is.
    # Uuid, not UUID: on SQLite a native UUID column turns all-digit ids into floats.
    op.create_table(
        "user_identities",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("issuer", sa.String(), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("last_login_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("issuer", "subject", name="uq_user_identities_issuer_subject"),
        sa.UniqueConstraint("user_id", "issuer", name="uq_user_identities_user_issuer"),
    )


def downgrade() -> None:
    op.drop_table("user_identities")
