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


# 個人データ（personal.db）に入る 9 表。株価の 4 表（`src/storage/prices_schema.py` の PRICE_TABLES）は
# prices.db、それ以外の表は市場データ（market.db）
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
POST_SPLIT_PERSONAL_TABLES: frozenset[str] = frozenset({"applied_operations"})

# 同じく、分けた後の移行（p0003 以降）で既存の personal の表に足した列（表 → 列）。
# 分けるときは元に無いので写さず、列の既定値（NULL か、`backfilled` の false）のまま残す。
# 今後 personal の表に列を足したらここに入れる
POST_SPLIT_PERSONAL_COLUMNS: dict[str, frozenset[str]] = {
    "app_settings": frozenset({"twelve_data_api_key"}),
    "rotation_snapshots": frozenset({"backfilled"}),
}

# 旧 1 ファイルの DB には無い、分けた後の移行（m0002）で足した market の表（毎日の決算の取り込みの記録）。
# 今後 market に表を足したらここに入れる
POST_SPLIT_MARKET_TABLES: frozenset[str] = frozenset(
    {"sec_daily_state", "sec_daily_filings", "sec_shares_state"}
)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class AppSettings(Base):
    """運用ルールの保存先。常に1行（id=1）だけを使う。

    金額は最小単位（セント）の整数で保存する。SQLite は DECIMAL を持たず
    float 汚染が起きるため（技術設計書 5章）。Decimal との変換は
    settings_repo.py だけが行う。updated_at は naive UTC。

    上限は戦略ごとに1本ずつ持つ（設計書 5-2）。

    利益保護の閾値3つ（%）と決算接近の営業日数は Rotation R1・R5 の設定
    （rotation 設計 9-4・9-6）。整数のまま持つ（% や営業日数は小数を要らない）。
    """

    __tablename__ = "app_settings"
    __table_args__ = ({"schema": PERSONAL_SCHEMA},)

    id: Mapped[int] = mapped_column(primary_key=True)
    rotation_limit_cents: Mapped[int]
    multibagger_limit_cents: Mapped[int]
    max_holdings: Mapped[int | None]
    protection_ready_pct: Mapped[int]
    protection_active_pct: Mapped[int]
    protection_trailing_pct: Mapped[int]
    earnings_risk_days: Mapped[int]
    updated_at: Mapped[datetime]
    # Twelve Data の API キー（P3 判断 13）。Settings の値には入れず、
    # settings_repo の price_api_key / set_price_api_key だけが読み書きする
    twelve_data_api_key: Mapped[str | None]


