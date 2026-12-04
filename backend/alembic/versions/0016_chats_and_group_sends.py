"""Chats & groups: wa_chats, wa_messages, group_sends, group_send_items, instances.sync_chats / sent_webhook / chats_synced_at

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-22 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0016'
down_revision = '0015'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('instances', sa.Column('sync_chats', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('instances', sa.Column('sent_webhook', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('instances', sa.Column('chats_synced_at', sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        'wa_chats',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('instance_id', sa.String(36), sa.ForeignKey('instances.id', ondelete='CASCADE'), nullable=False),
        sa.Column('chat_id', sa.String(80), nullable=False),
        sa.Column('kind', sa.String(12), nullable=False, server_default='individual'),
        sa.Column('name', sa.String(200), nullable=False, server_default=''),
        sa.Column('last_message_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_body', sa.String(300), nullable=False, server_default=''),
        sa.Column('last_direction', sa.String(3), nullable=False, server_default=''),
        sa.Column('unread', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('members', sa.Integer(), nullable=True),
        sa.Column('is_admin', sa.Boolean(), nullable=True),
        sa.Column('announce', sa.Boolean(), nullable=True),
        sa.Column('details_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('instance_id', 'chat_id'),
    )
    op.create_index('ix_wa_chats_tenant_id', 'wa_chats', ['tenant_id'])
    op.create_index('ix_wa_chats_instance_id', 'wa_chats', ['instance_id'])
    op.create_index('ix_wa_chats_tenant_last', 'wa_chats', ['tenant_id', 'last_message_at'])

    op.create_table(
        'wa_messages',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('instance_id', sa.String(36), sa.ForeignKey('instances.id', ondelete='CASCADE'), nullable=False),
        sa.Column('chat_id', sa.String(80), nullable=False),
        sa.Column('wa_id', sa.String(120), nullable=True),
        sa.Column('direction', sa.String(3), nullable=False),
        sa.Column('author', sa.String(80), nullable=False, server_default=''),
        sa.Column('author_name', sa.String(120), nullable=False, server_default=''),
        sa.Column('body', sa.Text(), nullable=False, server_default=''),
        sa.Column('media_kind', sa.String(12), nullable=True),
        sa.Column('source', sa.String(10), nullable=False, server_default='webhook'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('instance_id', 'wa_id'),
    )
    op.create_index('ix_wa_messages_tenant_id', 'wa_messages', ['tenant_id'])
    op.create_index('ix_wa_messages_created_at', 'wa_messages', ['created_at'])
    op.create_index('ix_wa_messages_chat', 'wa_messages', ['instance_id', 'chat_id', 'created_at'])

    op.create_table(
        'group_sends',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('instance_id', sa.String(36), sa.ForeignKey('instances.id', ondelete='CASCADE'), nullable=False),
        sa.Column('created_by', sa.String(36), nullable=True),
        sa.Column('text', sa.Text(), nullable=False, server_default=''),
        sa.Column('asset_id', sa.String(36), nullable=True),
        sa.Column('status', sa.String(12), nullable=False, server_default='running'),
        sa.Column('note', sa.String(300), nullable=False, server_default=''),
        sa.Column('gap_min', sa.Integer(), nullable=False, server_default='45'),
        sa.Column('gap_max', sa.Integer(), nullable=False, server_default='120'),
        sa.Column('next_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('resume_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('total', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('sent', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('failed', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('skipped', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_group_sends_tenant_id', 'group_sends', ['tenant_id'])
    op.create_index('ix_group_sends_instance_id', 'group_sends', ['instance_id'])
    op.create_index('ix_group_sends_status', 'group_sends', ['status'])

    op.create_table(
        'group_send_items',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('send_id', sa.String(36), sa.ForeignKey('group_sends.id', ondelete='CASCADE'), nullable=False),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('chat_id', sa.String(80), nullable=False),
        sa.Column('group_name', sa.String(200), nullable=False, server_default=''),
        sa.Column('position', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('status', sa.String(10), nullable=False, server_default='pending'),
        sa.Column('error', sa.String(300), nullable=False, server_default=''),
        sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint('send_id', 'chat_id'),
    )
    op.create_index('ix_group_send_items_send_id', 'group_send_items', ['send_id'])
    op.create_index('ix_group_send_items_tenant_id', 'group_send_items', ['tenant_id'])


def downgrade() -> None:
    op.drop_table('group_send_items')
    op.drop_table('group_sends')
    op.drop_table('wa_messages')
    op.drop_table('wa_chats')
    op.drop_column('instances', 'chats_synced_at')
    op.drop_column('instances', 'sent_webhook')
    op.drop_column('instances', 'sync_chats')
