"""分析の材料の表（作り直し② A 部 Task 1）。表を 3 つ足す。

- analysis_facts: 分析の材料の事実（financial_facts と同じ列に filed・form を足したもの）
- sec_company_info: 会社ごとの SIC（業種コード）
- sec_analysis_state: 分析の材料を会社ごとに埋めた記録

Revision ID: m0003
Revises: m0002
Create Date: 2026-12-20 09:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'm0003'
down_revision: Union[str, Sequence[str], None] = 'm0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('analysis_facts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('cik', sa.Integer(), nullable=False),
    sa.Column('taxonomy', sa.String(), nullable=False),
    sa.Column('tag', sa.String(), nullable=False),
    sa.Column('unit', sa.String(), nullable=False),
    sa.Column('start', sa.Date(), nullable=True),
    sa.Column('end', sa.Date(), nullable=False),
    sa.Column('qtrs', sa.Integer(), nullable=False),
    sa.Column('val', sa.BigInteger(), nullable=False),
    sa.Column('scale', sa.Integer(), server_default='1', nullable=False),
    sa.Column('accn', sa.String(), nullable=False),
    sa.Column('fetched_at', sa.DateTime(), nullable=False),
    sa.Column('filed', sa.Date(), nullable=False),
    sa.Column('form', sa.String(), nullable=False),
    sa.CheckConstraint('qtrs BETWEEN 0 AND 4', name=op.f('ck_analysis_facts_qtrs_range')),
    sa.CheckConstraint('scale >= 1', name=op.f('ck_analysis_facts_scale_positive')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_analysis_facts')),
    sa.UniqueConstraint('cik', 'taxonomy', 'tag', 'unit', 'end', 'qtrs', 'accn', name='uq_analysis_facts_identity')
    )
    with op.batch_alter_table('analysis_facts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_analysis_facts_cik'), ['cik'], unique=False)

    op.create_table('sec_company_info',
    sa.Column('cik', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('sic', sa.Integer(), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint('sic IS NULL OR sic BETWEEN 100 AND 9999', name=op.f('ck_sec_company_info_sic_range')),
    sa.PrimaryKeyConstraint('cik', name=op.f('pk_sec_company_info'))
    )
    op.create_table('sec_analysis_state',
    sa.Column('cik', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('failures', sa.Integer(), server_default='0', nullable=False),
    sa.Column('tried_at', sa.DateTime(), nullable=False),
    sa.Column('rows', sa.Integer(), server_default='0', nullable=False),
    sa.CheckConstraint("status IN ('done', 'not_found', 'failed', 'gave_up')", name=op.f('ck_sec_analysis_state_status_is_known')),
    sa.CheckConstraint('failures >= 0', name=op.f('ck_sec_analysis_state_failures_non_negative')),
    sa.CheckConstraint('rows >= 0', name=op.f('ck_sec_analysis_state_rows_non_negative')),
    sa.PrimaryKeyConstraint('cik', name=op.f('pk_sec_analysis_state'))
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('sec_analysis_state')
    op.drop_table('sec_company_info')
    with op.batch_alter_table('analysis_facts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_analysis_facts_cik'))

    op.drop_table('analysis_facts')
