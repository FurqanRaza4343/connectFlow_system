"""Agents (MCP): the OAuth clients / grants / refresh tokens, agent approvals and invites, the call log, and who acted (human or agent) in the audit log

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-03 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('audit_log', sa.Column('actor', sa.String(8), nullable=False, server_default='human'))
    op.add_column('audit_log', sa.Column('client_id', sa.String(300), nullable=True))
    op.add_column('audit_log', sa.Column('ip', sa.String(45), nullable=True))
    op.add_column('tenants', sa.Column('agents_enabled', sa.Boolean(), nullable=False, server_default='false'))
    op.add_column('tenants', sa.Column('agents_paused', sa.Boolean(), nullable=False, server_default='false'))
    # the platform owner's own workspaces may use agents from day one
    op.execute("update tenants set agents_enabled = true where id in (select m.tenant_id from memberships m join users u on u.id = m.user_id where u.is_platform_admin)")
    op.create_table('oauth_clients',
                    sa.Column('id', sa.String(300), primary_key=True),
                    sa.Column('name', sa.String(200), nullable=False, server_default=''),
                    sa.Column('kind', sa.String(8), nullable=False, server_default='dcr'),
                    sa.Column('redirect_uris', sa.JSON(), nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('oauth_grants',
                    sa.Column('id', sa.String(36), primary_key=True),
                    sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
                    sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
                    sa.Column('client_id', sa.String(300), nullable=False),
                    sa.Column('client_name', sa.String(200), nullable=False, server_default=''),
                    sa.Column('scopes', sa.String(600), nullable=False, server_default=''),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
                    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_oauth_grants_user_id', 'oauth_grants', ['user_id'])
    op.create_index('ix_oauth_grants_tenant_id', 'oauth_grants', ['tenant_id'])
    op.create_table('oauth_refresh_tokens',
                    sa.Column('id', sa.String(36), primary_key=True),
                    sa.Column('grant_id', sa.String(36), sa.ForeignKey('oauth_grants.id', ondelete='CASCADE'), nullable=False),
                    sa.Column('token_hash', sa.String(64), nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('used_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_oauth_refresh_tokens_grant_id', 'oauth_refresh_tokens', ['grant_id'])
    op.create_index('ix_oauth_refresh_tokens_token_hash', 'oauth_refresh_tokens', ['token_hash'], unique=True)
    op.create_table('agent_approvals',
                    sa.Column('id', sa.String(36), primary_key=True),
                    sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
                    sa.Column('grant_id', sa.String(36), nullable=False),
                    sa.Column('token_hash', sa.String(64), nullable=False),
                    sa.Column('action', sa.String(32), nullable=False),
                    sa.Column('args_hash', sa.String(64), nullable=False),
                    sa.Column('summary', sa.String(500), nullable=False, server_default=''),
                    sa.Column('status', sa.String(10), nullable=False, server_default='pending'),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_agent_approvals_tenant_id', 'agent_approvals', ['tenant_id'])
    op.create_index('ix_agent_approvals_token_hash', 'agent_approvals', ['token_hash'], unique=True)
    op.create_table('agent_invites',
                    sa.Column('id', sa.String(36), primary_key=True),
                    sa.Column('code_hash', sa.String(64), nullable=False),
                    sa.Column('note', sa.String(120), nullable=False, server_default=''),
                    sa.Column('uses_left', sa.Integer(), nullable=False, server_default='1'),
                    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_agent_invites_code_hash', 'agent_invites', ['code_hash'], unique=True)
    op.create_table('mcp_calls',
                    sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
                    sa.Column('at', sa.DateTime(timezone=True), nullable=False),
                    sa.Column('tenant_id', sa.String(36), nullable=False),
                    sa.Column('grant_id', sa.String(36), nullable=False),
                    sa.Column('client_id', sa.String(300), nullable=False, server_default=''),
                    sa.Column('tool', sa.String(64), nullable=False),
                    sa.Column('status', sa.String(8), nullable=False, server_default='ok'),
                    sa.Column('ms', sa.Integer(), nullable=False, server_default='0'),
                    sa.Column('args_hash', sa.String(16), nullable=False, server_default=''))
    op.create_index('ix_mcp_calls_at', 'mcp_calls', ['at'])
    op.create_index('ix_mcp_calls_tenant_id', 'mcp_calls', ['tenant_id'])
    op.create_index('ix_mcp_calls_grant_id', 'mcp_calls', ['grant_id'])


def downgrade() -> None:
    for t in ('mcp_calls', 'agent_invites', 'agent_approvals', 'oauth_refresh_tokens', 'oauth_grants', 'oauth_clients'):
        op.drop_table(t)
    op.drop_column('tenants', 'agents_paused')
    op.drop_column('tenants', 'agents_enabled')
    op.drop_column('audit_log', 'ip')
    op.drop_column('audit_log', 'client_id')
    op.drop_column('audit_log', 'actor')
