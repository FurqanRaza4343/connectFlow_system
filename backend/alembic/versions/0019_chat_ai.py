"""AI auto-reply for the personal chats / groups of a number: per-number settings, per-chat pause, activity log

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-25 14:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0019'
down_revision = '0018'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('instances', sa.Column('ai_mode', sa.String(10), nullable=False, server_default='off'))
    op.add_column('instances', sa.Column('ai_groups_all', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('instances', sa.Column('ai_disclose', sa.Boolean(), nullable=False, server_default='true'))
    op.add_column('instances', sa.Column('ai_instructions', sa.Text(), nullable=False, server_default=''))
    op.add_column('instances', sa.Column('ai_since', sa.DateTime(timezone=True), nullable=True))
    op.add_column('wa_chats', sa.Column('ai_muted', sa.Boolean(), nullable=False, server_default='false'))
    op.create_table(
        'ai_chat_log',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('instance_id', sa.String(36), sa.ForeignKey('instances.id', ondelete='CASCADE'), nullable=False),
        sa.Column('chat_id', sa.String(80), nullable=False),
        sa.Column('chat_name', sa.String(200), nullable=False, server_default=''),
        sa.Column('kind', sa.String(12), nullable=False, server_default='individual'),
        sa.Column('incoming', sa.String(300), nullable=False, server_default=''),
        sa.Column('reply', sa.String(1200), nullable=False, server_default=''),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('reason', sa.String(200), nullable=False, server_default=''),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_ai_chat_log_tenant', 'ai_chat_log', ['tenant_id'])
    op.create_index('ix_ai_chat_log_inst_at', 'ai_chat_log', ['instance_id', 'created_at'])


def downgrade() -> None:
    op.drop_table('ai_chat_log')
    op.drop_column('wa_chats', 'ai_muted')
    for c in ('ai_since', 'ai_instructions', 'ai_disclose', 'ai_groups_all', 'ai_mode'):
        op.drop_column('instances', c)
