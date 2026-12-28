"""Add tracker_sla_send: SLA reports to email on the days somebody asked for (tracker.sla_send).

Revision ID: a2c4e6f8b0d3
Revises: f1b3d5e7a9c2
"""

import sqlalchemy as sa
from alembic import op

revision = 'a2c4e6f8b0d3'
down_revision = 'f1b3d5e7a9c2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'tracker_sla_send',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('user_id', sa.Text(), nullable=False),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('next_at', sa.BigInteger(), nullable=True),
        sa.Column('left', sa.JSON(), nullable=True),
        sa.Column('tries', sa.Integer(), nullable=False),
        sa.Column('last_at', sa.BigInteger(), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_tracker_sla_send_next', 'tracker_sla_send', ['enabled', 'next_at'])
    op.create_index('ix_tracker_sla_send_user', 'tracker_sla_send', ['user_id'])


def downgrade():
    op.drop_index('ix_tracker_sla_send_user', table_name='tracker_sla_send')
    op.drop_index('ix_tracker_sla_send_next', table_name='tracker_sla_send')
    op.drop_table('tracker_sla_send')
