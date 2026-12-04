"""Group campaigns: repeating posts to WhatsApp groups and chosen people (a schedule + rotating posts); a group send remembers which campaign made it

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-03 20:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0027'
down_revision = '0026'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'group_campaigns',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), nullable=False),
        sa.Column('instance_id', sa.String(36), sa.ForeignKey('instances.id', ondelete='CASCADE'), nullable=False),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('status', sa.String(10), nullable=False, server_default='active'),
        sa.Column('posts', sa.JSON(), nullable=False),
        sa.Column('targets', sa.JSON(), nullable=False),
        sa.Column('send_time', sa.String(5), nullable=False, server_default='10:00'),
        sa.Column('days', sa.JSON(), nullable=False),
        sa.Column('tz', sa.String(40), nullable=False, server_default='UTC'),
        sa.Column('start_date', sa.Date(), nullable=True),
        sa.Column('end_date', sa.Date(), nullable=True),
        sa.Column('repeat', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('gap_min', sa.Integer(), nullable=False, server_default='45'),
        sa.Column('gap_max', sa.Integer(), nullable=False, server_default='120'),
        sa.Column('next_index', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('runs', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('next_run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_note', sa.String(300), nullable=False, server_default=''),
        sa.Column('created_by', sa.String(36), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index('ix_group_campaigns_tenant_id', 'group_campaigns', ['tenant_id'])
    op.create_index('ix_group_campaigns_instance_id', 'group_campaigns', ['instance_id'])
    op.create_index('ix_group_campaigns_status', 'group_campaigns', ['status'])
    op.create_index('ix_group_campaigns_next_run_at', 'group_campaigns', ['next_run_at'])
    op.add_column('group_sends', sa.Column('campaign_id', sa.String(36), sa.ForeignKey('group_campaigns.id', ondelete='SET NULL'), nullable=True))
    op.add_column('group_sends', sa.Column('post_index', sa.Integer(), nullable=True))
    op.create_index('ix_group_sends_campaign_id', 'group_sends', ['campaign_id'])


def downgrade() -> None:
    op.drop_index('ix_group_sends_campaign_id', table_name='group_sends')
    op.drop_column('group_sends', 'post_index')
    op.drop_column('group_sends', 'campaign_id')
    op.drop_table('group_campaigns')
