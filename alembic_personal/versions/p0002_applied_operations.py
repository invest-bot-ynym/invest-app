"""applied_operations（ブラウザで反映した書き込みの操作の番号）を足す。

Revision ID: p0002
Revises: p0001
Create Date: 2026-12-09 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'p0002'
down_revision: Union[str, Sequence[str], None] = 'p0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('applied_operations',
    sa.Column('op_id', sa.String(), nullable=False),
    sa.Column('applied_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('op_id', name=op.f('pk_applied_operations')),
    schema='personal'
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('applied_operations', schema='personal')
