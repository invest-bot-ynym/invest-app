"""会社ごとの材料と 8-K の表（作り直し② B 部 Task 1）。表を 2 つ、列を 1 つ足す。

- company_materials: 1 社 1 行の財務と配当の材料（Actions が作って公開データに載せる）
- sec_8k_filings: 8-K の提出の一覧（入れるのは Task 2）
- sec_analysis_state.filings_8k_from: 8-K がそろっている最初の日（書くのは Task 2）

Revision ID: m0004
Revises: m0003
Create Date: 2026-12-22 09:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'm0004'
down_revision: Union[str, Sequence[str], None] = 'm0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('company_materials',
    sa.Column('cik', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('definition_version', sa.String(), nullable=False),
    sa.Column('basis_accn', sa.String(), nullable=True),
    sa.Column('basis_form', sa.String(), nullable=True),
    sa.Column('basis_period_end', sa.Date(), nullable=True),
    sa.Column('basis_accepted', sa.DateTime(), nullable=True),
    sa.Column('revenue_growth', sa.String(), nullable=True),
    sa.Column('gross_profit_growth', sa.String(), nullable=True),
    sa.Column('gross_profit_to_assets', sa.String(), nullable=True),
    sa.Column('gross_margin', sa.String(), nullable=True),
    sa.Column('share_change', sa.String(), nullable=True),
    sa.Column('asset_profit_gap', sa.String(), nullable=True),
    sa.Column('payout_ratio', sa.String(), nullable=True),
    sa.Column('fcf_coverage', sa.String(), nullable=True),
    sa.Column('dps_ttm', sa.String(), nullable=True),
    sa.Column('dps_latest', sa.String(), nullable=True),
    sa.Column('dividend_change', sa.String(), nullable=True),
    sa.Column('dividend_streak_years', sa.Integer(), nullable=True),
    sa.Column('is_loss', sa.Boolean(), nullable=True),
    sa.Column('operating_cf_falling', sa.Boolean(), nullable=True),
    sa.Column('debt_rising', sa.Boolean(), nullable=True),
    sa.Column('dividend_cut', sa.String(), nullable=False),
    sa.Column('dividend_cut_reason', sa.String(), nullable=True),
    sa.Column('filings_8k_from', sa.Date(), nullable=True),
    sa.Column('input_signature', sa.String(), nullable=False),
    sa.Column('computed_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint("dividend_cut IN ('met', 'unmet', 'unknown')", name=op.f('ck_company_materials_dividend_cut_is_known')),
    sa.PrimaryKeyConstraint('cik', name=op.f('pk_company_materials'))
    )
    op.create_table('sec_8k_filings',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('cik', sa.Integer(), nullable=False),
    sa.Column('accn', sa.String(), nullable=False),
    sa.Column('filed', sa.Date(), nullable=False),
    sa.Column('form', sa.String(), nullable=False),
    sa.Column('items', sa.String(), nullable=True),
    sa.CheckConstraint("form IN ('8-K', '8-K/A')", name=op.f('ck_sec_8k_filings_form_is_8k')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sec_8k_filings')),
    sa.UniqueConstraint('cik', 'accn', name='uq_sec_8k_filings_cik_accn')
    )
    with op.batch_alter_table('sec_8k_filings', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_sec_8k_filings_cik'), ['cik'], unique=False)

    op.add_column('sec_analysis_state', sa.Column('filings_8k_from', sa.Date(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('sec_analysis_state', schema=None) as batch_op:
        batch_op.drop_column('filings_8k_from')

    with op.batch_alter_table('sec_8k_filings', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_sec_8k_filings_cik'))

    op.drop_table('sec_8k_filings')
    op.drop_table('company_materials')
