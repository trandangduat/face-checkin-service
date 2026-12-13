"""Add covering composite index for face profile candidate queries.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_face_profiles_model_dim_id",
        "face_profiles",
        ["model_name", "embedding_dim", "id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_face_profiles_model_dim_id", table_name="face_profiles")
