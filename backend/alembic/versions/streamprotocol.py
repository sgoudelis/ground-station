"""Persist the SoapyRemote stream transport on each SDR definition.

Revision ID: e5b9c3d7f1a2
Revises: d4a8f2c6e0b1
"""

import sqlalchemy as sa

import alembic.op as op

revision = "e5b9c3d7f1a2"
down_revision = "d4a8f2c6e0b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # The server default also keeps restores of older SDR rows on UDP.
    op.add_column(
        "sdrs", sa.Column("stream_protocol", sa.String(3), nullable=False, server_default="udp")
    )


def downgrade() -> None:
    with op.batch_alter_table("sdrs") as batch_op:
        batch_op.drop_column("stream_protocol")
