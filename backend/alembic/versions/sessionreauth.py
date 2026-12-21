"""Record when a session came from a fresh confirmation at the sign-in provider.

Revision ID: a4d9b2e7c1f6
Revises: f3c8a1d6b2e4
"""

import sqlalchemy as sa

from alembic import op

revision = "a4d9b2e7c1f6"
down_revision = "f3c8a1d6b2e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing sessions stay empty, so none of them counts as a confirmation.
    op.add_column("auth_sessions", sa.Column("reauthenticated_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("auth_sessions", "reauthenticated_at")
