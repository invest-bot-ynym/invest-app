"""候補の一式の表と、決算日の推定の列（作り直し② C 部 Task 3）。表を 2 つ、列を 3 つ足す。

- candidate_sets・candidate_rows: 端末が候補の一式を当てる先（公開データでは空）
- company_materials.next_report_estimate・next_report_source・last_report_filed: 次の決算の発表日の推定

Revision ID: m0005
Revises: m0004
Create Date: 2026-12-24 09:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'm0005'
down_revision: Union[str, Sequence[str], None] = 'm0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('candidate_sets',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('trade_date', sa.Date(), nullable=False),
    sa.Column('fetched_at', sa.DateTime(), nullable=False),
    sa.Column('rules_version', sa.String(), nullable=False),
    sa.Column('materials_version', sa.String(), nullable=False),
    sa.Column('base_data_id', sa.String(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_candidate_sets'))
    )
    op.create_table('candidate_rows',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('set_id', sa.Integer(), nullable=False),
    sa.Column('symbol', sa.String(), nullable=False),
    sa.Column('cik', sa.Integer(), nullable=False),
    sa.Column('segment', sa.String(), nullable=False),
    sa.Column('state', sa.String(), nullable=False),
    sa.Column('rank_value', sa.Integer(), nullable=True),
    sa.Column('checks', sa.Text(), nullable=False),
    sa.CheckConstraint("segment IN ('rotation', 'multibagger')", name=op.f('ck_candidate_rows_segment_is_known')),
    sa.CheckConstraint("state IN ('qualified', 'overextended', 'unknown')", name=op.f('ck_candidate_rows_state_is_known')),
    sa.ForeignKeyConstraint(['set_id'], ['candidate_sets.id'], name=op.f('fk_candidate_rows_candidate_sets_set_id')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_candidate_rows')),
    sa.UniqueConstraint('set_id', 'segment', 'symbol', name='uq_candidate_rows_set_id_segment_symbol')
    )

    with op.batch_alter_table('company_materials', schema=None) as batch_op:
        batch_op.add_column(sa.Column('next_report_estimate', sa.Date(), nullable=True))
        batch_op.add_column(sa.Column('next_report_source', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('last_report_filed', sa.Date(), nullable=True))
        batch_op.create_check_constraint(
            op.f('ck_company_materials_next_report_source_is_known'),
            "next_report_source IS NULL OR next_report_source IN ('8-K', '10-Q')",
        )


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('company_materials', schema=None) as batch_op:
        batch_op.drop_constraint(op.f('ck_company_materials_next_report_source_is_known'), type_='check')
        batch_op.drop_column('last_report_filed')
        batch_op.drop_column('next_report_source')
        batch_op.drop_column('next_report_estimate')

    op.drop_table('candidate_rows')
    op.drop_table('candidate_sets')
