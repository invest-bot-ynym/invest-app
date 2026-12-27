"""区分と戦略を枠（3 つの横並び）に替え、合図の表と合図の設定値を足す。

Revision ID: p0005
Revises: p0004
Create Date: 2026-12-24 12:00:00.000000

作り直し②の B 部（`docs/plans/2026-12-22-analysis-rebuild-b.md` の Task 6）。
- `instruments`: `classification`・`strategy` を `segment` に替える（core → core、satellite は戦略の名前）。
  `position_no`・`run_no`（保有は 1・候補は 0）と、`segment_entry_date`・`segment_entry_value_micros`（NULL）を足す。
- 表 `daily_evaluations`・`signal_events`・`closed_trades`・`segment_changes`・`candidate_passes` を足す。
- `app_settings`: `protection_*` の 3 列を消し、合図・候補・率の設定値の列を足す。
- `rotation_snapshots`・`rule_changes` は変えない。

`instruments` は p0004 と同じ型（新しい名前で作る → `INSERT … SELECT` → 古い表を消す → 名前を替える）。
downgrade は形だけ戻す（新しい表の行は消え、設定値は以前の既定値）。値の復元は控えから行う。
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'p0005'
down_revision: Union[str, Sequence[str], None] = 'p0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 足す設定値の列と、移行の時点の既定値（アプリのコードを import せず、ここに固定する）
_NEW_SETTINGS: tuple[tuple[str, int | bool], ...] = (
    ('rotation_stop_pct', 5),
    ('rotation_trail_pct', 10),
    ('rotation_timeout_days', 60),
    ('multibagger_drawdown_pct', 30),
    ('multibagger_share_increase_pct', 5),
    ('multibagger_vti_lag_years', 2),
    ('rotation_surge_pct', 30),
    ('multibagger_surge_pct', 100),
    ('switch_signal_enabled', False),
    ('switch_margin_pt', 20),
    ('candidate_count', 10),
    ('trade_cost_milli_pct', 220),
    ('gain_tax_milli_pct', 20315),
    ('dividend_tax_us_milli_pct', 10000),
    ('dividend_tax_jp_milli_pct', 20315),
)
# downgrade で戻す列と、p0004 の時点の既定値
_OLD_SETTINGS: tuple[tuple[str, int], ...] = (
    ('protection_ready_pct', 20),
    ('protection_active_pct', 30),
    ('protection_trailing_pct', 40),
)

_SEGMENTS = "('core', 'rotation', 'multibagger')"


def _instrument_columns(*middle: sa.Column) -> list[sa.Column]:
    """p0004 と p0005 で同じ列の間に、版ごとの列（`middle`）を挟む。"""
    return [
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('ticker', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        *middle,
        sa.Column('entry_date', sa.Date(), nullable=True),
        sa.Column('entry_price_micros', sa.Integer(), nullable=True),
        sa.Column('entry_price_source', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('thesis', sa.Text(), nullable=True),
        sa.Column('hold_conditions', sa.Text(), nullable=True),
        sa.Column('review_conditions', sa.Text(), nullable=True),
        sa.Column('exit_reasons', sa.Text(), nullable=True),
    ]


def _instrument_constraints() -> list[sa.schema.SchemaItem]:
    return [
        sa.PrimaryKeyConstraint('id', name=op.f('pk_instruments')),
        sa.UniqueConstraint('ticker', name=op.f('uq_instruments_ticker')),
        sa.CheckConstraint("(entry_price_micros IS NULL) = (entry_price_source IS NULL)", name=op.f('ck_instruments_entry_price_and_source_together')),
        sa.CheckConstraint("entry_price_micros IS NULL OR entry_price_micros > 0", name=op.f('ck_instruments_entry_price_is_positive')),
    ]


def _copy_instruments(values: dict[str, str]) -> None:
    """`instruments` の行を作り直した表へ写し、入れ替える。`values` は版で変わる列の SELECT の式。"""
    shared = (
        'id', 'ticker', 'name', 'kind', 'status', 'entry_date', 'entry_price_micros', 'entry_price_source',
        'created_at', 'updated_at', 'thesis', 'hold_conditions', 'review_conditions', 'exit_reasons',
    )
    columns = ', '.join((*shared, *values))
    selected = ', '.join((*shared, *values.values()))
    op.execute(f'INSERT INTO personal.instruments_rebuild ({columns}) SELECT {selected} FROM personal.instruments')
    op.drop_table('instruments', schema='personal')
    op.rename_table('instruments_rebuild', 'instruments', schema='personal')


def _rebuild_instruments_with_segment() -> None:
    op.create_table('instruments_rebuild',
    *_instrument_columns(
        sa.Column('segment', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('position_no', sa.Integer(), nullable=False),
        sa.Column('run_no', sa.Integer(), nullable=False),
        sa.Column('segment_entry_date', sa.Date(), nullable=True),
        sa.Column('segment_entry_value_micros', sa.Integer(), nullable=True),
    ),
    *_instrument_constraints(),
    sa.CheckConstraint(f"segment IN {_SEGMENTS}", name=op.f('ck_instruments_segment_is_known')),
    sa.CheckConstraint("status != 'candidate' OR (entry_date IS NULL AND entry_price_micros IS NULL AND entry_price_source IS NULL AND segment_entry_date IS NULL AND segment_entry_value_micros IS NULL)", name=op.f('ck_instruments_candidate_has_no_entry')),
    sa.CheckConstraint("(segment_entry_date IS NULL) = (segment_entry_value_micros IS NULL)", name=op.f('ck_instruments_segment_entry_together')),
    sa.CheckConstraint("position_no >= 0 AND run_no >= 0 AND (status != 'holding' OR (position_no >= 1 AND run_no >= 1))", name=op.f('ck_instruments_numbers_match_status')),
    schema='personal'
    )
    number = "CASE WHEN status = 'holding' THEN 1 ELSE 0 END"
    _copy_instruments({
        'segment': "CASE WHEN classification = 'core' THEN 'core' ELSE strategy END",
        'position_no': number,
        'run_no': number,
        'segment_entry_date': 'NULL',
        'segment_entry_value_micros': 'NULL',
    })


def _rebuild_instruments_with_classification() -> None:
    """downgrade 用。枠から区分と戦略を戻す。"""
    op.create_table('instruments_rebuild',
    *_instrument_columns(
        sa.Column('classification', sa.String(), nullable=False),
        sa.Column('strategy', sa.String(), nullable=True),
        sa.Column('status', sa.String(), nullable=False),
    ),
    *_instrument_constraints(),
    sa.CheckConstraint("(classification = 'core' AND strategy IS NULL) OR (classification = 'satellite' AND strategy IS NOT NULL)", name=op.f('ck_instruments_strategy_matches_classification')),
    sa.CheckConstraint("status != 'candidate' OR (entry_date IS NULL AND entry_price_micros IS NULL AND entry_price_source IS NULL)", name=op.f('ck_instruments_candidate_has_no_entry')),
    schema='personal'
    )
    _copy_instruments({
        'classification': "CASE WHEN segment = 'core' THEN 'core' ELSE 'satellite' END",
        'strategy': "CASE WHEN segment = 'core' THEN NULL ELSE segment END",
    })


def _instrument_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(['instrument_id'], ['personal.instruments.id'], name=f'fk_{table}_instruments_instrument_id', ondelete='CASCADE')


def _create_signal_tables() -> None:
    op.create_table('daily_evaluations',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('position_no', sa.Integer(), nullable=False),
    sa.Column('run_no', sa.Integer(), nullable=False),
    sa.Column('trade_date', sa.Date(), nullable=False),
    sa.Column('segment', sa.String(), nullable=False),
    sa.Column('close_micros', sa.Integer(), nullable=False),
    sa.Column('entry_value_micros', sa.Integer(), nullable=True),
    sa.Column('high_micros', sa.Integer(), nullable=True),
    sa.Column('high_date', sa.Date(), nullable=True),
    sa.Column('signals', sa.Text(), nullable=False),
    sa.Column('rules_version', sa.String(), nullable=False),
    sa.Column('settings_source', sa.String(), nullable=False),
    sa.Column('materials_accepted', sa.DateTime(), nullable=True),
    sa.Column('backfilled', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    _instrument_fk('daily_evaluations'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_daily_evaluations')),
    sa.UniqueConstraint('instrument_id', 'run_no', 'trade_date', name='uq_daily_evaluations_instrument_id_run_no_trade_date'),
    sa.CheckConstraint(f"segment IN {_SEGMENTS}", name=op.f('ck_daily_evaluations_segment_is_known')),
    sa.CheckConstraint("settings_source IN ('as_of', 'current')", name=op.f('ck_daily_evaluations_settings_source_is_known')),
    sa.CheckConstraint("(high_micros IS NULL) = (high_date IS NULL)", name=op.f('ck_daily_evaluations_high_and_date_together')),
    schema='personal'
    )
    op.create_table('signal_events',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('instrument_id', sa.Integer(), nullable=False),
    sa.Column('position_no', sa.Integer(), nullable=False),
    sa.Column('run_no', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('occurred_on', sa.Date(), nullable=False),
    sa.Column('found_on', sa.Date(), nullable=False),
    sa.Column('evaluated_on', sa.Date(), nullable=False),
    sa.Column('stage', sa.Integer(), nullable=False),
    sa.Column('rules_version', sa.String(), nullable=False),
    sa.Column('settings', sa.Text(), nullable=False),
    sa.Column('basis_key', sa.String(), nullable=False),
    sa.Column('basis_accepted', sa.DateTime(), nullable=True),
    sa.Column('dividend_change', sa.String(), nullable=True),
    sa.Column('evidence', sa.Text(), nullable=False),
    sa.Column('resolved_on', sa.Date(), nullable=True),
    sa.Column('decision', sa.String(), nullable=True),
    sa.Column('decided_at', sa.DateTime(), nullable=True),
    sa.Column('decision_level', sa.String(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    _instrument_fk('signal_events'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_signal_events')),
    sa.UniqueConstraint('instrument_id', 'run_no', 'kind', 'occurred_on', 'stage', name='uq_signal_events_instrument_id_run_no_kind_occurred_on_stage'),
    sa.CheckConstraint("stage >= 1", name=op.f('ck_signal_events_stage_is_positive')),
    sa.CheckConstraint("decision IS NULL OR decision IN ('keep', 'sell')", name=op.f('ck_signal_events_decision_is_known')),
    sa.CheckConstraint("(decision IS NULL) = (decided_at IS NULL)", name=op.f('ck_signal_events_decision_and_time_together')),
    schema='personal'
    )


def _create_record_tables() -> None:
    """instruments を参照しない記録の表（銘柄を消しても残す）。"""
    op.create_table('closed_trades',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('kind', sa.String(), nullable=False),
    sa.Column('segment', sa.String(), nullable=False),
    sa.Column('position_no', sa.Integer(), nullable=False),
    sa.Column('entry_date', sa.Date(), nullable=True),
    sa.Column('entry_price_micros', sa.Integer(), nullable=True),
    sa.Column('entry_price_source', sa.String(), nullable=True),
    sa.Column('entry_value_at_exit_micros', sa.Integer(), nullable=True),
    sa.Column('exit_date', sa.Date(), nullable=False),
    sa.Column('exit_price_micros', sa.Integer(), nullable=True),
    sa.Column('exit_price_source', sa.String(), nullable=True),
    sa.Column('exit_signal_kind', sa.String(), nullable=True),
    sa.Column('segment_entry_date', sa.Date(), nullable=True),
    sa.Column('segment_entry_value_micros', sa.Integer(), nullable=True),
    sa.Column('segment_entry_value_at_exit_micros', sa.Integer(), nullable=True),
    sa.Column('closed_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_closed_trades')),
    sa.UniqueConstraint('ticker', 'position_no', name='uq_closed_trades_ticker_position_no'),
    sa.CheckConstraint(f"segment IN {_SEGMENTS}", name=op.f('ck_closed_trades_segment_is_known')),
    sa.CheckConstraint("(exit_price_micros IS NULL) = (exit_price_source IS NULL)", name=op.f('ck_closed_trades_exit_price_and_source_together')),
    schema='personal'
    )
    op.create_table('segment_changes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(), nullable=False),
    sa.Column('position_no', sa.Integer(), nullable=False),
    sa.Column('changed_on', sa.Date(), nullable=False),
    sa.Column('from_segment', sa.String(), nullable=False),
    sa.Column('to_segment', sa.String(), nullable=False),
    sa.Column('reason', sa.Text(), nullable=False),
    sa.Column('close_micros', sa.Integer(), nullable=False),
    sa.Column('from_entry_date', sa.Date(), nullable=True),
    sa.Column('from_entry_value_micros', sa.Integer(), nullable=True),
    sa.Column('from_entry_value_at_change_micros', sa.Integer(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_segment_changes')),
    sa.CheckConstraint(f"from_segment IN {_SEGMENTS} AND to_segment IN {_SEGMENTS} AND from_segment != to_segment", name=op.f('ck_segment_changes_segments_are_known')),
    schema='personal'
    )
    op.create_index(op.f('ix_segment_changes_ticker'), 'segment_changes', ['ticker'], unique=False, schema='personal')
    op.create_table('candidate_passes',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('ticker', sa.String(), nullable=False),
    sa.Column('segment', sa.String(), nullable=False),
    sa.Column('passed_on', sa.Date(), nullable=False),
    sa.Column('conditions', sa.Text(), nullable=False),
    sa.Column('candidates_as_of', sa.Date(), nullable=False),
    sa.Column('rules_version', sa.String(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_candidate_passes')),
    sa.UniqueConstraint('ticker', 'segment', 'passed_on', name='uq_candidate_passes_ticker_segment_passed_on'),
    sa.CheckConstraint(f"segment IN {_SEGMENTS}", name=op.f('ck_candidate_passes_segment_is_known')),
    schema='personal'
    )


def _replace_settings_columns(drop: Sequence[str], add: Sequence[tuple[str, int | bool]]) -> None:
    """`app_settings` の列を入れ替える。足す列の既定値は、今ある行を埋めるためだけに使う。"""
    with op.batch_alter_table('app_settings', schema='personal') as batch_op:
        for name in drop:
            batch_op.drop_column(name)
        for name, default in add:
            kind = sa.Boolean() if isinstance(default, bool) else sa.Integer()
            server_default = (sa.true() if default else sa.false()) if isinstance(default, bool) else str(default)
            batch_op.add_column(sa.Column(name, kind, server_default=server_default, nullable=False))
    # ORM は DB の既定値を持たないので、行を埋めたあとで外す
    with op.batch_alter_table('app_settings', schema='personal') as batch_op:
        for name, default in add:
            kind = sa.Boolean() if isinstance(default, bool) else sa.Integer()
            batch_op.alter_column(name, existing_type=kind, existing_nullable=False, server_default=None)


def upgrade() -> None:
    """Upgrade schema."""
    _rebuild_instruments_with_segment()
    _create_signal_tables()
    _create_record_tables()
    _replace_settings_columns([name for name, _ in _OLD_SETTINGS], _NEW_SETTINGS)


def downgrade() -> None:
    """Downgrade schema（形だけ戻す。合図と売買の記録は消える）。"""
    _replace_settings_columns([name for name, _ in _NEW_SETTINGS], _OLD_SETTINGS)
    for table in ('candidate_passes', 'segment_changes', 'closed_trades', 'signal_events', 'daily_evaluations'):
        op.drop_table(table, schema='personal')
    _rebuild_instruments_with_classification()
