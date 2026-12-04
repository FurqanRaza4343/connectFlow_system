"""Group campaigns: an option to post every run also as a WhatsApp Status

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-03 21:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0028'
down_revision = '0027'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('group_campaigns', sa.Column('also_status', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column('group_campaigns', 'also_status')
