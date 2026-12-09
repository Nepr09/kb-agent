"""chat clock_timestamp default

Revision ID: e8a4c1d9f2b7
Revises: c3f1a9d2b7e4
Create Date: 2026-12-03 08:42:00.000000

"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e8a4c1d9f2b7'
down_revision: str | None = 'c3f1a9d2b7e4'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # now() возвращает время начала транзакции, поэтому несколько сообщений
    # могли получать одинаковый created_at. clock_timestamp() меняется на каждом
    # вызове, что делает порядок истории устойчивым.
    op.alter_column(
        "chat_messages",
        "created_at",
        server_default=sa.text("clock_timestamp()"),
        existing_type=sa.DateTime(timezone=True),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "chat_messages",
        "created_at",
        server_default=sa.text("now()"),
        existing_type=sa.DateTime(timezone=True),
        existing_nullable=False,
    )
