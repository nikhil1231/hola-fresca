"""Markers for one-shot data copies."""
import sqlalchemy as sa
from alembic import op

revision = "0022_data_merges"
down_revision = "0021_ocado_reserved"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("data_merges"):
        op.create_table("data_merges",
            sa.Column("name", sa.String(64), primary_key=True),
            sa.Column("done_at", sa.DateTime(), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False))


def downgrade():
    op.drop_table("data_merges")
