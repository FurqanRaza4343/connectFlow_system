"""Agents: what an approval shows the person (details) and the jobs an agent asks for after an approval (AI pictures, story video)

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-05 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('agent_approvals', sa.Column('details', sa.JSON(), nullable=True))
    op.create_table(
        'agent_jobs',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('grant_id', sa.String(36), nullable=False, server_default=''),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('status', sa.String(10), nullable=False, server_default='queued'),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column('error', sa.String(500), nullable=False, server_default=''),
        sa.Column('attempts', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index('ix_agent_jobs_tenant_id', 'agent_jobs', ['tenant_id'])
    op.create_index('ix_agent_jobs_status_created', 'agent_jobs', ['status', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_agent_jobs_status_created', table_name='agent_jobs')
    op.drop_index('ix_agent_jobs_tenant_id', table_name='agent_jobs')
    op.drop_table('agent_jobs')
    op.drop_column('agent_approvals', 'details')
