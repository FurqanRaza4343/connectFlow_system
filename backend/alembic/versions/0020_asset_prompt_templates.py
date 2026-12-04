"""Media library: a 'when to send' prompt on every file, and ready-made reply templates (text + files)

Revision ID: 0020
Revises: 0019
Create Date: 2026-11-25 20:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0020'
down_revision = '0019'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('assets', sa.Column('prompt', sa.String(500), nullable=False, server_default=''))
    op.create_table(
        'reply_templates',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(80), nullable=False),
        sa.Column('prompt', sa.String(500), nullable=False, server_default=''),
        sa.Column('body', sa.Text(), nullable=False, server_default=''),
        sa.Column('asset_ids', sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_reply_templates_tenant', 'reply_templates', ['tenant_id'])


def downgrade() -> None:
    op.drop_table('reply_templates')
    op.drop_column('assets', 'prompt')
