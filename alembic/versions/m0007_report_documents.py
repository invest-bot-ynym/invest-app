"""10-K・10-Q の本体の名前の表と、1 つ前の四半期の売上の伸びの列（作り直し③ B 部 Task 1）。

- sec_report_documents: 会社ごと・様式ごとに最新の 1 行（資料を読む画面の書類の URL を作る）
- company_materials.revenue_growth_prior: 仮説の合図（売上の伸びが続けてマイナス）の判定に使う

Revision ID: m0007
Revises: m0006
Create Date: 2026-12-25 09:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'm0007'
down_revision: Union[str, Sequence[str], None] = 'm0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('sec_report_documents',
    sa.Column('cik', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('form', sa.String(), nullable=False),
    sa.Column('accn', sa.String(), nullable=False),
    sa.Column('filed', sa.Date(), nullable=False),
    sa.Column('period_end', sa.Date(), nullable=True),
    sa.Column('document', sa.String(), nullable=False),
    sa.CheckConstraint("form IN ('10-K', '10-Q')", name=op.f('ck_sec_report_documents_form_is_report')),
    sa.PrimaryKeyConstraint('cik', 'form', name=op.f('pk_sec_report_documents'))
    )

    with op.batch_alter_table('company_materials', schema=None) as batch_op:
        batch_op.add_column(sa.Column('revenue_growth_prior', sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('company_materials', schema=None) as batch_op:
        batch_op.drop_column('revenue_growth_prior')

    op.drop_table('sec_report_documents')
