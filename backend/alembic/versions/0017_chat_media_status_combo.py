"""Chats composer: media/quote/sender-phone columns on wa_messages, optional Status post on a group send

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-22 18:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0017'
down_revision = '0016'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('wa_messages', sa.Column('author_phone', sa.String(32), nullable=False, server_default=''))
    op.add_column('wa_messages', sa.Column('media_mime', sa.String(80), nullable=False, server_default=''))
    op.add_column('wa_messages', sa.Column('media_name', sa.String(200), nullable=False, server_default=''))
    op.add_column('wa_messages', sa.Column('media_size', sa.Integer(), nullable=True))
    op.add_column('wa_messages', sa.Column('quoted_id', sa.String(120), nullable=False, server_default=''))
    op.add_column('wa_messages', sa.Column('quoted_body', sa.String(300), nullable=False, server_default=''))
    op.add_column('group_sends', sa.Column('status_post_id', sa.String(36), nullable=True))
    op.add_column('group_sends', sa.Column('status_note', sa.String(300), nullable=False, server_default=''))


def downgrade() -> None:
    for c in ('status_note', 'status_post_id'):
        op.drop_column('group_sends', c)
    for c in ('quoted_body', 'quoted_id', 'media_size', 'media_name', 'media_mime', 'author_phone'):
        op.drop_column('wa_messages', c)
