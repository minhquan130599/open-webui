"""Channel join links and the requests to join made through them ("Chia sẻ kênh"): one 'link' row per channel (its
secret), one 'request' row per person who asked, decided by the channel's owner, a manager or an admin.

Revision ID: a1c3e5f7b9d2
Revises: f6a8b0c2d4e5
"""

import sqlalchemy as sa
from alembic import op

revision = 'a1c3e5f7b9d2'
down_revision = 'f6a8b0c2d4e5'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'channel_join',
        sa.Column('id', sa.Text(), primary_key=True),
        sa.Column('channel_id', sa.Text(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),  # 'link' | 'request'
        sa.Column('user_id', sa.Text(), nullable=True),  # link: who made it; request: who asks
        sa.Column('secret', sa.Text(), nullable=True),  # link only
        sa.Column('status', sa.Text(), nullable=False),  # link: active | off; request: pending | approved | rejected
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('decided_by', sa.Text(), nullable=True),
        sa.Column('decided_at', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_channel_join_channel', 'channel_join', ['channel_id', 'kind', 'status'])


def downgrade():
    op.drop_index('ix_channel_join_channel', table_name='channel_join')
    op.drop_table('channel_join')
