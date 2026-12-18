"""Add tracker_claim: which side writes the work of each channel message the AI assistant took, and its outcome.

A message the assistant answers is claimed by it when its reply starts; the outcome says whether the assistant saved
the work ('da_ghi'), is waiting for the sender ('cho_nguoi_dung', until expires_at), or wrote nothing and gave it back
to the tracker ('tra_lai'). The tracker reads every message without a live claim, so a message is written by one side
only and never left unread.

Revision ID: b3d5f7a9c1e2
Revises: a1c3e5f7b9d2
"""

import sqlalchemy as sa
from alembic import op

revision = 'b3d5f7a9c1e2'
down_revision = 'a1c3e5f7b9d2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'tracker_claim',
        sa.Column('message_id', sa.Text(), primary_key=True),
        sa.Column('channel_id', sa.Text(), nullable=False),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('reply_id', sa.Text(), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('expires_at', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_tracker_claim_channel', 'tracker_claim', ['channel_id', 'status'])
    op.create_index('ix_tracker_claim_reply', 'tracker_claim', ['reply_id'])


def downgrade():
    op.drop_index('ix_tracker_claim_reply', table_name='tracker_claim')
    op.drop_index('ix_tracker_claim_channel', table_name='tracker_claim')
    op.drop_table('tracker_claim')
