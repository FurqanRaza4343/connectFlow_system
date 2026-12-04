"""Status posts: how the owner's picture sits in the 9:16 story (fit, zoom, move)

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-27 12:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0022'
down_revision = '0021'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('status_posts', sa.Column('fit', sa.String(8), nullable=False, server_default=''))       # '' = automatic (whole picture for "picture only", fill for text on a picture) | contain | cover
    op.add_column('status_posts', sa.Column('zoom', sa.Integer(), nullable=False, server_default='100'))   # percent, 30..400
    op.add_column('status_posts', sa.Column('px', sa.Integer(), nullable=False, server_default='0'))       # move left/right, -100..100 (% of the story width)
    op.add_column('status_posts', sa.Column('py', sa.Integer(), nullable=False, server_default='0'))       # move up/down, -100..100 (% of the story height)


def downgrade() -> None:
    op.drop_column('status_posts', 'py')
    op.drop_column('status_posts', 'px')
    op.drop_column('status_posts', 'zoom')
    op.drop_column('status_posts', 'fit')
