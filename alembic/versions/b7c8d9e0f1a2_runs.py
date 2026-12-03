"""check runs + checks.run_id (история прогонов для Mini App и отчётов)

Revision ID: b7c8d9e0f1a2
Revises: a1b2c3d4e5f6
Create Date: 2026-12-03 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = 'b7c8d9e0f1a2'
down_revision: Union[str, Sequence[str], None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'runs',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('started_at', sa.DateTime(), server_default=sa.text('now()'), nullable=False),
        sa.Column('finished_at', sa.DateTime(), nullable=True),
        sa.Column('trigger', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=32), server_default=sa.text("'running'"), nullable=False),
        sa.Column('total', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('checked', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('attention', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('blacklisted', sa.Integer(), server_default=sa.text('0'), nullable=False),
        sa.Column('started_by', sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_runs_started_at', 'runs', ['started_at'])
    op.add_column('checks', sa.Column('run_id', sa.Integer(), nullable=True))
    op.create_index('ix_checks_run_id', 'checks', ['run_id'])
    op.create_index('ix_checks_checked_at', 'checks', ['checked_at'])


def downgrade() -> None:
    op.drop_index('ix_checks_checked_at', table_name='checks')
    op.drop_index('ix_checks_run_id', table_name='checks')
    op.drop_column('checks', 'run_id')
    op.drop_index('ix_runs_started_at', table_name='runs')
    op.drop_table('runs')
