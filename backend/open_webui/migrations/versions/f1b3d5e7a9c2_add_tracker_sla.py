"""Add tracker_sla: the overdue emails each person got about a piece of work, and the SLA it missed (tracker.sla).

Revision ID: f1b3d5e7a9c2
Revises: e8a0c2d4f6b9
"""

import sqlalchemy as sa
from alembic import op

revision = 'f1b3d5e7a9c2'
down_revision = 'e8a0c2d4f6b9'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'tracker_sla',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('channel_id', sa.Text(), nullable=False),
        sa.Column('code_id', sa.Text(), nullable=False),
        sa.Column('user_id', sa.Text(), nullable=False),
        sa.Column('han', sa.Text(), nullable=False),
        sa.Column('han_cuoi', sa.Text(), nullable=False),
        sa.Column('ten', sa.Text(), nullable=False),
        sa.Column('email', sa.JSON(), nullable=True),
        sa.Column('loi', sa.JSON(), nullable=True),
        sa.Column('vi_pham_ngay', sa.Text(), nullable=True),
        sa.Column('mien_tru', sa.JSON(), nullable=True),
        sa.Column('lich_su', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
        sa.UniqueConstraint('code_id', 'user_id', 'han', name='uq_tracker_sla_code_user_han'),
    )
    op.create_index('ix_tracker_sla_day', 'tracker_sla', ['vi_pham_ngay'])
    op.create_index('ix_tracker_sla_channel', 'tracker_sla', ['channel_id'])


def downgrade():
    op.drop_index('ix_tracker_sla_channel', table_name='tracker_sla')
    op.drop_index('ix_tracker_sla_day', table_name='tracker_sla')
    op.drop_table('tracker_sla')
