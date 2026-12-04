"""Status campaigns with the owner's own pictures, workspace name instead of the ConnectFlow brand, owner's system instruction for the AI

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-25 23:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0021'
down_revision = '0020'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Status campaign: the owner's own pictures (storage keys + a short note each), whether to fill the other slots with free designed cards,
    # and whether the headline is drawn on the pictures
    op.add_column('status_campaigns', sa.Column('photos', sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")))
    op.add_column('status_campaigns', sa.Column('fill_cards', sa.Boolean(), nullable=False, server_default='true'))
    op.add_column('status_campaigns', sa.Column('photo_text', sa.Boolean(), nullable=False, server_default='false'))
    # Settings: show the workspace name in the sidebar instead of the ConnectFlow brand (on by default)
    op.add_column('tenants', sa.Column('brand_use_name', sa.Boolean(), nullable=False, server_default='true'))
    # Setup: the owner's own rules for the AI (added to the system prompt, below the built-in protections)
    op.add_column('outreach_profiles', sa.Column('system_instruction', sa.Text(), nullable=False, server_default=''))


def downgrade() -> None:
    op.drop_column('outreach_profiles', 'system_instruction')
    op.drop_column('tenants', 'brand_use_name')
    op.drop_column('status_campaigns', 'photo_text')
    op.drop_column('status_campaigns', 'fill_cards')
    op.drop_column('status_campaigns', 'photos')
