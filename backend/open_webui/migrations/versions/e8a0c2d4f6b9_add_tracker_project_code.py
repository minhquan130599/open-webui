"""Add tracker_project: one code per channel, never the same for two (tracker.projects).

Every channel but direct messages gets one: the project code its managers had set (tracker_item "cfg:<channel>"), when no
channel before it has the same, else a random one ending in K9 that they can change.

Revision ID: e8a0c2d4f6b9
Revises: d7f9b1c3e5a8
"""

import json
import secrets
import time

import sqlalchemy as sa
from alembic import op

revision = 'e8a0c2d4f6b9'
down_revision = 'd7f9b1c3e5a8'
branch_labels = None
depends_on = None

LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def _key(code: str) -> str:
    return ''.join(code.split()).casefold()


def upgrade():
    project = op.create_table(
        'tracker_project',
        sa.Column('channel_id', sa.Text(), primary_key=True),
        sa.Column('ma', sa.Text(), nullable=False),
        sa.Column('ma_khoa', sa.Text(), nullable=False),
        sa.Column('tu_sinh', sa.Boolean(), nullable=False),
        sa.Column('updated_at', sa.BigInteger(), nullable=False),
        sa.UniqueConstraint('ma_khoa', name='uq_tracker_project_ma'),
    )
    db = op.get_bind()
    channels = db.execute(sa.text("SELECT id FROM channel WHERE type IS NULL OR type <> 'dm' ORDER BY created_at, id")).scalars().all()
    given = {}
    for item_id, data in db.execute(sa.text("SELECT id, data FROM tracker_item WHERE source_type = 'channel_config'")).all():
        data = json.loads(data) if isinstance(data, str) else data
        given[item_id] = ' '.join(str((data or {}).get('ma_du_an') or '').split())
    now, used, rows = time.time_ns(), set(), []
    for own in (True, False):  # the codes people gave first, so a random one never takes theirs
        for channel_id in channels:
            code = given.get(f'cfg:{channel_id}') or ''
            keep = bool(code) and _key(code) not in used
            if own != keep or any(r['channel_id'] == channel_id for r in rows):
                continue
            while not keep and (not code or _key(code) in used):
                code = ''.join(secrets.choice(LETTERS) for _ in range(5)) + '-K9'
            used.add(_key(code))
            rows.append({'channel_id': channel_id, 'ma': code, 'ma_khoa': _key(code), 'tu_sinh': not keep, 'updated_at': now})
    if rows:
        op.bulk_insert(project, rows)


def downgrade():
    op.drop_table('tracker_project')
