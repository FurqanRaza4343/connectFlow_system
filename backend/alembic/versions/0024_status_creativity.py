"""Status "AI Creativity" (GlobalGPT pictures and videos): the workspace's switches and the credits used

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-30 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0024'
down_revision = '0023'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('status_profiles', sa.Column('creativity_video', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('status_profiles', sa.Column('creativity_credits', sa.Integer(), nullable=False, server_default='10000'))
    op.add_column('status_usage_daily', sa.Column('credits', sa.BigInteger(), nullable=False, server_default='0'))


def downgrade() -> None:
    op.drop_column('status_usage_daily', 'credits')
    op.drop_column('status_profiles', 'creativity_credits')
    op.drop_column('status_profiles', 'creativity_video')
