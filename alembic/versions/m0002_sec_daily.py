"""毎日の決算の取り込みの記録（P3 Task 5）。表を 3 つ足す。

- sec_daily_state: どの日まで取り込んだか（1 行。行は種の道具が入れる）
- sec_daily_filings: 提出 1 件ごとの扱いの記録（accn が主キー。検疫もここ）
- sec_shares_state: 発行済株式数の取得の記録（会社ごと）

Revision ID: m0002
Revises: m0001
Create Date: 2026-12-12 09:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'm0002'
down_revision: Union[str, Sequence[str], None] = 'm0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table('sec_daily_state',
    sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('through', sa.Date(), nullable=False),
    sa.CheckConstraint('id = 1', name=op.f('ck_sec_daily_state_single_row')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_sec_daily_state'))
    )
    op.create_table('sec_daily_filings',
    sa.Column('accn', sa.String(), nullable=False),
    sa.Column('cik', sa.Integer(), nullable=False),
    sa.Column('form', sa.String(), nullable=False),
    sa.Column('filed', sa.Date(), nullable=False),
    sa.Column('accepted', sa.DateTime(), nullable=True),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('reason', sa.String(), server_default='', nullable=False),
    sa.Column('processed_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint("status IN ('ingested', 'present', 'no_facts', 'quarantined')", name=op.f('ck_sec_daily_filings_status_is_known')),
    sa.PrimaryKeyConstraint('accn', name=op.f('pk_sec_daily_filings'))
    )
    op.create_table('sec_shares_state',
    sa.Column('cik', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('failures', sa.Integer(), server_default='0', nullable=False),
    sa.Column('tried_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint("status IN ('ok', 'no_value', 'not_found', 'failed', 'gave_up')", name=op.f('ck_sec_shares_state_status_is_known')),
    sa.CheckConstraint('failures >= 0', name=op.f('ck_sec_shares_state_failures_non_negative')),
    sa.PrimaryKeyConstraint('cik', name=op.f('pk_sec_shares_state'))
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('sec_shares_state')
    op.drop_table('sec_daily_filings')
    op.drop_table('sec_daily_state')
