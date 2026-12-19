"""保有の数量・平均取得単価・上限の金額・配当の受け取りを外し、買った日と 1 株の買値を足す。

Revision ID: p0004
Revises: p0003
Create Date: 2026-12-19 12:00:00.000000

分析特化の作り直し（`docs/plans/2026-12-19-cut-amounts.md` の判断 1〜3）。
- `instruments`: `quantity`・`average_cost_cents` を消し、`entry_date`・`entry_price_micros`・`entry_price_source` を足す。
  旧の平均取得単価は `average_cost_cents * 10000`（セント → マイクロ）で `entry_price_micros` へ写し、
  出どころは `legacy_average`。買った日は NULL。
- `rotation_snapshots`: `average_cost_cents` を `entry_price_micros`（同じ換算）に替える。
- `app_settings`: `rotation_limit_cents`・`multibagger_limit_cents`・`max_holdings` を消す。
- 表 `dividends` を消す。

⚠ `instruments`・`rotation_snapshots` は p0003 と同じ型（新しい名前で作る → `INSERT … SELECT` → 古い表を消す →
名前を替える → 索引を作り直す）。`batch_alter_table` は制約の並びが実行のたびに変わりうるので使わない。
`app_settings` の列を消すところだけ batch を使う。
downgrade は形だけ戻す（数量・単価は NULL、上限は既定値、`dividends` は空）。値の復元は控えから行う。
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'p0004'
down_revision: Union[str, Sequence[str], None] = 'p0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# セント → マイクロ（1 セント = 0.01 通貨単位 = 10,000 マイクロ）
_CENTS_TO_MICROS = 10000
# downgrade で戻す上限の既定値（`src/domain/types.py` の Settings の既定。単位はセント）
_DEFAULT_ROTATION_LIMIT_CENTS = 3000000
_DEFAULT_MULTIBAGGER_LIMIT_CENTS = 5000000

# instruments の、買値まわり以外の列（p0003 と同じ並び）
_INSTRUMENT_HEAD_COLUMNS = ('id', 'ticker', 'name', 'kind', 'classification', 'strategy', 'status')
_INSTRUMENT_TAIL_COLUMNS = (
    'created_at', 'updated_at', 'thesis', 'hold_conditions', 'review_conditions', 'exit_reasons',
)

# rotation_snapshots の、費用の列以外（p0003 と同じ並び。費用の列は evaluation_date の次）
_ROTATION_BEFORE_COST = ('id', 'instrument_id', 'symbol', 'evaluation_date')
_ROTATION_AFTER_COST = (
    'close_micros', 'definition_version', 'protection_stage', 'protection_stage_max', 'trend_stage',
    'trend_health', 'stop_price_micros', 'stop_basis', 'event_risk', 'earnings_date', 'state', 'reasons',
    'unevaluated', 'evidence', 'created_at', 'backfilled',
)


def _instrument_head_columns() -> list[sa.Column]:
    return [
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('ticker', sa.String(), nullable=False),
        sa.Column('name', sa.String(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('classification', sa.String(), nullable=False),
        sa.Column('strategy', sa.String(), nullable=True),
        sa.Column('status', sa.String(), nullable=False),
    ]


def _instrument_tail_columns() -> list[sa.Column]:
    return [
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('thesis', sa.Text(), nullable=True),
        sa.Column('hold_conditions', sa.Text(), nullable=True),
        sa.Column('review_conditions', sa.Text(), nullable=True),
        sa.Column('exit_reasons', sa.Text(), nullable=True),
    ]


def _instrument_common_constraints() -> list[sa.schema.SchemaItem]:
    return [
        sa.CheckConstraint("(classification = 'core' AND strategy IS NULL) OR (classification = 'satellite' AND strategy IS NOT NULL)", name=op.f('ck_instruments_strategy_matches_classification')),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_instruments')),
        sa.UniqueConstraint('ticker', name=op.f('uq_instruments_ticker')),
    ]


def _swap_in_rebuilt(table: str) -> None:
    """古い表を消し（索引も消える）、作り直した表の名前を付け替える。"""
    op.drop_table(table, schema='personal')
    op.rename_table(f'{table}_rebuild', table, schema='personal')


def _rotation_columns(cost_column: sa.Column) -> list[sa.Column]:
    return [
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('instrument_id', sa.Integer(), nullable=False),
        sa.Column('symbol', sa.String(), nullable=False),
        sa.Column('evaluation_date', sa.Date(), nullable=False),
        cost_column,
        sa.Column('close_micros', sa.Integer(), nullable=False),
        sa.Column('definition_version', sa.String(), nullable=False),
        sa.Column('protection_stage', sa.String(), nullable=True),
        sa.Column('protection_stage_max', sa.String(), nullable=True),
        sa.Column('trend_stage', sa.String(), nullable=True),
        sa.Column('trend_health', sa.String(), nullable=True),
        sa.Column('stop_price_micros', sa.Integer(), nullable=True),
        sa.Column('stop_basis', sa.String(), nullable=True),
        sa.Column('event_risk', sa.String(), nullable=True),
        sa.Column('earnings_date', sa.Date(), nullable=True),
        sa.Column('state', sa.String(), nullable=False),
        sa.Column('reasons', sa.Text(), nullable=False),
        sa.Column('unevaluated', sa.Text(), nullable=False),
        sa.Column('evidence', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('backfilled', sa.Boolean(), server_default=sa.false(), nullable=False),
    ]


def _rotation_constraints() -> list[sa.schema.SchemaItem]:
    return [
        sa.ForeignKeyConstraint(['instrument_id'], ['personal.instruments.id'], name='fk_rotation_snapshots_instruments_instrument_id', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_rotation_snapshots')),
        sa.UniqueConstraint('instrument_id', 'evaluation_date', name='uq_rotation_snapshots_instrument_id_evaluation_date'),
    ]


def _rebuild_instruments_with_entry_price() -> None:
    op.create_table('instruments_rebuild',
    *_instrument_head_columns(),
    sa.Column('entry_date', sa.Date(), nullable=True),
    sa.Column('entry_price_micros', sa.Integer(), nullable=True),
    sa.Column('entry_price_source', sa.String(), nullable=True),
    *_instrument_tail_columns(),
    *_instrument_common_constraints(),
    sa.CheckConstraint("status != 'candidate' OR (entry_date IS NULL AND entry_price_micros IS NULL AND entry_price_source IS NULL)", name=op.f('ck_instruments_candidate_has_no_entry')),
    sa.CheckConstraint("(entry_price_micros IS NULL) = (entry_price_source IS NULL)", name=op.f('ck_instruments_entry_price_and_source_together')),
    sa.CheckConstraint("entry_price_micros IS NULL OR entry_price_micros > 0", name=op.f('ck_instruments_entry_price_is_positive')),
    schema='personal'
    )
    head = ', '.join(_INSTRUMENT_HEAD_COLUMNS)
    tail = ', '.join(_INSTRUMENT_TAIL_COLUMNS)
    op.execute(
        f'INSERT INTO personal.instruments_rebuild ({head}, entry_date, entry_price_micros, entry_price_source, {tail}) '
        f'SELECT {head}, NULL, '
        f'CASE WHEN average_cost_cents IS NULL THEN NULL ELSE average_cost_cents * {_CENTS_TO_MICROS} END, '
        "CASE WHEN average_cost_cents IS NULL THEN NULL ELSE 'legacy_average' END, "
        f'{tail} FROM personal.instruments'
    )
    _swap_in_rebuilt('instruments')


def _rebuild_instruments_with_quantity() -> None:
    """downgrade 用。数量・平均取得単価の列を NULL で戻す（値は戻らない）。"""
    op.create_table('instruments_rebuild',
    *_instrument_head_columns(),
    sa.Column('quantity', sa.String(), nullable=True),
    sa.Column('average_cost_cents', sa.Integer(), nullable=True),
    *_instrument_tail_columns(),
    *_instrument_common_constraints(),
    schema='personal'
    )
    head = ', '.join(_INSTRUMENT_HEAD_COLUMNS)
    tail = ', '.join(_INSTRUMENT_TAIL_COLUMNS)
    op.execute(
        f'INSERT INTO personal.instruments_rebuild ({head}, quantity, average_cost_cents, {tail}) '
        f'SELECT {head}, NULL, NULL, {tail} FROM personal.instruments'
    )
    _swap_in_rebuilt('instruments')


def _rebuild_rotation_snapshots_with_entry_price() -> None:
    op.create_table('rotation_snapshots_rebuild',
    *_rotation_columns(sa.Column('entry_price_micros', sa.Integer(), nullable=True)),
    *_rotation_constraints(),
    schema='personal'
    )
    before = ', '.join(_ROTATION_BEFORE_COST)
    after = ', '.join(_ROTATION_AFTER_COST)
    op.execute(
        f'INSERT INTO personal.rotation_snapshots_rebuild ({before}, entry_price_micros, {after}) '
        f'SELECT {before}, '
        f'CASE WHEN average_cost_cents IS NULL THEN NULL ELSE average_cost_cents * {_CENTS_TO_MICROS} END, '
        f'{after} FROM personal.rotation_snapshots'
    )
    _swap_in_rebuilt('rotation_snapshots')
    op.create_index(op.f('ix_rotation_snapshots_instrument_id'), 'rotation_snapshots', ['instrument_id'], unique=False, schema='personal')


def _rebuild_rotation_snapshots_with_average_cost() -> None:
    """downgrade 用。費用の列を `average_cost_cents`（NULL・値は戻らない）に戻す。"""
    op.create_table('rotation_snapshots_rebuild',
    *_rotation_columns(sa.Column('average_cost_cents', sa.Integer(), nullable=True)),
    *_rotation_constraints(),
    schema='personal'
    )
    before = ', '.join(_ROTATION_BEFORE_COST)
    after = ', '.join(_ROTATION_AFTER_COST)
    op.execute(
        f'INSERT INTO personal.rotation_snapshots_rebuild ({before}, average_cost_cents, {after}) '
        f'SELECT {before}, NULL, {after} FROM personal.rotation_snapshots'
    )
    _swap_in_rebuilt('rotation_snapshots')
    op.create_index(op.f('ix_rotation_snapshots_instrument_id'), 'rotation_snapshots', ['instrument_id'], unique=False, schema='personal')


def upgrade() -> None:
    """Upgrade schema."""
    _rebuild_instruments_with_entry_price()
    _rebuild_rotation_snapshots_with_entry_price()
    op.drop_table('dividends', schema='personal')
    with op.batch_alter_table('app_settings', schema='personal') as batch_op:
        batch_op.drop_column('rotation_limit_cents')
        batch_op.drop_column('multibagger_limit_cents')
        batch_op.drop_column('max_holdings')


def downgrade() -> None:
    """Downgrade schema（形だけ戻す。数量・単価は NULL、上限は既定値、dividends は空）。"""
    with op.batch_alter_table('app_settings', schema='personal') as batch_op:
        batch_op.add_column(sa.Column('rotation_limit_cents', sa.Integer(), server_default=str(_DEFAULT_ROTATION_LIMIT_CENTS), nullable=False))
        batch_op.add_column(sa.Column('multibagger_limit_cents', sa.Integer(), server_default=str(_DEFAULT_MULTIBAGGER_LIMIT_CENTS), nullable=False))
        batch_op.add_column(sa.Column('max_holdings', sa.Integer(), nullable=True))
    # 既定値は戻す行にだけ使う（p0001 の形は既定値なし）
    with op.batch_alter_table('app_settings', schema='personal') as batch_op:
        batch_op.alter_column('rotation_limit_cents', existing_type=sa.Integer(), existing_nullable=False, server_default=None)
        batch_op.alter_column('multibagger_limit_cents', existing_type=sa.Integer(), existing_nullable=False, server_default=None)
    op.create_table('dividends',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('received_on', sa.Date(), nullable=False),
    sa.Column('account', sa.String(), nullable=False),
    sa.Column('product', sa.String(), nullable=False),
    sa.Column('name', sa.String(), nullable=False),
    sa.Column('ticker', sa.String(), nullable=True),
    sa.Column('quantity', sa.String(), nullable=False),
    sa.Column('amount_jpy', sa.String(), nullable=False),
    sa.Column('dedup_key', sa.String(), nullable=False),
    sa.Column('source_file', sa.String(), nullable=False),
    sa.Column('imported_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_dividends')),
    sa.UniqueConstraint('dedup_key', name=op.f('uq_dividends_dedup_key')),
    schema='personal'
    )
    _rebuild_rotation_snapshots_with_average_cost()
    _rebuild_instruments_with_quantity()
