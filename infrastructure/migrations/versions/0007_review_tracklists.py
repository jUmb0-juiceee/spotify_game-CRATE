"""Distinguish complete source tracklists and original selection candidates."""
from alembic import op

revision = "0007_review_tracklists"
down_revision = "0006_catalog_admin"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        ALTER TABLE review.editions ADD COLUMN complete boolean NOT NULL DEFAULT false;
        ALTER TABLE review.positions ADD COLUMN recording_mbid uuid;
        UPDATE review.positions SET recording_mbid=candidate_mbid;
        ALTER TABLE review.positions ALTER COLUMN candidate_mbid DROP NOT NULL;
        ALTER TABLE review.positions ADD CHECK (candidate_mbid IS NULL OR candidate_mbid=recording_mbid);
    """)


def downgrade():
    op.execute("""
        DELETE FROM review.positions WHERE candidate_mbid IS NULL;
        ALTER TABLE review.positions ALTER COLUMN candidate_mbid SET NOT NULL;
        ALTER TABLE review.positions DROP COLUMN recording_mbid;
        ALTER TABLE review.editions DROP COLUMN complete;
    """)
