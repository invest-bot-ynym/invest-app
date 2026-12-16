"""株価の 4 表を personal から外し（prices.db へ移す）、API キーの列を足す。判定履歴は取引日で 1 件にする。

Revision ID: p0003
Revises: p0002
Create Date: 2026-12-12 12:00:00.000000

P3 の判断 1・10・13。株価の日足は取り直せるキャッシュなので、個人データ（personal.db）から外し、
別の DB（prices.db。`src/storage/prices_schema.py` が表を作る）に置く。**行は移さない**（取り直す）。
`app_settings` に Twelve Data の API キーの列 `twelve_data_api_key` を足す。
判定履歴 `rotation_snapshots` は「銘柄と取引日」で 1 件にする作り直し（Task 2。判断 10）も、この版でする。

⚠ この版は A 部の PR で確定させる。B 部と C 部では personal の版を上げない。
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'p0003'
down_revision: Union[str, Sequence[str], None] = 'p0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# rotation_snapshots の、price_run_id と backfilled 以外の列（p0001 と同じ。作り直しで行を写すときの並び）
_ROTATION_COMMON_COLUMNS = (
    'id', 'instrument_id', 'symbol', 'evaluation_date', 'average_cost_cents', 'close_micros',
    'definition_version', 'protection_stage', 'protection_stage_max', 'trend_stage', 'trend_health',
    'stop_price_micros', 'stop_basis', 'event_risk', 'earnings_date', 'state', 'reasons', 'unevaluated',
    'evidence', 'created_at',
)


def _rotation_common_columns() -> list[sa.Column]:
    return [
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('instrument_id', sa.Integer(), nullable=False),
        sa.Column('symbol', sa.String(), nullable=False),
        sa.Column('evaluation_date', sa.Date(), nullable=False),
        sa.Column('average_cost_cents', sa.Integer(), nullable=True),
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
    ]


def _swap_in_rebuilt_rotation_snapshots() -> None:
    """古い表を消し（索引も消える）、作り直した表の名前を付け替える。"""
    op.drop_table('rotation_snapshots', schema='personal')
    op.rename_table('rotation_snapshots_rebuild', 'rotation_snapshots', schema='personal')


def _rebuild_rotation_snapshots_by_date() -> None:
    """判定履歴を「銘柄と取引日」で 1 件にする形へ作り直す（判断 10）。

    `price_run_id` の列を消し、`backfilled`（NOT NULL・既定 false）を足し、`(instrument_id, evaluation_date)` を
    一意にする。同じ組の行が複数あれば `price_run_id` が最大の 1 行だけを写す（downgrade で `price_run_id` が
    NULL になった行しか無い組は、id が最大の 1 行）。

    ⚠ `batch_alter_table` は使わない。batch は表を反映し直して作るので、制約の並びが実行のたびに変わりうる
    （DDL の文字列が毎回同じにならない）。ここは明示した並びで作る。
    新しい表を別の名前で作り、行を写し、古い表を消して名前を付け替え、索引を作り直す。
    """
    op.create_table('rotation_snapshots_rebuild',
    *_rotation_common_columns(),
    sa.Column('backfilled', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.ForeignKeyConstraint(['instrument_id'], ['personal.instruments.id'], name='fk_rotation_snapshots_instruments_instrument_id', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rotation_snapshots')),
    sa.UniqueConstraint('instrument_id', 'evaluation_date', name='uq_rotation_snapshots_instrument_id_evaluation_date'),
    schema='personal'
    )
    columns = ', '.join(_ROTATION_COMMON_COLUMNS)
    selected = ', '.join(f'r.{name}' for name in _ROTATION_COMMON_COLUMNS)
    op.execute(
        f'INSERT INTO personal.rotation_snapshots_rebuild ({columns}) SELECT {selected} '
        'FROM personal.rotation_snapshots AS r '
        'WHERE r.id = (SELECT o.id FROM personal.rotation_snapshots AS o '
        'WHERE o.instrument_id = r.instrument_id AND o.evaluation_date = r.evaluation_date '
        'ORDER BY o.price_run_id DESC, o.id DESC LIMIT 1)'
    )
    _swap_in_rebuilt_rotation_snapshots()
    op.create_index(op.f('ix_rotation_snapshots_instrument_id'), 'rotation_snapshots', ['instrument_id'], unique=False, schema='personal')


def _rebuild_rotation_snapshots_by_price_run() -> None:
    """判定履歴を、価格 run の列（NULL 可・値は戻らない）と外部キーのある元の形へ作り直す（downgrade 用）。

    `backfilled` と `(instrument_id, evaluation_date)` の一意制約は外れる。
    """
    op.create_table('rotation_snapshots_rebuild',
    *_rotation_common_columns(),
    sa.Column('price_run_id', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['instrument_id'], ['personal.instruments.id'], name='fk_rotation_snapshots_instruments_instrument_id', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['price_run_id'], ['personal.price_fetch_runs.id'], name='fk_rotation_snapshots_price_fetch_runs_price_run_id'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_rotation_snapshots')),
    sa.UniqueConstraint('instrument_id', 'price_run_id', name='uq_rotation_snapshots_instrument_id_price_run_id'),
    schema='personal'
    )
    columns = ', '.join(_ROTATION_COMMON_COLUMNS)
    op.execute(
        f'INSERT INTO personal.rotation_snapshots_rebuild ({columns}) SELECT {columns} FROM personal.rotation_snapshots'
    )
    _swap_in_rebuilt_rotation_snapshots()
    op.create_index(op.f('ix_rotation_snapshots_instrument_id'), 'rotation_snapshots', ['instrument_id'], unique=False, schema='personal')
    op.create_index(op.f('ix_rotation_snapshots_price_run_id'), 'rotation_snapshots', ['price_run_id'], unique=False, schema='personal')


def upgrade() -> None:
    """Upgrade schema."""
    # 判定履歴を「銘柄と取引日」で 1 件にする（価格 run の列と外部キーをやめる。親の price_fetch_runs が
    # personal から無くなり、別のファイルへは外部キーを張れない。判断 10）
    _rebuild_rotation_snapshots_by_date()
    # 株価の 4 表を消す（子の表が先。索引は表と一緒に消える）。行は prices.db へ移さない
    op.drop_table('price_api_calls', schema='personal')
    op.drop_table('price_bars', schema='personal')
    op.drop_table('price_selections', schema='personal')
    op.drop_table('price_fetch_runs', schema='personal')
    with op.batch_alter_table('app_settings', schema='personal') as batch_op:
        batch_op.add_column(sa.Column('twelve_data_api_key', sa.String(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('app_settings', schema='personal') as batch_op:
        batch_op.drop_column('twelve_data_api_key')
    # 4 表を空で作り直す（p0001 と同じ形。消した行は戻らない）
    op.create_table('price_fetch_runs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('as_of_date', sa.Date(), nullable=False),
    sa.Column('screening_run_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('started_at', sa.DateTime(), nullable=False),
    sa.Column('finished_at', sa.DateTime(), nullable=True),
    sa.Column('note', sa.String(), server_default='', nullable=False),
    sa.CheckConstraint("status IN ('running', 'completed', 'failed')", name=op.f('ck_price_fetch_runs_status_is_known')),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_price_fetch_runs')),
    schema='personal'
    )
    with op.batch_alter_table('price_fetch_runs', schema='personal') as batch_op:
        batch_op.create_index(batch_op.f('ix_price_fetch_runs_as_of_date'), ['as_of_date'], unique=False)

    op.create_table('price_api_calls',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('price_run_id', sa.Integer(), nullable=False),
    sa.Column('called_at', sa.DateTime(), nullable=False),
    sa.Column('symbol', sa.String(), nullable=False),
    sa.Column('adjustment_mode', sa.String(), nullable=False),
    sa.Column('credits', sa.Integer(), nullable=False),
    sa.Column('outcome', sa.String(), nullable=False),
    sa.Column('detail', sa.String(), server_default='', nullable=False),
    sa.CheckConstraint("outcome IN ('ok', 'error')", name=op.f('ck_price_api_calls_outcome_is_known')),
    sa.ForeignKeyConstraint(['price_run_id'], ['personal.price_fetch_runs.id'], name='fk_price_api_calls_price_fetch_runs_price_run_id'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_price_api_calls')),
    schema='personal'
    )
    with op.batch_alter_table('price_api_calls', schema='personal') as batch_op:
        batch_op.create_index(batch_op.f('ix_price_api_calls_called_at'), ['called_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_price_api_calls_price_run_id'), ['price_run_id'], unique=False)

    op.create_table('price_bars',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('price_run_id', sa.Integer(), nullable=False),
    sa.Column('security_id', sa.Integer(), nullable=False),
    sa.Column('adjustment_mode', sa.String(), nullable=False),
    sa.Column('bar_date', sa.Date(), nullable=False),
    sa.Column('open_micros', sa.Integer(), nullable=False),
    sa.Column('high_micros', sa.Integer(), nullable=False),
    sa.Column('low_micros', sa.Integer(), nullable=False),
    sa.Column('close_micros', sa.Integer(), nullable=False),
    sa.Column('volume', sa.Integer(), nullable=True),
    sa.Column('source', sa.String(), server_default='twelve_data', nullable=False),
    sa.CheckConstraint("adjustment_mode IN ('splits', 'all')", name=op.f('ck_price_bars_adjustment_mode_is_known')),
    sa.ForeignKeyConstraint(['price_run_id'], ['personal.price_fetch_runs.id'], name='fk_price_bars_price_fetch_runs_price_run_id'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_price_bars')),
    sa.UniqueConstraint('price_run_id', 'security_id', 'adjustment_mode', 'bar_date', name='uq_price_bars_price_run_id_security_id_adjustment_mode_bar_date'),
    schema='personal'
    )
    with op.batch_alter_table('price_bars', schema='personal') as batch_op:
        batch_op.create_index('ix_price_bars_security_id_adjustment_mode_bar_date', ['security_id', 'adjustment_mode', 'bar_date'], unique=False)

    op.create_table('price_selections',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('price_run_id', sa.Integer(), nullable=False),
    sa.Column('security_id', sa.Integer(), nullable=True),
    sa.Column('symbol', sa.String(), nullable=False),
    sa.Column('basis', sa.String(), nullable=False),
    sa.Column('rank', sa.Integer(), nullable=False),
    sa.Column('radar_score', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(), nullable=False),
    sa.Column('reason', sa.String(), server_default='', nullable=False),
    sa.CheckConstraint("basis IN ('holding', 'benchmark', 'candidate')", name=op.f('ck_price_selections_basis_is_known')),
    sa.CheckConstraint("status IN ('selected', 'excluded_by_cap', 'not_updated', 'fetch_failed')", name=op.f('ck_price_selections_status_is_known')),
    sa.ForeignKeyConstraint(['price_run_id'], ['personal.price_fetch_runs.id'], name='fk_price_selections_price_fetch_runs_price_run_id'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_price_selections')),
    sa.UniqueConstraint('price_run_id', 'symbol', name='uq_price_selections_price_run_id_symbol'),
    schema='personal'
    )
    with op.batch_alter_table('price_selections', schema='personal') as batch_op:
        batch_op.create_index(batch_op.f('ix_price_selections_price_run_id'), ['price_run_id'], unique=False)

    # 判定履歴の価格 run の列と外部キーを戻す（親の price_fetch_runs は上で作り直した後。値は戻らない）
    _rebuild_rotation_snapshots_by_price_run()
