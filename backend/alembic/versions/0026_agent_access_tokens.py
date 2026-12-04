"""Agents (MCP): access tokens for agents that cannot do the browser sign-in (a grant that is a hashed token instead of an OAuth login)

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-03 18:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0026'
down_revision = '0025'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('oauth_grants', sa.Column('kind', sa.String(8), nullable=False, server_default='oauth'))
    op.add_column('oauth_grants', sa.Column('pat_hash', sa.String(64), nullable=True))
    op.create_index('ix_oauth_grants_pat_hash', 'oauth_grants', ['pat_hash'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_oauth_grants_pat_hash', table_name='oauth_grants')
    op.drop_column('oauth_grants', 'pat_hash')
    op.drop_column('oauth_grants', 'kind')
