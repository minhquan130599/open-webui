"""Scheduled reminders ("Nhắc việc định kỳ") and the log of what each person received.

Revision ID: f6a8b0c2d4e5
Revises: e5f7a9b1c3d4
"""

import sqlalchemy as sa
from alembic import op

revision = 'f6a8b0c2d4e5'
down_revision = 'e5f7a9b1c3d4'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'remind_schedule',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('user_id', sa.Text(), nullable=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('config', sa.JSON(), nullable=False),
        sa.Column('next_run_at', sa.BigInteger(), nullable=True),
        sa.Column('last_run_at', sa.BigInteger(), nullable=True),
        sa.Column('last_result', sa.JSON(), nullable=True),
        sa.Column('sends', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_remind_schedule_user', 'remind_schedule', ['user_id'])
    op.create_index('ix_remind_schedule_next_run', 'remind_schedule', ['next_run_at'])
    op.create_table(
        'remind_log',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('schedule_id', sa.Text(), nullable=False),
        sa.Column('user_id', sa.Text(), nullable=False),
        sa.Column('title', sa.Text(), nullable=False),
        sa.Column('via', sa.JSON(), nullable=True),
        sa.Column('test', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('sent_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_remind_log_user', 'remind_log', ['user_id', 'sent_at'])
    op.create_index('ix_remind_log_schedule', 'remind_log', ['schedule_id', 'sent_at'])


def downgrade():
    op.drop_index('ix_remind_log_schedule', table_name='remind_log')
    op.drop_index('ix_remind_log_user', table_name='remind_log')
    op.drop_table('remind_log')
    op.drop_index('ix_remind_schedule_next_run', table_name='remind_schedule')
    op.drop_index('ix_remind_schedule_user', table_name='remind_schedule')
    op.drop_table('remind_schedule')
