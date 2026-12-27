"""採点の 3 表を消す（作り直し② C 部 Task 7）。

総合点をやめたので、screening_runs・screening_scores・score_adoptions を消す。
downgrade は m0005 の形の空の表を作り直す（行は戻らない）。

Revision ID: m0006
Revises: m0005
Create Date: 2026-12-24 18:00:00

"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'm0006'
down_revision: Union[str, Sequence[str], None] = 'm0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.drop_table('screening_scores')
    op.drop_table('screening_runs')
    op.drop_table('score_adoptions')


def downgrade() -> None:
    """Downgrade schema."""
    op.create_table('score_adoptions',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('security_id', sa.Integer(), nullable=False),
    sa.Column('metric', sa.String(), nullable=False),
    sa.Column('tag', sa.String(), nullable=False),
    sa.Column('unit', sa.String(), nullable=False),
    sa.Column('accn', sa.String(), nullable=False),
    sa.Column('start', sa.Date(), nullable=True),
    sa.Column('end', sa.Date(), nullable=False),
    sa.Column('qtrs', sa.Integer(), nullable=True),
    sa.Column('acceptance', sa.DateTime(), nullable=False),
    sa.CheckConstraint('qtrs IS NULL OR qtrs BETWEEN 0 AND 4', name=op.f('ck_score_adoptions_qtrs_range')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_score_adoptions'))
    )
    with op.batch_alter_table('score_adoptions', schema=None) as batch_op:
        batch_op.create_index('ix_score_adoptions_run_id_security_id', ['run_id', 'security_id'], unique=False)

    op.create_table('screening_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('as_of', sa.DateTime(), nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('rule_version', sa.String(), nullable=False),
    sa.Column('started_at', sa.DateTime(), nullable=False),
    sa.Column('finished_at', sa.DateTime(), nullable=True),
    sa.Column('note', sa.String(), server_default='', nullable=False),
    sa.Column('price_run_id', sa.Integer(), nullable=True),
    sa.Column('price_as_of', sa.Date(), nullable=True),
    sa.CheckConstraint("status IN ('running', 'validated', 'published', 'failed')", name=op.f('ck_screening_runs_status_is_known')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_screening_runs'))
    )
    with op.batch_alter_table('screening_runs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_screening_runs_status'), ['status'], unique=False)
        batch_op.create_index('uq_screening_runs_published', ['status'], unique=True, sqlite_where=sa.text("status = 'published'"), postgresql_where=sa.text("status = 'published'"))

    op.create_table('screening_scores',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('security_id', sa.Integer(), nullable=False),
    sa.Column('cik', sa.Integer(), nullable=True),
    sa.Column('symbol', sa.String(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('score_kind', sa.String(), nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('final', sa.Integer(), nullable=True),
    sa.Column('base_exact', sa.String(), nullable=True),
    sa.Column('risk_total', sa.Integer(), server_default='0', nullable=False),
    sa.Column('growth_score', sa.Integer(), nullable=True),
    sa.Column('profitability_score', sa.Integer(), nullable=True),
    sa.Column('soundness_score', sa.Integer(), nullable=True),
    sa.Column('valuation_score', sa.Integer(), nullable=True),
    sa.Column('technical_score', sa.Integer(), nullable=True),
    sa.Column('insufficient_axes', sa.String(), server_default='', nullable=False),
    sa.Column('not_acquired_axes', sa.String(), server_default='', nullable=False),
    sa.Column('out_of_scope_axes', sa.String(), server_default='', nullable=False),
    sa.Column('computed_at', sa.DateTime(), nullable=False),
    sa.CheckConstraint("base_exact IS NULL OR base_exact LIKE '%/%'", name=op.f('ck_screening_scores_base_exact_format')),
    sa.CheckConstraint('final IS NULL OR (final >= 0 AND final <= 100)', name=op.f('ck_screening_scores_final_range')),
    sa.CheckConstraint('risk_total <= 0 AND risk_total >= -30', name=op.f('ck_screening_scores_risk_range')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_screening_scores')),
    sa.UniqueConstraint('run_id', 'security_id', 'score_kind', name='uq_screening_scores_identity')
    )
    with op.batch_alter_table('screening_scores', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_screening_scores_run_id'), ['run_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_screening_scores_security_id'), ['security_id'], unique=False)