class Instrument(Base):
    """登録した銘柄（保有・候補の両方）。ticker は全体で一意。

    quantity / average_cost_cents は保有のみ値を持つ（候補は常に NULL）。
    数量は Decimal 文字列・金額はセント整数（SQLite に float を置かない規約）。
    変換は instruments_repo.py だけが行う。日時は naive UTC。

    strategy はサテライトのときだけ値を持つ。コアは NULL。
    この不変条件は CHECK 制約でも守る。ドメイン側の検証（types.py）は
    アプリ経由の書き込みを守り、この制約は DB を直接触ったときと
    マイグレーションのバグを守る（設計書 5-1）。
    """

    __tablename__ = "instruments"
    __table_args__ = (
        CheckConstraint(
            "(classification = 'core' AND strategy IS NULL)"
            " OR (classification = 'satellite' AND strategy IS NOT NULL)",
            name="strategy_matches_classification",
        ),
        {"schema": PERSONAL_SCHEMA},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    kind: Mapped[str]
    classification: Mapped[str]
    strategy: Mapped[str | None]
    status: Mapped[str]
    quantity: Mapped[str | None]
    average_cost_cents: Mapped[int | None]
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
    # 投資理由・継続条件・見直し条件・売却理由（自由文・任意。4a）。空文字は入れない
    # （リポジトリが NULL に正規化する）。プロンプトにそのまま載る
    thesis: Mapped[str | None] = mapped_column(Text)
    hold_conditions: Mapped[str | None] = mapped_column(Text)
    review_conditions: Mapped[str | None] = mapped_column(Text)
    exit_reasons: Mapped[str | None] = mapped_column(Text)


class Dividend(Base):
    """配当金・分配金の受取明細。SBIの配当CSVから取り込む
    （配当CSV取り込み仕様 3章）。CSVの明細を原文のまま保存し、
    解釈（集計・紐付けの活用）は閲覧側の仕事にする。
    """

    __tablename__ = "dividends"
    __table_args__ = ({"schema": PERSONAL_SCHEMA},)

    id: Mapped[int] = mapped_column(primary_key=True)
    received_on: Mapped[date]
    account: Mapped[str]
    product: Mapped[str]
    name: Mapped[str]
    # 米国株式のみ銘柄名末尾から抽出。instruments との紐付けに使う
    ticker: Mapped[str | None]
    # 数量・受取額は Decimal 文字列（float 汚染防止・既存規約）
    quantity: Mapped[str]
    amount_jpy: Mapped[str]
    # 内容キーの SHA-256。重複取込をDBの制約で防ぐ（仕様 2章）
    dedup_key: Mapped[str] = mapped_column(unique=True)
    source_file: Mapped[str]
    imported_at: Mapped[datetime]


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


class ScreeningRun(Base):
    """スクリーニングの1回ぶんの実行（設計 market 5-8章）。

    ⚠ 日時は naive UTC。
    ⚠ **公開 run は同時に1つだけ**。部分ユニークインデックスで DB に守らせる。
    書きかけの run を画面へ見せないための仕組みなので、アプリ側の約束にしない。
    """

    __tablename__ = "screening_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'validated', 'published', 'failed')",
            name="status_is_known",
        ),
        Index(
            "uq_screening_runs_published",
            "status",
            unique=True,
            sqlite_where=text("status = 'published'"),
            postgresql_where=text("status = 'published'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    as_of: Mapped[datetime]
    status: Mapped[str] = mapped_column(index=True)
    rule_version: Mapped[str]
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    note: Mapped[str] = mapped_column(default="", server_default="")
    # F8: バリュエーション軸が基準にした価格 run（3c-4 の V4）。外部キーは張らない
    # 方針（本ファイル冒頭）に合わせ、id と評価日をそのまま持つだけにする。
    # 価格 run が無い・未完了のときは両方 None（スコア run 自体は止めない）
    price_run_id: Mapped[int | None]
    price_as_of: Mapped[date | None]


class ScreeningScore(Base):
    """1 run・1銘柄・1スコア種別ぶんの結果（設計 scoring 7章）。

    ⚠ `base_exact` は Base Score の**丸め前の値**（7-5章
    「表示は整数、再現と検証は丸め前」）を `"分子/分母"`（分母は正・既約）の
    文字列で持つ。`final` は表示用の整数。
    ⚠ 2026-09-23 まで `base_num` / `base_den`（BigInteger）の2列だった。
    3軸の重み付き和で分母が 64bit を超え、実データで保存が落ちたので文字列にした
    （マイグレーション `7b3e5d91c2a4`）。分母が正・既約であることは
    `screening_scores_repo` が書く前に検査する（SQL では多倍長の gcd を書けない）。
    ⚠ 軸スコアは表示用の整数で持つ。軸の丸め前の値は保持しない
    （再現は run の `rule_version` と `as_of` からの再計算で行う）。
    ⚠ 欠損軸は**カンマ区切りの文字列**で持つ。軸は5つ固定で増えないため、
    正規化した別表を作るより読み書きが単純になる。
    """

    __tablename__ = "screening_scores"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "security_id", "score_kind", name="uq_screening_scores_identity"
        ),
        # ⚠ CHECK の名前は接頭辞を付けずに渡す。`NAMING_CONVENTION` の
        # `ck_%(table_name)s_%(constraint_name)s` がここへ展開するので、
        # 完全形を渡すと `ck_screening_scores_ck_screening_scores_...` になる。
        CheckConstraint(
            "base_exact IS NULL OR base_exact LIKE '%/%'",
            name="base_exact_format",
        ),
        CheckConstraint(
            "final IS NULL OR (final >= 0 AND final <= 100)",
            name="final_range",
        ),
        CheckConstraint(
            "risk_total <= 0 AND risk_total >= -30",
            name="risk_range",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(index=True)
    security_id: Mapped[int] = mapped_column(index=True)
    cik: Mapped[int | None]
    symbol: Mapped[str]
    # ⚠ 銘柄名は run 時点のものをここへ持つ。`securities` と結合すると、
    # 後から社名が変わったとき過去 run の表示が書き換わってしまう。
    name: Mapped[str]
    score_kind: Mapped[str]
    status: Mapped[str]
    final: Mapped[int | None]
    base_exact: Mapped[str | None]
    risk_total: Mapped[int] = mapped_column(default=0, server_default="0")
    growth_score: Mapped[int | None]
    profitability_score: Mapped[int | None]
    soundness_score: Mapped[int | None]
    valuation_score: Mapped[int | None]
    technical_score: Mapped[int | None]
    insufficient_axes: Mapped[str] = mapped_column(default="", server_default="")
    not_acquired_axes: Mapped[str] = mapped_column(default="", server_default="")
    out_of_scope_axes: Mapped[str] = mapped_column(default="", server_default="")
    computed_at: Mapped[datetime]


class ScoreAdoption(Base):
    """Score run が採用した報告値の由来（設計 4-1-5-1章 b・計画 D6/D10）。

    `ScreeningScore` には由来を置けない。一意制約が `(run_id, security_id,
    score_kind)` で指標（`METRIC_SPECS` の9キー）を区別できないうえ、
    1指標あたりの採用値は1件ではない（TTM は四半期4本、各四半期が
    1〜4件の入力を採るため、期間指標1本で最大32件）。だから run・銘柄・
    指標の組ごとに複数行を持てる別表にする。

    列は `AdoptedFact`（`src/scoring/provenance.py`）をそのまま写す
    （`metric` は `AdoptedFact` には無く、`METRIC_SPECS` のキーをここで足す
    所属情報）。変換で情報を落とさないため、`start` も含める
    （`AdoptedFact.start` は残高＝instant のとき None。`AdoptedFact.qtrs`
    は省略可なので nullable にする）。`acceptance` は SEC 受理日時
    （naive UTC）。

    ⚠ **一意制約は張らない。** 自然な一意キーは `(run_id, security_id,
    metric, tag, unit, accn, end, qtrs)` だが、`qtrs` は NULL を取り得て
    SQL の UNIQUE は NULL 同士を重複と見なさない。`qtrs` が NULL の行は
    制約をすり抜けるので「効いているように見えて効かない」制約になる
    （`financial_facts` の一意制約が成立するのは `qtrs` を NOT NULL へ
    上げた後だからで、ここは事情が違う）。重複は `adopted_facts()` が
    生成側で畳み、書き込みは run 単位の delete → insert にする
    （`replace_scores` と同じ形）。

    外部キーは張らない（`models.py` の既存方針）。索引は読み出しの形に
    合わせて `(run_id, security_id)` の複合索引だけを持つ。
    """

    __tablename__ = "score_adoptions"
    __table_args__ = (
        # ⚠ CHECK の名前は接頭辞を付けずに渡す（ScreeningScore と同じ理由。
        # `NAMING_CONVENTION` の `ck_%(table_name)s_%(constraint_name)s` が
        # ここへ展開するので、完全形を渡すと二重になる）。
        # `financial_facts` の qtrs CHECK は NOT NULL 前提なので `BETWEEN`
        # だけで足りるが、こちらは NULL（時点残高の由来）を許すので条件が違う。
        CheckConstraint(
            "qtrs IS NULL OR qtrs BETWEEN 0 AND 4", name="qtrs_range"
        ),
        Index(
            "ix_score_adoptions_run_id_security_id", "run_id", "security_id"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int]
    security_id: Mapped[int]
    metric: Mapped[str]
    tag: Mapped[str]
    unit: Mapped[str]
    accn: Mapped[str]
    start: Mapped[date | None]
    end: Mapped[date]
    qtrs: Mapped[int | None]
    acceptance: Mapped[datetime]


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

    保有を先に確保し、残り枠を候補へ radar_score 降順で配る。溢れた候補は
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

    `splits`（分割調整のみ）と `all`（配当込み）の2系列を別行で持つ。
    `completed` の run は新しい3つだけ残し、それより古い run の行は削除する
    （`prune_price_bars`。1 run ≒ 30万行のため放置しない）。
    """

    __tablename__ = "price_bars"
    __table_args__ = (
        CheckConstraint(
            "adjustment_mode IN ('splits', 'all')",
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
    """乗換戦略の保有ごとの判定履歴（rotation 設計 9-7）。

    1行 = 1銘柄 × 1取引日（評価日）。同じ取引日でもう一度判定したら置き換える
    （前回値の読み出しは評価日がその日より前の行だけ）。`backfilled` は、開かなかった日の判定を
    後から作った行（P3 判断 10・11）。

    金額はセント整数・価格はマイクロ単位の整数（既存規約）。reasons /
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
    average_cost_cents: Mapped[int | None]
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


class AnalysisPrompt(Base):
    """AI へ渡すプロンプトの保存（4b 設計 B1・B2）。

    画面を開いたとき（GET）に本文を組み立てて保存する。同じ本文（sha256 一致）の
    行が既にあれば増やさず使い回す（開き直しても行は増えない）。回答はこの行の
    id に結び付ける。日時は naive UTC。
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


class AnalysisAnswer(Base):
    """3社の回答の貼り戻し（4b 設計 B2・B3）。

    見立て・30秒要約・根拠2種・判断を変える条件は、保存時に1回だけ切り出して
    列に持つ（表示のたびに解析しない）。evaluation の NULL は「見立てを
    読み取れなかった」で、'unknown'（AI が「不明」と答えた）とは別物。
    貼り直しは (prompt_id, ai_service) を上書きする。日時は naive UTC。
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
