"""Status audience: optionally the connected number's own WhatsApp contacts

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-27 15:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0023'
down_revision = '0022'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('status_profiles', sa.Column('use_contacts', sa.Boolean(), nullable=False, server_default='false'))


def downgrade() -> None:
    op.drop_column('status_profiles', 'use_contacts')
