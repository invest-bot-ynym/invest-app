"""AI の読みの列と、仮説・資料メモの表を足す。

Revision ID: p0006
Revises: p0005
Create Date: 2026-12-25 12:00:00.000000

作り直し③の A 部（`docs/plans/2026-12-25-ai-support-a.md` の Task 1）。③の全部の分の保存の形を作る。
- `analysis_prompts`・`analysis_answers`・`app_settings`: NULL 可の列を足す（DB の既定値は付けない）
- 表 `theses`・`filing_memos` を足す
合図と本文の結びは持たない（「その合図について聞いたか」は、本文の行の事実から決める。`src/storage/ask_scenes.py`）。
足すだけなので、前からある表は作り直さない。downgrade は、新しい形の本文と回答（`policy_version` がある本文）も消す。
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'p0006'
down_revision: Union[str, Sequence[str], None] = 'p0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW_COLUMNS: tuple[tuple[str, tuple[tuple[str, type[sa.types.TypeEngine]], ...]], ...] = (
    ('analysis_prompts', (
        ('policy_version', sa.Integer),
        ('points_version', sa.Integer),
        ('points_json', sa.Text),
        ('match_code', sa.String),
        ('position_no', sa.Integer),
        ('segment', sa.String),
        ('thesis_id', sa.Integer),
        ('basis_period_end', sa.Date),
        ('counter_symbol', sa.String),
    )),
    ('analysis_answers', (
        ('format_version', sa.Integer),
        ('gist', sa.Text),
        ('points_json', sa.Text),
        ('counter_view', sa.Text),
        ('unknowns', sa.Text),
        ('next_facts', sa.Text),
        ('check_json', sa.Text),
    )),
    ('app_settings', (
        ('thesis_signals_enabled', sa.Boolean),
    )),
)


def _instrument_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(['instrument_id'], ['personal.instruments.id'], name=f'fk_{table}_instruments_instrument_id', ondelete='CASCADE')


def _create_tables() -> None:
    op.create_table('theses',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('symbol', sa.String(), nullable=False),
    sa.Column('position_no', sa.Integer(), nullable=False),
    sa.Column('what_grows', sa.Text(), nullable=False),
    sa.Column('source', sa.String(), nullable=False),
    sa.Column('source_prompt_id', sa.Integer(), nullable=True),
    sa.Column('draft_json', sa.Text(), nullable=False),
    sa.Column('baseline_json', sa.Text(), nullable=False),
    sa.Column('basis_period_end', sa.Date(), nullable=False),
    sa.Column('baseline_as_of', sa.DateTime(), nullable=False),
    sa.Column('type_version', sa.Integer(), nullable=False),
    sa.Column('type_values_json', sa.Text(), nullable=False),
    sa.Column('adopted_at', sa.DateTime(), nullable=False),
    sa.Column('closed_at', sa.DateTime(), nullable=True),
    sa.Column('closed_reason', sa.String(), nullable=True),
    _instrument_fk('theses'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_theses')),
    sa.CheckConstraint("source IN ('claude', 'chatgpt', 'gemini')", name=op.f('ck_theses_source_is_known')),
    sa.CheckConstraint("position_no >= 0", name=op.f('ck_theses_position_no_is_not_negative')),
    sa.CheckConstraint("length(what_grows) BETWEEN 1 AND 600", name=op.f('ck_theses_what_grows_length')),
    sa.CheckConstraint("closed_reason IS NULL OR closed_reason IN ('replaced', 'sold', 'carried')", name=op.f('ck_theses_closed_reason_is_known')),
    sa.CheckConstraint("(closed_at IS NULL) = (closed_reason IS NULL)", name=op.f('ck_theses_closed_at_and_reason_together')),
    schema='personal'
    )
    op.create_index(op.f('ix_theses_instrument_id'), 'theses', ['instrument_id'], unique=False, schema='personal')
    # 今の仮説（閉じていない行）は、銘柄と保有の番号ごとに 1 行
    op.create_index('uq_theses_current', 'theses', ['instrument_id', 'position_no'], unique=True, schema='personal', sqlite_where=sa.text('closed_at IS NULL'))
    op.create_table('filing_memos',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('symbol', sa.String(), nullable=False),
    sa.Column('form', sa.String(), nullable=False),
    sa.Column('filed', sa.Date(), nullable=False),
    sa.Column('accn', sa.String(), nullable=True),
    sa.Column('question_key', sa.String(), nullable=False),
    sa.Column('memo_text', sa.Text(), nullable=False),
    sa.Column('place', sa.Text(), nullable=True),
    sa.Column('use_in_prompt', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    _instrument_fk('filing_memos'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_filing_memos')),
    sa.CheckConstraint("length(memo_text) BETWEEN 1 AND 1000", name=op.f('ck_filing_memos_memo_text_length')),
    schema='personal'
    )
    op.create_index(op.f('ix_filing_memos_instrument_id'), 'filing_memos', ['instrument_id'], unique=False, schema='personal')


def upgrade() -> None:
    """Upgrade schema."""
    for table, columns in _NEW_COLUMNS:
        for name, kind in columns:
            op.add_column(table, sa.Column(name, kind(), nullable=True), schema='personal')
    _create_tables()


def downgrade() -> None:
    """Downgrade schema（新しい形の本文と回答・仮説・資料メモ・仮説の合図の設定とその変更の記録は消える）。"""
    # 足した列を落とすと中身の無い行だけが残るので、行ごと消す。外部キーは効かないので回答から消す
    op.execute('DELETE FROM personal.analysis_answers WHERE prompt_id IN'
               ' (SELECT id FROM personal.analysis_prompts WHERE policy_version IS NOT NULL)')
    op.execute('DELETE FROM personal.analysis_prompts WHERE policy_version IS NOT NULL')
    # 前の版のアプリは知らない項目の変更の記録を読めず、ホームと設定が開かなくなる
    op.execute("DELETE FROM personal.rule_changes WHERE field = 'thesis_signals_enabled'")
    for table in ('filing_memos', 'theses'):
        op.drop_table(table, schema='personal')
    for table, columns in _NEW_COLUMNS:
        for name, _ in columns:
            op.drop_column(table, name, schema='personal')
