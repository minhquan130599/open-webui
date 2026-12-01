"""Telegram: each user's own bot (no shared bot any more). The bot's chat log and message map now name the bot
too, since message ids are counted per bot.

The old log and map belonged to the shared bot, which no longer runs: they are dropped (they only served the
daily deletion and replies to its messages).

Revision ID: e5f7a9b1c3d4
Revises: d2e4f6a8b0c3
"""

import sqlalchemy as sa
from alembic import op

revision = 'e5f7a9b1c3d4'
down_revision = 'd2e4f6a8b0c3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'telegram_bot',
        sa.Column('user_id', sa.Text(), primary_key=True),
        sa.Column('bot_id', sa.Text(), nullable=False, unique=True),
        sa.Column('token_enc', sa.Text(), nullable=False),
        sa.Column('username', sa.Text(), nullable=True),
        sa.Column('name', sa.Text(), nullable=True),
        sa.Column('delete_after_hours', sa.Integer(), nullable=True),
        sa.Column('update_offset', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('started', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('status', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
    )
    op.drop_index('ix_telegram_chat_log_created', table_name='telegram_chat_log')
    op.drop_table('telegram_chat_log')
    op.create_table(
        'telegram_chat_log',
        sa.Column('bot_id', sa.Text(), primary_key=True),
        sa.Column('chat_id', sa.Text(), primary_key=True),
        sa.Column('tg_message_id', sa.BigInteger(), primary_key=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_telegram_chat_log_created', 'telegram_chat_log', ['created_at'])
    op.drop_index('ix_telegram_message_map_created', table_name='telegram_message_map')
    op.drop_table('telegram_message_map')
    op.create_table(
        'telegram_message_map',
        sa.Column('bot_id', sa.Text(), primary_key=True),
        sa.Column('chat_id', sa.Text(), primary_key=True),
        sa.Column('tg_message_id', sa.BigInteger(), primary_key=True),
        sa.Column('target', sa.Text(), nullable=False),
        sa.Column('target_id', sa.Text(), nullable=False),
        sa.Column('message_id', sa.Text(), nullable=False),
        sa.Column('thread_id', sa.Text(), nullable=True),
        sa.Column('question', sa.Text(), nullable=True),
        sa.Column('data', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_telegram_message_map_created', 'telegram_message_map', ['created_at'])
    op.create_index('ix_telegram_message_map_message', 'telegram_message_map', ['message_id'])


def downgrade():
    op.drop_index('ix_telegram_message_map_message', table_name='telegram_message_map')
    op.drop_index('ix_telegram_message_map_created', table_name='telegram_message_map')
    op.drop_table('telegram_message_map')
    op.create_table(
        'telegram_message_map',
        sa.Column('chat_id', sa.Text(), primary_key=True),
        sa.Column('tg_message_id', sa.BigInteger(), primary_key=True),
        sa.Column('target', sa.Text(), nullable=False),
        sa.Column('target_id', sa.Text(), nullable=False),
        sa.Column('message_id', sa.Text(), nullable=False),
        sa.Column('thread_id', sa.Text(), nullable=True),
        sa.Column('question', sa.Text(), nullable=True),
        sa.Column('data', sa.JSON(), nullable=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_telegram_message_map_created', 'telegram_message_map', ['created_at'])
    op.drop_index('ix_telegram_chat_log_created', table_name='telegram_chat_log')
    op.drop_table('telegram_chat_log')
    op.create_table(
        'telegram_chat_log',
        sa.Column('chat_id', sa.Text(), primary_key=True),
        sa.Column('tg_message_id', sa.BigInteger(), primary_key=True),
        sa.Column('created_at', sa.BigInteger(), nullable=False),
    )
    op.create_index('ix_telegram_chat_log_created', 'telegram_chat_log', ['created_at'])
    op.drop_table('telegram_bot')
