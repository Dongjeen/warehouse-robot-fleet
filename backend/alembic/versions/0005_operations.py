"""operations: robot mode (active / maintenance) and pause, fleet pause, paused time of tasks, alerts

Revision ID: 0005
Revises: 0004
Create Date: 2027-01-01 10:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0005'
down_revision: Union[str, None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('robots', sa.Column('mode', sa.String(length=16), server_default='active', nullable=False))
    op.add_column('robots', sa.Column('mode_reason', sa.String(length=120), nullable=True))
    op.add_column('robots', sa.Column('mode_changed_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('robots', sa.Column('mode_changed_by', sa.String(length=64), nullable=True))
    op.add_column('robots', sa.Column('paused', sa.Boolean(), server_default='false', nullable=False))
    # set while the robot is held for any reason (its own pause, fleet pause, maintenance)
    op.add_column('robots', sa.Column('held_since', sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint('robots_mode_check', 'robots', "mode IN ('active', 'maintenance')")

    op.add_column('tasks', sa.Column('paused_s', sa.Float(), server_default='0', nullable=False))

    op.create_table('fleet_control',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('paused', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('paused_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('paused_by', sa.String(length=64), nullable=True),
    sa.Column('reason', sa.String(length=120), nullable=True),
    sa.CheckConstraint('id = 1', name='fleet_control_one_row'),
    sa.PrimaryKeyConstraint('id')
    )
    op.execute("INSERT INTO fleet_control (id, paused) VALUES (1, false)")

    op.create_table('alerts',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('key', sa.String(length=120), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('severity', sa.String(length=16), nullable=False),
    sa.Column('robot_id', sa.String(length=32), nullable=True),
    sa.Column('order_id', sa.Integer(), nullable=True),
    sa.Column('message', sa.String(length=200), nullable=False),
    sa.Column('detail', sa.JSON(), nullable=False),
    sa.Column('opened_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('acked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('acked_by', sa.String(length=64), nullable=True),
    sa.CheckConstraint("severity IN ('info', 'warning', 'error')", name='alerts_severity_check'),
    sa.PrimaryKeyConstraint('id')
    )
    # at most one open alert per problem (kind + robot + order)
    op.create_index('uq_alerts_open_key', 'alerts', ['key'], unique=True, postgresql_where=sa.text('resolved_at IS NULL'))
    op.create_index('ix_alerts_opened', 'alerts', ['opened_at'])
    op.create_index('ix_alerts_robot', 'alerts', ['robot_id'])


def downgrade() -> None:
    op.drop_index('ix_alerts_robot', table_name='alerts')
    op.drop_index('ix_alerts_opened', table_name='alerts')
    op.drop_index('uq_alerts_open_key', table_name='alerts', postgresql_where=sa.text('resolved_at IS NULL'))
    op.drop_table('alerts')
    op.drop_table('fleet_control')
    op.drop_column('tasks', 'paused_s')
    op.drop_constraint('robots_mode_check', 'robots', type_='check')
    for col in ('held_since', 'paused', 'mode_changed_by', 'mode_changed_at', 'mode_reason', 'mode'):
        op.drop_column('robots', col)
