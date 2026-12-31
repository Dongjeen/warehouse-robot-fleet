"""security: users, refresh sessions, seen WMS nonces, hash-chained append-only audit log,
per-robot demo passwords

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-31 17:20:00
"""
import hashlib
import json
from datetime import timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0004'
down_revision: Union[str, None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

GENESIS = "0" * 64


def _row_hash(prev, actor, action, target, detail, created_at):  # same as app/audit.py (kept here on purpose:
    ts = created_at.astimezone(timezone.utc).isoformat(timespec="microseconds")  # migrations must not change
    body = {"actor": actor, "action": action, "target": target, "detail": detail, "created_at": ts}  # with the app)
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()
    return hashlib.sha256(prev.encode() + raw).hexdigest()


def upgrade() -> None:
    op.add_column('robots', sa.Column('mqtt_password_is_demo', sa.Boolean(), server_default='false', nullable=False))

    op.create_table('users',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('username', sa.String(length=32), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=False),
    sa.Column('disabled', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('last_login_at', sa.DateTime(timezone=True), nullable=True),
    sa.CheckConstraint("role IN ('viewer', 'operator', 'admin')", name='users_role_check'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('username')
    )
    op.create_table('refresh_sessions',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('family', sa.String(length=32), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('revoked_reason', sa.String(length=32), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash')
    )
    op.create_index('ix_refresh_sessions_family', 'refresh_sessions', ['family'])
    op.create_index('ix_refresh_sessions_user_id', 'refresh_sessions', ['user_id'])
    op.create_table('seen_nonces',
    sa.Column('key_id', sa.String(length=32), nullable=False),
    sa.Column('nonce', sa.String(length=64), nullable=False),
    sa.Column('seen_at', sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('key_id', 'nonce')
    )
    op.create_index('ix_seen_nonces_seen_at', 'seen_nonces', ['seen_at'])

    # audit log: chain the rows written before this migration, then make the table append-only
    op.add_column('audit_log', sa.Column('prev_hash', sa.String(length=64), server_default='', nullable=False))
    op.add_column('audit_log', sa.Column('row_hash', sa.String(length=64), server_default='', nullable=False))
    conn = op.get_bind()
    prev = GENESIS
    rows = conn.execute(sa.text("SELECT id, actor, action, target, detail, created_at FROM audit_log ORDER BY id")).all()
    for r in rows:
        detail = r.detail if isinstance(r.detail, dict) else json.loads(r.detail or "{}")
        h = _row_hash(prev, r.actor, r.action, r.target, detail, r.created_at)
        conn.execute(sa.text("UPDATE audit_log SET prev_hash = :p, row_hash = :h WHERE id = :id"),
                     {"p": prev, "h": h, "id": r.id})
        prev = h
    op.execute("""
        CREATE FUNCTION audit_log_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_log is append-only (% refused)', TG_OP;
        END $$;
    """)
    op.execute("""
        CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION audit_log_append_only();
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log")
    op.execute("DROP FUNCTION IF EXISTS audit_log_append_only()")
    op.drop_column('audit_log', 'row_hash')
    op.drop_column('audit_log', 'prev_hash')
    op.drop_index('ix_seen_nonces_seen_at', table_name='seen_nonces')
    op.drop_table('seen_nonces')
    op.drop_index('ix_refresh_sessions_user_id', table_name='refresh_sessions')
    op.drop_index('ix_refresh_sessions_family', table_name='refresh_sessions')
    op.drop_table('refresh_sessions')
    op.drop_table('users')
    op.drop_column('robots', 'mqtt_password_is_demo')
