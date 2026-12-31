"""orders: orders, tasks, order events, webhook outbox

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-31 15:53:14.261613
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '0003'
down_revision: Union[str, None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('orders',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('wms_order_id', sa.String(length=64), nullable=False),
    sa.Column('request_hash', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=16), server_default='wms', nullable=False),
    sa.Column('location_code', sa.String(length=32), nullable=False),
    sa.Column('priority', sa.Integer(), server_default='5', nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('layout_version', sa.Integer(), nullable=False),
    sa.Column('rack_key', sa.String(length=32), nullable=False),
    sa.Column('bay', sa.Integer(), nullable=False),
    sa.Column('level', sa.Integer(), nullable=False),
    sa.Column('pickup_x', sa.Float(), nullable=False),
    sa.Column('pickup_y', sa.Float(), nullable=False),
    sa.Column('dropoff_key', sa.String(length=32), nullable=False),
    sa.Column('dropoff_x', sa.Float(), nullable=False),
    sa.Column('dropoff_y', sa.Float(), nullable=False),
    sa.Column('dropoff_requested', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('robot_id', sa.String(length=32), nullable=True),
    sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('fail_reason', sa.String(length=120), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('assigned_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('wms_order_id')
    )
    op.create_index('ix_orders_status_priority', 'orders', ['status', 'priority', 'created_at'], unique=False)
    op.create_table('order_events',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('from_status', sa.String(length=16), nullable=True),
    sa.Column('to_status', sa.String(length=16), nullable=False),
    sa.Column('robot_id', sa.String(length=32), nullable=True),
    sa.Column('detail', sa.JSON(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_order_events_order_id'), 'order_events', ['order_id'], unique=False)
    op.create_table('tasks',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('robot_id', sa.String(length=32), nullable=False),
    sa.Column('type', sa.String(length=16), server_default='pick', nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('cmd_id', sa.String(length=40), nullable=False),
    sa.Column('layout_version', sa.Integer(), nullable=False),
    sa.Column('cost_m', sa.Float(), nullable=False),
    sa.Column('route', sa.JSON(), nullable=False),
    sa.Column('sends', sa.Integer(), server_default='1', nullable=False),
    sa.Column('last_sent_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('assigned_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('acked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('fail_reason', sa.String(length=120), nullable=True),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['robot_id'], ['robots.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('cmd_id')
    )
    op.create_index(op.f('ix_tasks_order_id'), 'tasks', ['order_id'], unique=False)
    op.create_index('uq_tasks_active_order', 'tasks', ['order_id'], unique=True, postgresql_where=sa.text("status IN ('sent', 'accepted', 'picking', 'delivering')"))
    op.create_index('uq_tasks_active_robot', 'tasks', ['robot_id'], unique=True, postgresql_where=sa.text("status IN ('sent', 'accepted', 'picking', 'delivering')"))
    op.create_table('webhook_outbox',
    sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
    sa.Column('order_id', sa.Integer(), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('attempts', sa.Integer(), server_default='0', nullable=False),
    sa.Column('next_attempt_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('delivered_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_error', sa.String(length=200), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.ForeignKeyConstraint(['order_id'], ['orders.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_outbox_pending', 'webhook_outbox', ['next_attempt_at'], unique=False, postgresql_where=sa.text('delivered_at IS NULL'))


def downgrade() -> None:
    op.drop_index('ix_outbox_pending', table_name='webhook_outbox', postgresql_where=sa.text('delivered_at IS NULL'))
    op.drop_table('webhook_outbox')
    op.drop_index('uq_tasks_active_robot', table_name='tasks', postgresql_where=sa.text("status IN ('sent', 'accepted', 'picking', 'delivering')"))
    op.drop_index('uq_tasks_active_order', table_name='tasks', postgresql_where=sa.text("status IN ('sent', 'accepted', 'picking', 'delivering')"))
    op.drop_index(op.f('ix_tasks_order_id'), table_name='tasks')
    op.drop_table('tasks')
    op.drop_index(op.f('ix_order_events_order_id'), table_name='order_events')
    op.drop_table('order_events')
    op.drop_index('ix_orders_status_priority', table_name='orders')
    op.drop_table('orders')
