"""packaging lines (phase 8): lines, latest PLC state, production per minute, stops

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-01 12:00:00
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0006'
down_revision: Union[str, None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('lines',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('mqtt_password_hash', sa.String(length=255), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('line_state',
    sa.Column('line_id', sa.String(length=32), nullable=False),
    sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
    sa.Column('seq', sa.BigInteger(), nullable=False),
    sa.Column('boot_id', sa.String(length=32), nullable=False),
    sa.Column('state', sa.String(length=16), nullable=False),
    sa.Column('mode', sa.String(length=16), nullable=False),
    sa.Column('category', sa.String(length=16), nullable=False),
    sa.Column('reason_code', sa.Integer(), nullable=False),
    sa.Column('cur_speed_ppm', sa.Float(), nullable=False),
    sa.Column('rated_speed_ppm', sa.Float(), nullable=False),
    sa.Column('processed_count', sa.BigInteger(), nullable=False),
    sa.Column('defective_count', sa.BigInteger(), nullable=False),
    sa.Column('defect_counts', sa.JSON(), nullable=False),
    sa.Column('product', sa.String(length=40), nullable=False),
    sa.Column('work_order', sa.String(length=40), nullable=True),
    sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('online', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['line_id'], ['lines.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('line_id')
    )
    op.create_table('line_minutes',
    sa.Column('line_id', sa.String(length=32), nullable=False),
    sa.Column('minute', sa.DateTime(timezone=True), nullable=False),
    sa.Column('run_s', sa.Float(), server_default='0', nullable=False),
    sa.Column('ideal', sa.Float(), server_default='0', nullable=False),
    sa.Column('good', sa.Integer(), server_default='0', nullable=False),
    sa.Column('rejects', sa.Integer(), server_default='0', nullable=False),
    sa.Column('rej_seal', sa.Integer(), server_default='0', nullable=False),
    sa.Column('rej_print', sa.Integer(), server_default='0', nullable=False),
    sa.Column('rej_weight', sa.Integer(), server_default='0', nullable=False),
    sa.Column('rej_zipper', sa.Integer(), server_default='0', nullable=False),
    sa.ForeignKeyConstraint(['line_id'], ['lines.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('line_id', 'minute')
    )
    op.create_table('line_stops',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('line_id', sa.String(length=32), nullable=False),
    sa.Column('category', sa.String(length=16), nullable=False),
    sa.Column('reason_code', sa.Integer(), nullable=False),
    sa.Column('plc_reason_code', sa.Integer(), nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('ended_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('product', sa.String(length=40), nullable=True),
    sa.Column('classified_by', sa.String(length=64), nullable=True),
    sa.Column('classified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('note', sa.String(length=200), nullable=True),
    sa.CheckConstraint("category IN ('down', 'planned', 'no_data')", name='line_stops_category_check'),
    sa.CheckConstraint("ended_at IS NULL OR ended_at >= started_at", name='line_stops_order_check'),
    sa.ForeignKeyConstraint(['line_id'], ['lines.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_line_stops_line_start', 'line_stops', ['line_id', 'started_at'])
    # at most one open stop per line
    op.create_index('uq_line_stops_open', 'line_stops', ['line_id'], unique=True,
                    postgresql_where=sa.text('ended_at IS NULL'))


def downgrade() -> None:
    op.drop_index('uq_line_stops_open', table_name='line_stops', postgresql_where=sa.text('ended_at IS NULL'))
    op.drop_index('ix_line_stops_line_start', table_name='line_stops')
    op.drop_table('line_stops')
    op.drop_table('line_minutes')
    op.drop_table('line_state')
    op.drop_table('lines')
