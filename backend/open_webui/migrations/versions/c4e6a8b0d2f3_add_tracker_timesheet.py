"""Add tracker_work_code (the fixed code of each piece of work) and tracker_timesheet (minutes people spent on it).

The progress of a channel is one JSON that a rebuild makes again from the messages, with new item ids and often new
names. The codes and the minutes live outside it, so a rebuild cannot lose them; a code is only pointed again at the
item that is the same work (tracker.codes).

Revision ID: c4e6a8b0d2f3
Revises: b3d5f7a9c1e2
"""

import sqlalchemy as sa
from alembic import op

revision = 'c4e6a8b0d2f3'
down_revision = 'b3d5f7a9c1e2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'tracker_work_code',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('channel_id', sa.Text(), nullable=False),
        sa.Column('ma', sa.Text(), nullable=False),
        sa.Column('ma_khoa', sa.Text(), nullable=False),
        sa.Column('goc', sa.Text(), nullable=False),
        sa.Column('so', sa.Integer(), nullable=True),
        sa.Column('item_id', sa.Text(), nullable=True),
        sa.Column('item_ref', sa.JSON(), nullable=True),
        sa.Column('ma_cu', sa.JSON(), nullable=True),
        sa.Column('vao', sa.Text(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
        sa.UniqueConstraint('channel_id', 'ma_khoa', name='uq_tracker_work_code_channel_ma'),
    )
    op.create_table(
        'tracker_timesheet',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('channel_id', sa.Text(), nullable=False),
        sa.Column('code_id', sa.Text(), nullable=False),
        sa.Column('user_id', sa.Text(), nullable=False),
        sa.Column('ngay', sa.Text(), nullable=False),
        sa.Column('phut', sa.Integer(), nullable=False),
        sa.Column('ghi_chu', sa.Text(), nullable=True),
        sa.Column('nguoi_nhap', sa.Text(), nullable=False),
        sa.Column('lich_su', sa.JSON(), nullable=True),
        sa.Column('deleted_at', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_tracker_timesheet_channel_day', 'tracker_timesheet', ['channel_id', 'ngay'])
    op.create_index('ix_tracker_timesheet_user_day', 'tracker_timesheet', ['user_id', 'ngay'])
    op.create_index('ix_tracker_timesheet_code', 'tracker_timesheet', ['code_id'])


def downgrade():
    op.drop_index('ix_tracker_timesheet_code', table_name='tracker_timesheet')
    op.drop_index('ix_tracker_timesheet_user_day', table_name='tracker_timesheet')
    op.drop_index('ix_tracker_timesheet_channel_day', table_name='tracker_timesheet')
    op.drop_table('tracker_timesheet')
    op.drop_table('tracker_work_code')
