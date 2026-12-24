"""Add tracker_timesheet.nguon: the file a line was read from (tracker.timelog), with the line as the file gave it, so
the same file sent again, a newer version of it or a rebuild never records the line twice.

Revision ID: d7f9b1c3e5a8
Revises: c4e6a8b0d2f3
"""

import sqlalchemy as sa
from alembic import op

revision = 'd7f9b1c3e5a8'
down_revision = 'c4e6a8b0d2f3'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('tracker_timesheet', sa.Column('nguon', sa.JSON(), nullable=True))


def downgrade():
    op.drop_column('tracker_timesheet', 'nguon')
