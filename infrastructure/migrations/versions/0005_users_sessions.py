"""Telegram accounts and expiring server sessions."""
from alembic import op

revision = "0005_users_sessions"
down_revision = "0004_artist_catalog"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE game.users (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            telegram_user_id bigint NOT NULL UNIQUE,
            first_name text NOT NULL,
            last_name text,
            username text,
            role text NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin')),
            created_at timestamptz NOT NULL DEFAULT now(),
            last_login_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE TABLE game.sessions (
            token_hash text PRIMARY KEY,
            user_id bigint NOT NULL REFERENCES game.users(id),
            expires_at timestamptz NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX ix_sessions_user ON game.sessions(user_id)")
    op.execute("CREATE INDEX ix_sessions_expiry ON game.sessions(expires_at)")
    op.execute("REVOKE INSERT, UPDATE ON game.users FROM crate_app")
    op.execute("""
        GRANT INSERT (telegram_user_id,first_name,last_name,username,last_login_at),
              UPDATE (first_name,last_name,username,last_login_at) ON game.users TO crate_app
    """)


def downgrade():
    op.drop_table("sessions", schema="game")
    op.drop_table("users", schema="game")
