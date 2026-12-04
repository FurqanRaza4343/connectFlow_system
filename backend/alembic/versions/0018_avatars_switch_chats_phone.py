"""Per-number switch for profile pictures (default OFF) and which phone the stored chats belong to

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-22 20:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0018'
down_revision = '0017'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('instances', sa.Column('show_avatars', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('instances', sa.Column('chats_phone', sa.String(32), nullable=False, server_default=''))


def downgrade() -> None:
    op.drop_column('instances', 'chats_phone')
    op.drop_column('instances', 'show_avatars')
