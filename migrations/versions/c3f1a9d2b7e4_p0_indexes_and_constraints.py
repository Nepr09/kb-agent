"""p0 indexes and constraints

Revision ID: c3f1a9d2b7e4
Revises: b71b6940d1e7
Create Date: 2026-12-03 08:15:00.000000

"""
from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'c3f1a9d2b7e4'
down_revision: str | None = 'b71b6940d1e7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Перед добавлением уникальности удаляем дубли документов,
    # оставляя самую свежую версию для каждой пары (org_id, filename).
    # ON DELETE CASCADE убирает связанные chunks и employees.
    op.execute(
        """
        DELETE FROM documents
        WHERE id IN (
            SELECT id FROM (
                SELECT id,
                       row_number() OVER (
                           PARTITION BY org_id, filename
                           ORDER BY created_at DESC, id DESC
                       ) AS rn
                FROM documents
            ) AS ranked
            WHERE rn > 1
        )
        """
    )

    op.create_unique_constraint(
        "uq_documents_org_filename",
        "documents",
        ["org_id", "filename"],
    )

    op.create_index(
        "ix_chat_messages_lookup",
        "chat_messages",
        ["org_id", "user_id", "session_id", "created_at"],
        unique=False,
    )

    # HNSW-индекс для косинусного поиска по эмбеддингам.
    op.create_index(
        "ix_chunks_embedding_hnsw",
        "chunks",
        ["embedding"],
        unique=False,
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_chunks_embedding_hnsw", table_name="chunks")
    op.drop_index("ix_chat_messages_lookup", table_name="chat_messages")
    op.drop_constraint("uq_documents_org_filename", "documents", type_="unique")
