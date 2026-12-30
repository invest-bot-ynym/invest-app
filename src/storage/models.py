"""ORM モデルの基底。テーブルは Phase 2 の各機能の設計で追加する。

命名規約を metadata に入れておく。制約名が自動で決まらないと、
Alembic の差分生成と将来の PostgreSQL 移行で名前がぶれるため。
"""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    MetaData,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from src.storage.config import PERSONAL_SCHEMA, PRICES_SCHEMA

NAMING_CONVENTION = {
    # column_0_label は schema 付きの表で "personal_<表>_<列>" になる。
    # 1 ファイル時代の索引名（ix_<表>_<列>）を保つため、schema を含まない形にする
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(referenced_table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}


# 旧 1 ファイルから分けるときの personal の 9 表（`split_db` と移行の照合が使う。今の personal の表の一覧ではない）。
# 株価の 4 表（`src/storage/prices_schema.py` の PRICE_TABLES）は prices.db、それ以外の表は市場データ（market.db）
PERSONAL_TABLES: frozenset[str] = frozenset(
    {
        "app_settings",
        "instruments",
        "dividends",
        "rule_changes",
        "earnings_dates",
        "rotation_snapshots",
        "analysis_prompts",
        "analysis_answers",
        "ai_service_links",
    }
)

# 旧 1 ファイルの DB には無い、分けた後の移行（p0002 以降）で足した personal の表。
# 分けるとき（tools/split_db.py）は空のまま残す。今後 personal に表を足したらここに入れる
POST_SPLIT_PERSONAL_TABLES: frozenset[str] = frozenset(
    {
        "applied_operations",
        "daily_evaluations",
        "signal_events",
        "closed_trades",
        "segment_changes",
        "candidate_passes",
        "theses",
        "filing_memos",
    }
)

# 同じく、分けた後の移行（p0003 以降）で既存の personal の表に足した列（表 → 列）。
# 分けるときは元に無いので写さず、列の既定値（NULL か、`backfilled` の false）のまま残す。
# 分けた結果は p0003 の形なので、p0004 以降で足した列は入れない（`migration_check --transform` が見る）
POST_SPLIT_PERSONAL_COLUMNS: dict[str, frozenset[str]] = {
    "app_settings": frozenset({"twelve_data_api_key"}),
    "rotation_snapshots": frozenset({"backfilled"}),
}

# 旧 1 ファイルの DB には無い、分けた後の移行（m0002〜m0007）で足した market の表
# （毎日の決算の取り込みの記録・分析の材料・候補の一式・書類の本体の名前）。今後 market に表を足したらここに入れる
POST_SPLIT_MARKET_TABLES: frozenset[str] = frozenset(
    {
        "sec_daily_state",
        "sec_daily_filings",
        "sec_shares_state",
        "analysis_facts",
        "sec_company_info",
        "sec_analysis_state",
        "company_materials",
        "sec_8k_filings",
        "candidate_sets",
        "candidate_rows",
        "sec_report_documents",
    }
)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class AppSettings(Base):
    """運用ルールの保存先。常に1行（id=1）だけを使う。

    列は `Settings`（src/domain/types.py）の項目と同じ名前・同じ単位の整数。
    既定値と範囲は `Settings` が持つ。updated_at は naive UTC。
    """

    __tablename__ = "app_settings"
    __table_args__ = ({"schema": PERSONAL_SCHEMA},)

    id: Mapped[int] = mapped_column(primary_key=True)
    earnings_risk_days: Mapped[int]
    rotation_stop_pct: Mapped[int]
    rotation_trail_pct: Mapped[int]
    rotation_timeout_days: Mapped[int]
    multibagger_drawdown_pct: Mapped[int]
    multibagger_share_increase_pct: Mapped[int]
    multibagger_vti_lag_years: Mapped[int]
    rotation_surge_pct: Mapped[int]
    multibagger_surge_pct: Mapped[int]
    switch_signal_enabled: Mapped[bool]
    switch_margin_pt: Mapped[int]
    # 仮説の合図を出すか（p0006）。NULL は「出す」
    thesis_signals_enabled: Mapped[bool | None]
    candidate_count: Mapped[int]
    trade_cost_milli_pct: Mapped[int]
    gain_tax_milli_pct: Mapped[int]
    dividend_tax_us_milli_pct: Mapped[int]
    dividend_tax_jp_milli_pct: Mapped[int]
    updated_at: Mapped[datetime]
    # Twelve Data の API キー（P3 判断 13）。Settings の値には入れず、
    # settings_repo の price_api_key / set_price_api_key だけが読み書きする
    twelve_data_api_key: Mapped[str | None]


class Instrument(Base):
    """登録した銘柄（保有・候補の両方）。ticker は全体で一意。

    entry_date / entry_price_micros / entry_price_source は買った日・1 株の買値（マイクロ単位の整数）・
    その出どころ（`EntryPriceSource`）。保有のみ値を持つ（候補は常に NULL）。
    買値と出どころは両方あるか両方 NULL（CHECK 制約で守る）。日時は naive UTC。

    segment は枠（core・rotation・multibagger）。候補では「買うならどの枠か」の想定。
    position_no はその ticker の何回目の売買か（一度も持っていない候補は 0）。
    run_no は判定の回（持ち始め・枠の付け替え・買った日や買値の訂正・取り消しのたびに 1 進む。0 は判定なし）。
    segment_entry_date / segment_entry_value_micros は、枠を付け替えた保有だけが持つ「枠に入った日と
    基準の値」。NULL は「買った日と買値のまま」で、読むときは `instruments_repo.segment_basis` を通す。

    CHECK 制約は、DB を直接触ったときとマイグレーションのバグを守る。
    """

    __tablename__ = "instruments"
    __table_args__ = (
        CheckConstraint(
            "segment IN ('core', 'rotation', 'multibagger')", name="segment_is_known"
        ),
        CheckConstraint(
            "status != 'candidate' OR (entry_date IS NULL AND entry_price_micros IS NULL"
            " AND entry_price_source IS NULL AND segment_entry_date IS NULL"
            " AND segment_entry_value_micros IS NULL)",
            name="candidate_has_no_entry",
        ),
        CheckConstraint(
            "(segment_entry_date IS NULL) = (segment_entry_value_micros IS NULL)",
            name="segment_entry_together",
        ),
        CheckConstraint(
            "position_no >= 0 AND run_no >= 0"
            " AND (status != 'holding' OR (position_no >= 1 AND run_no >= 1))",
            name="numbers_match_status",
        ),
        CheckConstraint(
            "(entry_price_micros IS NULL) = (entry_price_source IS NULL)",
            name="entry_price_and_source_together",
        ),
        CheckConstraint(
            "entry_price_micros IS NULL OR entry_price_micros > 0",
            name="entry_price_is_positive",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    kind: Mapped[str]
    segment: Mapped[str]
    status: Mapped[str]
    position_no: Mapped[int]
    run_no: Mapped[int]
    entry_date: Mapped[date | None]
    entry_price_micros: Mapped[int | None]
    entry_price_source: Mapped[str | None]
    segment_entry_date: Mapped[date | None]
    segment_entry_value_micros: Mapped[int | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    # 投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）。空文字は入れない
    # （リポジトリが NULL に正規化する）。プロンプトにそのまま載る
    thesis: Mapped[str | None] = mapped_column(Text)
    hold_conditions: Mapped[str | None] = mapped_column(Text)
    review_conditions: Mapped[str | None] = mapped_column(Text)
    exit_reasons: Mapped[str | None] = mapped_column(Text)


class Security(Base):
    """スクリーニングの母集団（市場の全銘柄）。

    ynym が登録した銘柄を持つ instruments とは別物。あちらは「持っている
    ・狙っている銘柄」で、こちらは「市場に存在する銘柄」。混ぜない。

    eligibility は eligible / excluded / pending の三値
    （src/market/eligibility.py）。excluded は対象外だと判定できたもの、
    pending は判定に必要な情報が取れなかったもので、意味が違う。
    reason にはその理由を入れる（eligible のときだけ NULL）。

    日時は naive UTC。
    """

    __tablename__ = "securities"
    __table_args__ = (
        CheckConstraint(
            "eligibility IN ('eligible', 'excluded', 'pending')",
            name="eligibility_is_known",
        ),
        CheckConstraint(
            "(eligibility = 'eligible' AND reason IS NULL)"
            " OR (eligibility <> 'eligible' AND reason IS NOT NULL)",
            name="reason_matches_eligibility",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    symbol: Mapped[str] = mapped_column(unique=True)
    cik: Mapped[int | None]
    name: Mapped[str]
    exchange: Mapped[str | None]
    is_etf: Mapped[bool]
    is_test_issue: Mapped[bool]
    financial_status: Mapped[str | None]
    eligibility: Mapped[str]
    reason: Mapped[str | None]
    updated_at: Mapped[datetime]


class FinancialFact(Base):
    """EDGAR frames から取得した財務の事実を、そのまま保存する。

    採用の判断はここでは行わない（仕様 7-1章）。訂正提出で値が変わっても
    上書きせず、accn 違いの別行として積む。どれを正とするかの規則は
    3s（指標辞書）で決め、3b が適用する。

    val は XBRL の値をそのまま整数で持つ（金額・株数はいずれも整数で返る。
    SQLite に float を置かない既存規約とも整合する）。PostgreSQL 移行後は
    int4（上限 2,147,483,647）になり、Apple 級の総資産（約 3.6×10¹¹）が
    収まらないため BigInteger にする。

    start は残高項目では NULL。日時は naive UTC。
    """

    __tablename__ = "financial_facts"
    __table_args__ = (
        # 倍率 0 だと全値が 0 になり、読み出し（val / scale）でゼロ除算する。
        # parse_frame の入口でも弾くが、ORM 直書きや生 SQL は通ってしまう
        CheckConstraint("scale >= 1", name="ck_financial_facts_scale_positive"),
        CheckConstraint("qtrs BETWEEN 0 AND 4", name="ck_financial_facts_qtrs_range"),
        UniqueConstraint(
            # ⚠ `frame` は方式B に存在しない概念なので列ごと消した（設計 7-1節）。
            # 実期間（end, qtrs）で一意にする。どちらも NOT NULL なので
            # NULL が混じらず、取り込みの冪等性が保たれる
            "cik",
            "taxonomy",
            "tag",
            "unit",
            "end",
            "qtrs",
            "accn",
            name="uq_financial_facts_identity",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    cik: Mapped[int] = mapped_column(index=True)
    taxonomy: Mapped[str]
    tag: Mapped[str]
    unit: Mapped[str]
    start: Mapped[date | None]
    end: Mapped[date]
    # ⚠ 四半期数（設計 6-2節）。0=時点値 / 1=3か月 / 2〜4=累計。
    # ⚠ SEC が明示した値で、`start`/`end` からの推定より強い情報（設計 7-2節）。
    qtrs: Mapped[int] = mapped_column(nullable=False)
    val: Mapped[int] = mapped_column(BigInteger)
    # ⚠ val は scale 倍した整数（実際の値 = val / scale）。
    # 金額と株数は整数で返るので 1 だが、EPS のような1株当たりの値は小数で
    # 返るため倍率を掛けて持つ（SQLite に float を置かない既存規約）。
    # 倍率を変えたら過去の行と混ざるので、行ごとに持たせて後から解釈できるようにする
    scale: Mapped[int] = mapped_column(default=1, server_default="1")
    # 提出の受理番号。訂正提出の識別に使う
    accn: Mapped[str]
    fetched_at: Mapped[datetime]


class RuleChange(Base):
    """運用ルールが動いた記録。追記専用で、書き換えも削除もしない。

    区分・戦略の変更（銘柄あり）と、上限額の変更（銘柄なし）を1つの表に混ぜる。
    「上限が動いた出来事」を時系列で一本に読めるようにするため（設計書 4-1）。

    外部キーは張らない。履歴は「当時の事実」であって現在の行への参照ではなく、
    銘柄を消しても記録は残るべきだから（設計書 4-3）。そのため銘柄コードは
    symbol に控える。

    old_value / new_value は内部表現の文字列で、field が解釈を決める。
    金額はセント整数の10進表記（設計書 4-2・4-4）。日時は naive UTC。
    """

    __tablename__ = "rule_changes"
    __table_args__ = ({"schema": PERSONAL_SCHEMA},)

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(index=True)
    instrument_id: Mapped[int | None]
    symbol: Mapped[str | None]
    field: Mapped[str]
    old_value: Mapped[str | None]
    new_value: Mapped[str | None]
    reason: Mapped[str | None]


class SubmissionMeta(Base):
    """提出メタデータ（設計 4-1-5-1章 a）。

    共通列の正は FSDS の `sub.txt`。submissions API は FSDS に無い提出（8-K 等）の
    追加と `items` の補充だけを行う（analysis-framework-review 8章 裁定#2。
    出所は `metadata_source` / `items_source` が持つ）。
    Point-in-time 判定の材料で、FinancialFact の accn と (cik, accn) で結合して使う。

    acceptance_datetime は naive UTC（既存規約）。
    """

    __tablename__ = "submission_meta"
    __table_args__ = (
        UniqueConstraint("cik", "accn", name="uq_submission_meta_cik_accn"),
        # 出所の列（c81f4a2d6e09。計画 2026-09-23-b5 の G2）。
        # ⚠ name は接頭辞なしで渡す（規約で ck_submission_meta_<名前> になる）
        CheckConstraint(
            "metadata_source IN ('fsds', 'submissions_api')",
            name="metadata_source",
        ),
        CheckConstraint(
            "items_source IS NULL OR items_source = 'submissions_api'",
            name="items_source",
        ),
        # 片方だけ埋まった行を作らせない
        CheckConstraint(
            "(items IS NULL) = (items_source IS NULL)",
            name="items_pair",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # uq_submission_meta_cik_accn（先頭列が cik）で WHERE cik = ... を賄えるため
    # 単独インデックスは持たない（51ffaf5825db で削除）
    cik: Mapped[int]
    accn: Mapped[str]
    # 10-K / 10-K/A / 10-Q / 10-Q/A / 8-K など。採用対象の絞り込みは
    # 選択側（4-1-5-1章 d）で行うので、ここでは絞らず全部保存する
    form: Mapped[str]
    filing_date: Mapped[date | None]
    # 時系列判定の正本（filing_date ではない。設計 4-1-5-1章 b）
    acceptance_datetime: Mapped[datetime]
    report_date: Mapped[date | None]
    # form 末尾 /A（訂正提出）。10-3-T1 で機械検出可能と確認済み
    is_amendment: Mapped[bool]
    fetched_at: Mapped[datetime]
    # --- B-2 で足した提出由来の3列（方式B / FSDS の `sub.txt`）-----------------
    # ⚠ いずれも nullable。現行の submissions API 経路では埋まらない（設計 3-4節）
    #
    # ⚠ **提出由来の会計年度・会計期。行自身の fy / fp へ流さない**（設計 3-4節）。
    # 名前が「会計年度」だと実装者が行の年度判定や結合キーに使い、
    # それがまさに比較期間の混入を起こす（同 6-1節）。だから別名で持つ
    filing_fy: Mapped[int | None]
    filing_fp: Mapped[str | None]
    # ⚠ 決算期末（MMDD）。`fye_month` の供給に要る（計画 2026-09-21-b2 の D2。
    # 設計書 3-4節の保存契約はこの列を挙げていなかったが、
    # `src/scoring/periods.py` の `FyeSource` は fye / period / accepted の
    # 3つを取り、この表が持っていたのは後ろ2つだけだった）
    # ⚠ **月だけへ落とさない。**`DD` を捨てる判断は `grid_month()` が持つ
    # （`fye=0229` の企業は非閏年に ddate が 0228 になるため、その月の末日で作る）
    fye: Mapped[str | None]
    # --- 出所の列（B-5。analysis-framework-review 8章 裁定#2 ③）-----------------
    # 出所は行全体ではなく2列で持つ。FSDS が正で、API は FSDS 由来の共通列を上書きしない
    #
    # 共通列（form / filing_date / acceptance_datetime / report_date /
    # is_amendment）と fye / filing_fy / filing_fp の出所。'fsds' か 'submissions_api'
    metadata_source: Mapped[str]
    # submissions API の filings.recent.items（例 "2.02,9.01"）。
    # ⚠ "" は「API が見て、項目が無かった」、None は「API で見ていない」
    items: Mapped[str | None]
    # items の出所。今は 'submissions_api' だけ（items と None の有無がそろう）
    items_source: Mapped[str | None]


class PriceFetchRun(Base):
    """株価取得の1回ぶんの実行（Phase 3c-1 設計
    `docs/plans/2026-09-23-3c1-price-fetch.md` D5）。

    同じ `as_of_date` の `running` run が残っていれば再開し、無ければ新規作成する
    （中断からの再開点は `PriceApiCall`）。すべての選抜を処理し終えたら `completed`。

    4 表（この表・PriceSelection・PriceBar・PriceApiCall）は取り直せるキャッシュなので、
    個人データ（personal.db）ではなく prices.db（schema `prices`）に置く。マイグレーションは持たず、
    `src/storage/prices_schema.py` が表を作り、版が違えば作り直す（P3 判断 1）。
    """

    __tablename__ = "price_fetch_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'completed', 'failed')",
            name="status_is_known",
        ),
        {"schema": PRICES_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    as_of_date: Mapped[date] = mapped_column(index=True)
    # 選抜に使った公開 screening run。外部キーは張らない（既存方針）
    screening_run_id: Mapped[int]
    status: Mapped[str]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    note: Mapped[str] = mapped_column(default="", server_default="")
    # この run を作ったときの取得対象（[[symbol, adjustment_mode], ...] を名前の順に並べた JSON。P3 判断 12）。
    # 応答を受けるとき・完了にするときに、今の対象と同じことを確かめるために持つ
    targets_json: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    # 1 系列で取る日足の本数（Twelve Data の outputsize）
    outputsize: Mapped[int] = mapped_column(default=300, server_default="300")


class PriceSelection(Base):
    """1 run で取得対象に選ばれた銘柄（同設計 D3・D4・D6）。

    保有を先に確保し、残り枠を候補へ配る（`radar_score` の列は使わず NULL を入れる）。溢れた候補は
    `excluded_by_cap`、日次クレジット上限で見送った分は `not_updated`、
    取得自体に失敗した分は `fetch_failed`（理由は `reason`）。
    """

    __tablename__ = "price_selections"
    __table_args__ = (
        CheckConstraint(
            "basis IN ('holding', 'benchmark', 'candidate')",
            name="basis_is_known",
        ),
        CheckConstraint(
            "status IN ('selected', 'excluded_by_cap', 'not_updated', 'fetch_failed')",
            name="status_is_known",
        ),
        UniqueConstraint(
            "price_run_id", "symbol", name="uq_price_selections_price_run_id_symbol"
        ),
        {"schema": PRICES_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    price_run_id: Mapped[int] = mapped_column(
        ForeignKey(
            "prices.price_fetch_runs.id",
            name="fk_price_selections_price_fetch_runs_price_run_id",
        ),
        index=True,
    )
    # securities に無い保有（ticker が母集団に居ない）は None のまま fetch_failed で残す
    security_id: Mapped[int | None]
    symbol: Mapped[str]
    basis: Mapped[str]
    rank: Mapped[int]
    radar_score: Mapped[int | None]
    status: Mapped[str]
    reason: Mapped[str] = mapped_column(default="", server_default="")


class PriceBar(Base):
    """1 run・1銘柄・1調整方式・1日ぶんの株価バー（同設計 D4・D7）。

    `splits`（分割調整のみ）・`all`（配当込み。PC と Actions）・`none`（調整なし。端末）を別行で持つ。
    `completed` の run は新しい3つだけ残し、それより古い run の行は削除する
    （`prune_price_bars`。1 run ≒ 30万行のため放置しない）。
    """

    __tablename__ = "price_bars"
    __table_args__ = (
        CheckConstraint(
            "adjustment_mode IN ('splits', 'all', 'none')",
            name="adjustment_mode_is_known",
        ),
        UniqueConstraint(
            "price_run_id",
            "security_id",
            "adjustment_mode",
            "bar_date",
            name="uq_price_bars_price_run_id_security_id_adjustment_mode_bar_date",
        ),
        Index(
            "ix_price_bars_security_id_adjustment_mode_bar_date",
            "security_id",
            "adjustment_mode",
            "bar_date",
        ),
        {"schema": PRICES_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    price_run_id: Mapped[int] = mapped_column(
        ForeignKey(
            "prices.price_fetch_runs.id",
            name="fk_price_bars_price_fetch_runs_price_run_id",
        )
    )
    security_id: Mapped[int]
    adjustment_mode: Mapped[str]
    bar_date: Mapped[date]
    # OHLC はマイクロ単位の整数（SQLite に float を置かない既存規約）
    open_micros: Mapped[int]
    high_micros: Mapped[int]
    low_micros: Mapped[int]
    close_micros: Mapped[int]
    volume: Mapped[int | None]
    source: Mapped[str] = mapped_column(
        default="twelve_data", server_default="twelve_data"
    )


class PriceApiCall(Base):
    """外部 API 呼び出しの記録（同設計 D4・D5・D8）。

    1系列の取得ごとに1行を書いて commit する。**再開時はこの表で
    `outcome='ok'` 済みの系列を取り直さない**（再開点そのもの）。
    `error` は 404 等の例外にしない失敗、401/403 は全体を止める判断に使う。
    """

    __tablename__ = "price_api_calls"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('ok', 'error')",
            name="outcome_is_known",
        ),
        {"schema": PRICES_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    price_run_id: Mapped[int] = mapped_column(
        ForeignKey(
            "prices.price_fetch_runs.id",
            name="fk_price_api_calls_price_fetch_runs_price_run_id",
        ),
        index=True,
    )
    called_at: Mapped[datetime] = mapped_column(index=True)  # UTC（naive）
    symbol: Mapped[str]
    adjustment_mode: Mapped[str]
    credits: Mapped[int]
    outcome: Mapped[str]
    detail: Mapped[str] = mapped_column(default="", server_default="")


class SharesOutstandingFact(Base):
    """発行済株式数の事実（Phase 3c-2 設計）。

    SEC EDGAR から取得した発行済株式数を、そのまま保存する。
    訂正提出で値が変わっても上書きせず、accn 違いの別行として積む。
    どれを正とするかの規則は後段で決める。

    val は事実の値を整数で持つ。日時は naive UTC。
    """

    __tablename__ = "shares_outstanding_facts"
    __table_args__ = (
        UniqueConstraint(
            "cik", "accn", "end", "val", name="uq_shares_outstanding_facts_identity"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    cik: Mapped[int] = mapped_column(index=True)
    accn: Mapped[str]
    end: Mapped[date]
    filed: Mapped[date]
    form: Mapped[str]
    val: Mapped[int]
    fetched_at: Mapped[datetime]


class SecDailyState(Base):
    """毎日の決算の取り込みが、どの日まで済んだか（1 行だけ。P3 判断 7・28）。

    `through` はその日まで（その日を含む）の提出を取り込み終えた日。行は種の道具（C 部）が入れる。
    行が無いと `catch_up` は止まる（どこから取るかを推測しない）。
    """

    __tablename__ = "sec_daily_state"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    through: Mapped[date]


class SecDailyFiling(Base):
    """毎日の決算の取り込みで、1 件の提出をどう扱ったかの記録（accn が主キー。P3 判断 7・22）。

    status: ingested（取り込んだ）・present（FSDS が入れた提出メタがあるので飛ばした）・
    no_facts（companyfacts が無い、または対象の行が無い）・quarantined（検査に落ちたので何も入れていない）。
    quarantined は公開データの一覧（manifest）に載る。reason は quarantined のときの理由（それ以外は空）。
    accepted は取り込んだときの受理日時（naive UTC）で、取り込まなかった提出は空。
    """

    __tablename__ = "sec_daily_filings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ingested', 'present', 'no_facts', 'quarantined')",
            name="status_is_known",
        ),
    )

    accn: Mapped[str] = mapped_column(primary_key=True)
    cik: Mapped[int]
    form: Mapped[str]
    filed: Mapped[date]
    accepted: Mapped[datetime | None]
    status: Mapped[str]
    reason: Mapped[str] = mapped_column(default="", server_default="")
    processed_at: Mapped[datetime]


class SecSharesState(Base):
    """発行済株式数を取れたかの、会社ごとの記録（P3 判断 8）。

    status: ok（行を入れた）・no_value（companyfacts はあるが株式数のタグが無い）・
    not_found（companyfacts が 404）・failed（取得か解析の失敗。次の回で取り直す）・
    gave_up（続けて 3 回失敗した。その会社の次の提出の取り込みで取り直す）。
    failures は続けて失敗した回数（成功したら 0 に戻る）。
    """

    __tablename__ = "sec_shares_state"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ok', 'no_value', 'not_found', 'failed', 'gave_up')",
            name="status_is_known",
        ),
        CheckConstraint("failures >= 0", name="failures_non_negative"),
    )

    cik: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    status: Mapped[str]
    failures: Mapped[int] = mapped_column(default=0, server_default="0")
    tried_at: Mapped[datetime]


class AnalysisFact(Base):
    """分析の材料の事実（作り直し② 判断 4）。`financial_facts` と同じ列に、提出日と様式を足したもの。

    `financial_facts` の形をそのまま写す（val は scale 倍した整数・訂正提出は accn 違いの別行）。
    窓より前の提出は `submission_meta` に無いので、提出の時点は `filed` から決める。
    """

    __tablename__ = "analysis_facts"
    __table_args__ = (
        CheckConstraint("scale >= 1", name="scale_positive"),
        CheckConstraint("qtrs BETWEEN 0 AND 4", name="qtrs_range"),
        UniqueConstraint(
            "cik",
            "taxonomy",
            "tag",
            "unit",
            "end",
            "qtrs",
            "accn",
            name="uq_analysis_facts_identity",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    cik: Mapped[int] = mapped_column(index=True)
    taxonomy: Mapped[str]
    tag: Mapped[str]
    unit: Mapped[str]
    start: Mapped[date | None]
    end: Mapped[date]
    qtrs: Mapped[int] = mapped_column(nullable=False)
    val: Mapped[int] = mapped_column(BigInteger)
    scale: Mapped[int] = mapped_column(default=1, server_default="1")
    accn: Mapped[str]
    fetched_at: Mapped[datetime]
    # 提出日（companyfacts の `filed`。米国東部の日付）と様式（10-K・10-Q など。`/A` を含む）
    filed: Mapped[date]
    form: Mapped[str]


class SecCompanyInfo(Base):
    """会社ごとの SIC（業種コード。作り直し② 判断 7）。

    `sic` は submissions の最上位の `sic` を整数に直したもの。空・数でない・範囲の外は NULL。
    1 つの CIK に銘柄が複数あるので、`securities` ではなくここに持つ。
    """

    __tablename__ = "sec_company_info"
    __table_args__ = (
        CheckConstraint("sic IS NULL OR sic BETWEEN 100 AND 9999", name="sic_range"),
    )

    cik: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    sic: Mapped[int | None]
    updated_at: Mapped[datetime]


class SecAnalysisState(Base):
    """分析の材料を会社ごとに埋めた記録（作り直し② 判断 5）。

    status: done（行と SIC を入れた）・not_found（companyfacts が 404）・
    failed（取得か解析の失敗。次の回で取り直す）・gave_up（続けて 3 回失敗した）。
    failures は続けて失敗した回数（成功したら 0 に戻る）。rows は入れた `analysis_facts` の行数。
    filings_8k_from は 8-K（`sec_8k_filings`）がそろっている最初の日（埋めが済むまで NULL。作り直し② B 部）。
    """

    __tablename__ = "sec_analysis_state"
    __table_args__ = (
        CheckConstraint(
            "status IN ('done', 'not_found', 'failed', 'gave_up')",
            name="status_is_known",
        ),
        CheckConstraint("failures >= 0", name="failures_non_negative"),
        CheckConstraint("rows >= 0", name="rows_non_negative"),
    )

    cik: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    status: Mapped[str]
    failures: Mapped[int] = mapped_column(default=0, server_default="0")
    tried_at: Mapped[datetime]
    rows: Mapped[int] = mapped_column(default=0, server_default="0")
    filings_8k_from: Mapped[date | None]


class CompanyMaterials(Base):
    """会社ごとの財務と配当の材料（1 社 1 行。作り直し② B 部 判断 1・2）。

    Actions の `materials` が作り、公開データ（core）に載せる。比率は小数第 6 位の文字列。
    `input_signature`（入力の印）と `computed_at` は作り直しの判定に使う列で、公開しない。
    core には無いので、ブラウザでもモデルのまま読めるように後読み（deferred）にする。
    """

    __tablename__ = "company_materials"
    __table_args__ = (
        CheckConstraint(
            "dividend_cut IN ('met', 'unmet', 'unknown')",
            name="dividend_cut_is_known",
        ),
        CheckConstraint(
            "next_report_source IS NULL OR next_report_source IN ('8-K', '10-Q')",
            name="next_report_source_is_known",
        ),
    )

    cik: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    definition_version: Mapped[str]
    basis_accn: Mapped[str | None]
    basis_form: Mapped[str | None]
    basis_period_end: Mapped[date | None]
    basis_accepted: Mapped[datetime | None]
    revenue_growth: Mapped[str | None]
    gross_profit_growth: Mapped[str | None]
    gross_profit_to_assets: Mapped[str | None]
    gross_margin: Mapped[str | None]
    share_change: Mapped[str | None]
    asset_profit_gap: Mapped[str | None]
    payout_ratio: Mapped[str | None]
    fcf_coverage: Mapped[str | None]
    dps_ttm: Mapped[str | None]
    dps_latest: Mapped[str | None]
    dividend_change: Mapped[str | None]
    dividend_streak_years: Mapped[int | None]
    is_loss: Mapped[bool | None]
    operating_cf_falling: Mapped[bool | None]
    debt_rising: Mapped[bool | None]
    dividend_cut: Mapped[str]
    dividend_cut_reason: Mapped[str | None]
    filings_8k_from: Mapped[date | None]
    input_signature: Mapped[str] = mapped_column(deferred=True)
    computed_at: Mapped[datetime] = mapped_column(deferred=True)
    # 次の決算の発表日の推定。source は使った提出の種類（10-Q は 10-K を含む）
    next_report_estimate: Mapped[date | None]
    next_report_source: Mapped[str | None]
    last_report_filed: Mapped[date | None]
    # 1 つ前の四半期の売上の伸び（作り直し③ B 部。仮説の合図に使う）
    revenue_growth_prior: Mapped[str | None]


class SecReportDocument(Base):
    """10-K・10-Q の本体のファイル名（会社ごと・様式ごとに最新の 1 行。作り直し③ B 部）。"""

    __tablename__ = "sec_report_documents"
    __table_args__ = (CheckConstraint("form IN ('10-K', '10-Q')", name="form_is_report"),)

    cik: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    form: Mapped[str] = mapped_column(primary_key=True)
    accn: Mapped[str]
    filed: Mapped[date]
    period_end: Mapped[date | None]
    document: Mapped[str]


class CandidateSet(Base):
    """候補の一式（作り直し② C 部）。端末が当てる先で、公開データでは空。fetched_at は naive UTC。"""

    __tablename__ = "candidate_sets"

    id: Mapped[int] = mapped_column(primary_key=True)
    trade_date: Mapped[date]
    fetched_at: Mapped[datetime]
    rules_version: Mapped[str]
    materials_version: Mapped[str]
    base_data_id: Mapped[str]


class CandidateRow(Base):
    """候補の一式の 1 行（1 銘柄 × 1 つの枠）。checks は、条件の結果と株価の位置の JSON。"""

    __tablename__ = "candidate_rows"
    __table_args__ = (
        CheckConstraint("segment IN ('rotation', 'multibagger')", name="segment_is_known"),
        CheckConstraint("state IN ('qualified', 'overextended', 'unknown')", name="state_is_known"),
        UniqueConstraint("set_id", "segment", "symbol", name="uq_candidate_rows_set_id_segment_symbol"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    set_id: Mapped[int] = mapped_column(
        ForeignKey("candidate_sets.id", name="fk_candidate_rows_candidate_sets_set_id")
    )
    symbol: Mapped[str]
    cik: Mapped[int]
    segment: Mapped[str]
    state: Mapped[str]
    rank_value: Mapped[int | None]
    checks: Mapped[str] = mapped_column(Text)


class Sec8kFiling(Base):
    """8-K の提出の一覧（作り直し② B 部 判断 3）。財務の計算の入力（`submission_meta`）には混ぜない。"""

    __tablename__ = "sec_8k_filings"
    __table_args__ = (
        CheckConstraint("form IN ('8-K', '8-K/A')", name="form_is_8k"),
        UniqueConstraint("cik", "accn", name="uq_sec_8k_filings_cik_accn"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    cik: Mapped[int] = mapped_column(index=True)
    accn: Mapped[str]
    filed: Mapped[date]
    form: Mapped[str]
    items: Mapped[str | None]


class EarningsDate(Base):
    """次回決算日の手入力（rotation 設計 9-6）。

    追記のみで、銘柄ごとに entered_at が最も新しい行を使う（更新も削除もしない）。
    C-2（8-K の自動検知）は未実装なので、MVP の入力は手入力だけ。日時は naive UTC。
    """

    __tablename__ = "earnings_dates"
    __table_args__ = ({"schema": PERSONAL_SCHEMA},)

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.instruments.id",
            name="fk_earnings_dates_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        index=True,
    )
    earnings_date: Mapped[date]
    entered_at: Mapped[datetime]


class RotationSnapshot(Base):
    """rotation の保有ごとの判定履歴（rotation 設計 9-7）。

    1行 = 1銘柄 × 1取引日（評価日）。同じ取引日でもう一度判定したら置き換える
    （前回値の読み出しは評価日がその日より前の行だけ）。`backfilled` は、開かなかった日の判定を
    後から作った行（P3 判断 10・11）。

    価格・費用（`entry_price_micros`）はマイクロ単位の整数（既存規約）。reasons /
    unevaluated / evidence は JSON を文字列として持つ（解釈は repo 層より上）。
    日時は naive UTC。
    """

    __tablename__ = "rotation_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id",
            "evaluation_date",
            name="uq_rotation_snapshots_instrument_id_evaluation_date",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.instruments.id",
            name="fk_rotation_snapshots_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        index=True,
    )
    symbol: Mapped[str]
    evaluation_date: Mapped[date]
    entry_price_micros: Mapped[int | None]
    close_micros: Mapped[int]
    definition_version: Mapped[str]
    protection_stage: Mapped[str | None]
    protection_stage_max: Mapped[str | None]
    trend_stage: Mapped[str | None]
    trend_health: Mapped[str | None]
    stop_price_micros: Mapped[int | None]
    stop_basis: Mapped[str | None]
    event_risk: Mapped[str | None]
    earnings_date: Mapped[date | None]
    state: Mapped[str]
    reasons: Mapped[str] = mapped_column(Text)
    unevaluated: Mapped[str] = mapped_column(Text)
    evidence: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]
    backfilled: Mapped[bool] = mapped_column(default=False, server_default=false())


class DailyEvaluation(Base):
    """保有の、取引日ごとの合図の判定（作り直し② B 部）。1 行 = 1 銘柄 × 1 つの回（run_no）× 1 取引日。

    値はマイクロ単位の整数。close_micros は調整なしの終値、entry_value_micros・high_micros は、
    買値と高値をその日の株数の基準に直した値。signals は JSON（種別 → 状態・足りない入力・根拠）。
    settings_source は、その日の設定値で判定したか（as_of）、今の設定値で判定したか（current）。
    materials_accepted は、判定に使った決算の材料の受付の日時（使っていなければ NULL）。日時は naive UTC。
    """

    __tablename__ = "daily_evaluations"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id", "run_no", "trade_date",
            name="uq_daily_evaluations_instrument_id_run_no_trade_date",
        ),
        CheckConstraint(
            "segment IN ('core', 'rotation', 'multibagger')", name="segment_is_known"
        ),
        CheckConstraint("settings_source IN ('as_of', 'current')", name="settings_source_is_known"),
        CheckConstraint("(high_micros IS NULL) = (high_date IS NULL)", name="high_and_date_together"),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.instruments.id",
            name="fk_daily_evaluations_instruments_instrument_id",
            ondelete="CASCADE",
        )
    )
    position_no: Mapped[int]
    run_no: Mapped[int]
    trade_date: Mapped[date]
    segment: Mapped[str]
    close_micros: Mapped[int]
    entry_value_micros: Mapped[int | None]
    high_micros: Mapped[int | None]
    high_date: Mapped[date | None]
    signals: Mapped[str] = mapped_column(Text)
    rules_version: Mapped[str]
    settings_source: Mapped[str]
    materials_accepted: Mapped[datetime | None]
    backfilled: Mapped[bool]
    created_at: Mapped[datetime]


class SignalEvent(Base):
    """合図の記録（出た・終わった・ynym の判断）。画面の行動はこの表から出す（作り直し② B 部）。

    kind は `src/analysis/signals.py` の `SignalKind`。occurred_on は起きた日、found_on は見つけた日。
    stage は、同じ日に出し直したときだけ 2 以上。settings・evidence は JSON（evidence は画面に出す値だけで、
    判定には使わない）。basis_key・basis_accepted は財務の合図の決算期末と受付（株価の合図は空文字と NULL）。
    dividend_change は減配のときの変化率（小数第 6 位の文字列）。decision_level は、急落の判断のときの
    「終値 ÷ 高値 − 1」（同じ形の文字列）。日時は naive UTC。
    """

    __tablename__ = "signal_events"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id", "run_no", "kind", "occurred_on", "stage",
            name="uq_signal_events_instrument_id_run_no_kind_occurred_on_stage",
        ),
        CheckConstraint("stage >= 1", name="stage_is_positive"),
        CheckConstraint("decision IS NULL OR decision IN ('keep', 'sell')", name="decision_is_known"),
        CheckConstraint("(decision IS NULL) = (decided_at IS NULL)", name="decision_and_time_together"),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.instruments.id",
            name="fk_signal_events_instruments_instrument_id",
            ondelete="CASCADE",
        )
    )
    position_no: Mapped[int]
    run_no: Mapped[int]
    kind: Mapped[str]
    occurred_on: Mapped[date]
    found_on: Mapped[date]
    # この合図を記録した判定の行の取引日。最新の日を判定し直すとき、その日の分だけを消すのに使う
    # （found_on で絞ると、同じときに埋めた古い日の合図まで消える）
    evaluated_on: Mapped[date]
    stage: Mapped[int]
    rules_version: Mapped[str]
    settings: Mapped[str] = mapped_column(Text)
    basis_key: Mapped[str]
    basis_accepted: Mapped[datetime | None]
    dividend_change: Mapped[str | None]
    evidence: Mapped[str] = mapped_column(Text)
    resolved_on: Mapped[date | None]
    decision: Mapped[str | None]
    decided_at: Mapped[datetime | None]
    decision_level: Mapped[str | None]
    created_at: Mapped[datetime]


class ClosedTrade(Base):
    """売り終えた売買の記録（作り直し② B 部）。銘柄を消しても残すので、instruments は参照しない。

    `…_at_exit_micros` は、起点の値を売った日の株数の基準に直した値（売った後は株価を取らないため）。
    買った日・買値が分からないまま売った保有は NULL。日時は naive UTC。
    """

    __tablename__ = "closed_trades"
    __table_args__ = (
        UniqueConstraint("ticker", "position_no", name="uq_closed_trades_ticker_position_no"),
        CheckConstraint(
            "segment IN ('core', 'rotation', 'multibagger')", name="segment_is_known"
        ),
        CheckConstraint(
            "(exit_price_micros IS NULL) = (exit_price_source IS NULL)",
            name="exit_price_and_source_together",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str]
    name: Mapped[str]
    kind: Mapped[str]
    segment: Mapped[str]
    position_no: Mapped[int]
    entry_date: Mapped[date | None]
    entry_price_micros: Mapped[int | None]
    entry_price_source: Mapped[str | None]
    entry_value_at_exit_micros: Mapped[int | None]
    exit_date: Mapped[date]
    exit_price_micros: Mapped[int | None]
    exit_price_source: Mapped[str | None]
    exit_signal_kind: Mapped[str | None]
    segment_entry_date: Mapped[date | None]
    segment_entry_value_micros: Mapped[int | None]
    segment_entry_value_at_exit_micros: Mapped[int | None]
    closed_at: Mapped[datetime]


class SegmentChange(Base):
    """枠の付け替えの記録（作り直し② B 部）。instruments は参照しない（銘柄を消しても売った分は残す）。

    from_entry_date・from_entry_value_micros は前の枠の起点（`segment_basis`）。
    from_entry_value_at_change_micros は、それを付け替えた日の株数の基準に直した値。日時は naive UTC。
    """

    __tablename__ = "segment_changes"
    __table_args__ = (
        CheckConstraint(
            "from_segment IN ('core', 'rotation', 'multibagger')"
            " AND to_segment IN ('core', 'rotation', 'multibagger') AND from_segment != to_segment",
            name="segments_are_known",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(index=True)
    position_no: Mapped[int]
    changed_on: Mapped[date]
    from_segment: Mapped[str]
    to_segment: Mapped[str]
    reason: Mapped[str] = mapped_column(Text)
    close_micros: Mapped[int]
    from_entry_date: Mapped[date | None]
    from_entry_value_micros: Mapped[int | None]
    from_entry_value_at_change_micros: Mapped[int | None]
    created_at: Mapped[datetime]


class CandidatePass(Base):
    """ynym が「見送った」を選んだ候補（C 部で使う。移行を 2 回起こさないため B 部で表だけ作る）。

    passed_on は見送った日、conditions はそのときの条件の状態の JSON、candidates_as_of は
    候補の一式の基準の取引日。日時は naive UTC。
    """

    __tablename__ = "candidate_passes"
    __table_args__ = (
        UniqueConstraint(
            "ticker", "segment", "passed_on", name="uq_candidate_passes_ticker_segment_passed_on"
        ),
        CheckConstraint(
            "segment IN ('core', 'rotation', 'multibagger')", name="segment_is_known"
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str]
    segment: Mapped[str]
    passed_on: Mapped[date]
    conditions: Mapped[str] = mapped_column(Text)
    candidates_as_of: Mapped[date]
    rules_version: Mapped[str]
    created_at: Mapped[datetime]


class AnalysisPrompt(Base):
    """AI へ渡すプロンプトの保存。

    画面を開いたとき（GET）に本文を組み立てて保存する。同じ鍵の行が既にあれば増やさず使い回す
    （開き直しても行は増えない）。回答はこの行の id に結び付ける。日時は naive UTC。
    prompt_sha256 は、本文・保有の番号・仮説の id から作る鍵（前の形の行では、本文だけの sha256）。

    policy_version 以下は p0006 で足した列で、前の形の行は NULL。
    thesis_id に外部キーは張らない（SQLite は今ある表に外部キーつきの列を後から足せない。仮説は
    銘柄と一緒に消える）。
    """

    __tablename__ = "analysis_prompts"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id",
            "kind",
            "prompt_sha256",
            name="uq_analysis_prompts_instrument_id_kind_prompt_sha256",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.instruments.id",
            name="fk_analysis_prompts_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        index=True,
    )
    symbol: Mapped[str]
    kind: Mapped[str]
    basis_date: Mapped[date]
    prompt_text: Mapped[str] = mapped_column(Text)
    prompt_sha256: Mapped[str]
    facts_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]
    policy_version: Mapped[int | None]
    points_version: Mapped[int | None]
    points_json: Mapped[str | None] = mapped_column(Text)
    match_code: Mapped[str | None]
    # 持っていない銘柄は 0
    position_no: Mapped[int | None]
    segment: Mapped[str | None]
    thesis_id: Mapped[int | None]
    basis_period_end: Mapped[date | None]
    # 比べ（compare）の相手
    counter_symbol: Mapped[str | None]


class AnalysisAnswer(Base):
    """3社の回答の貼り戻し。

    切り出しと照合は、保存時に1回だけ行って列に持つ（表示のたびに解析しない）。
    貼り直しは (prompt_id, ai_service) を上書きする。日時は naive UTC。

    format_version 以下は p0006 で足した列で、前の形の行は NULL。evaluation から conditions までは
    前の形（見立ての 1 語）だけが使う。その evaluation の NULL は「見立てを読み取れなかった」で、
    'unknown'（AI が「不明」と答えた）とは別物。
    """

    __tablename__ = "analysis_answers"
    __table_args__ = (
        CheckConstraint(
            "ai_service IN ('claude', 'chatgpt', 'gemini')",
            name="ai_service_is_known",
        ),
        CheckConstraint(
            "evaluation IS NULL OR evaluation IN "
            "('good', 'steady', 'caution', 'worsened', 'unknown')",
            name="evaluation_is_known",
        ),
        UniqueConstraint(
            "prompt_id",
            "ai_service",
            name="uq_analysis_answers_prompt_id_ai_service",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    prompt_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.analysis_prompts.id",
            name="fk_analysis_answers_analysis_prompts_prompt_id",
            ondelete="CASCADE",
        ),
        index=True,
    )
    ai_service: Mapped[str]
    raw_text: Mapped[str] = mapped_column(Text)
    evaluation: Mapped[str | None]
    summary: Mapped[str | None] = mapped_column(Text)
    pros: Mapped[str | None] = mapped_column(Text)
    cons: Mapped[str | None] = mapped_column(Text)
    conditions: Mapped[str | None] = mapped_column(Text)
    pasted_at: Mapped[datetime]
    # p0006 で足した列。前の形の行は NULL。新しい形の行は上の evaluation〜conditions が NULL
    format_version: Mapped[int | None]
    gist: Mapped[str | None] = mapped_column(Text)
    points_json: Mapped[str | None] = mapped_column(Text)
    counter_view: Mapped[str | None] = mapped_column(Text)
    unknowns: Mapped[str | None] = mapped_column(Text)
    next_facts: Mapped[str | None] = mapped_column(Text)
    check_json: Mapped[str | None] = mapped_column(Text)


class Thesis(Base):
    """multibagger の仮説（作り直し③）。閉じていない行（closed_at が NULL）が今の仮説で、
    (instrument_id, position_no) ごとに 1 行。持っていない銘柄の position_no は 0。日時は naive UTC。

    source_prompt_id に外部キーは張らない（analysis_prompts.thesis_id と同じ扱い。採用した時の内容は
    この行に写して持つので、本文を参照できなくても読める）。
    """

    __tablename__ = "theses"
    __table_args__ = (
        CheckConstraint("source IN ('claude', 'chatgpt', 'gemini')", name="source_is_known"),
        CheckConstraint("position_no >= 0", name="position_no_is_not_negative"),
        CheckConstraint("length(what_grows) BETWEEN 1 AND 600", name="what_grows_length"),
        CheckConstraint(
            "closed_reason IS NULL OR closed_reason IN ('replaced', 'sold', 'carried')",
            name="closed_reason_is_known",
        ),
        CheckConstraint(
            "(closed_at IS NULL) = (closed_reason IS NULL)",
            name="closed_at_and_reason_together",
        ),
        Index(
            "uq_theses_current",
            "instrument_id",
            "position_no",
            unique=True,
            sqlite_where=text("closed_at IS NULL"),
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.instruments.id",
            name="fk_theses_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        index=True,
    )
    symbol: Mapped[str]
    position_no: Mapped[int]
    what_grows: Mapped[str] = mapped_column(Text)
    source: Mapped[str]
    source_prompt_id: Mapped[int | None]
    draft_json: Mapped[str] = mapped_column(Text)
    baseline_json: Mapped[str] = mapped_column(Text)
    basis_period_end: Mapped[date]
    baseline_as_of: Mapped[datetime]
    type_version: Mapped[int]
    type_values_json: Mapped[str] = mapped_column(Text)
    adopted_at: Mapped[datetime]
    closed_at: Mapped[datetime | None]
    closed_reason: Mapped[str | None]


class FilingMemo(Base):
    """公開の書類を読んだメモ（作り直し③）。銘柄に付き、保有には付かない。日時は naive UTC。"""

    __tablename__ = "filing_memos"
    __table_args__ = (
        CheckConstraint("length(memo_text) BETWEEN 1 AND 1000", name="memo_text_length"),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    instrument_id: Mapped[int] = mapped_column(
        ForeignKey(
            "personal.instruments.id",
            name="fk_filing_memos_instruments_instrument_id",
            ondelete="CASCADE",
        ),
        index=True,
    )
    symbol: Mapped[str]
    form: Mapped[str]
    filed: Mapped[date]
    accn: Mapped[str | None]
    question_key: Mapped[str]
    memo_text: Mapped[str] = mapped_column(Text)
    place: Mapped[str | None] = mapped_column(Text)
    use_in_prompt: Mapped[bool]
    created_at: Mapped[datetime]


class AiServiceLink(Base):
    """3社を開くリンクの上書き（4b 設計 B8）。

    行が無い社は既定の URL（`src/ai/services.py` の `AI_SERVICES`）を使う。
    日時は naive UTC。
    """

    __tablename__ = "ai_service_links"
    __table_args__ = (
        CheckConstraint(
            "service IN ('claude', 'chatgpt', 'gemini')",
            name="service_is_known",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    service: Mapped[str] = mapped_column(primary_key=True)
    url: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[datetime]


class AppliedOperation(Base):
    """ブラウザで反映した書き込みの操作の番号（P2 Task 3）。

    別の端末の変更の上に当て直すとき、同じ操作を二重に反映しないための記録。
    PC のサーバーは書かない（ブラウザの Worker だけが書く）。日時は naive UTC。
    ⚠ `PERSONAL_TABLES`（旧 1 ファイル構成から分けるときの personal の 9 表）には入れず、
    `POST_SPLIT_PERSONAL_TABLES`（分けた後の移行で足した表）に入れる。
    """

    __tablename__ = "applied_operations"
    __table_args__ = ({"schema": PERSONAL_SCHEMA},)

    op_id: Mapped[str] = mapped_column(primary_key=True)
    applied_at: Mapped[datetime]
