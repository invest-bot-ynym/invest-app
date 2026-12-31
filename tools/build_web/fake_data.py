"""配る一式に入れる架空のデータを作る（P1 Task 5）。

- 中身はすべて架空。ticker と値は `docs/design/SAMPLE_DATA.md` のものだけを使い、行数は固定値。
- 本番の `data/private/` には触れない。DB の場所の環境変数（`DATABASE_URL`・`PERSONAL_DB_PATH`・
  `PRICES_DB_PATH`・`INVESTMENT_DASHBOARD_PROD_DB`）は、作業用のフォルダに向けてから `src` を使う（`isolated_env`）。
- `build_fake_market`・`build_fake_personal` は、alembic で head まで上げた DB に行を入れる。
  株価の 4 表は personal・market には無く、`build_fake_prices` が架空の prices.db に入れる。
  日時はすべて固定の値（作り直しても同じバイト列になる）。
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, date, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.analysis.market_figures import MarketFigures
    from src.analysis.thesis_checks import ThesisNumbers
    from tools.build_data.extract import PublicData

REPO = Path(__file__).resolve().parents[2]

FAKE_PASSPHRASE = "架空の合言葉 p1-0001"
FAKE_SCRYPT_N = 2**17
# 封印のヘッダーに入れる値（通し番号 1・固定の保存日時）
FAKE_SAVED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

_ENV_NAMES = ("DATABASE_URL", "PERSONAL_DB_PATH", "PRICES_DB_PATH", "INVESTMENT_DASHBOARD_PROD_DB")
_TS = "2026-12-01 09:00:00"
_RUN_DATE = "2026-12-01"
_PREV_DATE = "2026-11-30"  # 基準の日の前の取引日
# 日足の始まり。端末の取得と同じく、いちばん古い起点（SMPA の買った日 2025-03-14）の前まで届かせる
_BAR_START = date(2025, 3, 7)
_SMPS_ENTRY = date(2026, 8, 4)  # SMPS の買った日（時間切れの日数の起点）
# 銘柄 → （前の取引日の終値, 基準の日の終値, 途中の高値の日と終値）。マイクロドル。判定の行と日足で同じ値を使う
_CLOSES: dict[str, tuple[int, int, tuple[str, int] | None]] = {
    "SMPS": (176_000_000, 171_500_000, ("2026-09-15", 186_000_000)),
    "ACME": (70_000_000, 69_000_000, ("2026-10-05", 80_000_000)),
    "SMPA": (26_900_000, 26_800_000, None),
    "SMPE": (294_900_000, 295_400_000, None),
    "SPY": (600_000_000, 601_000_000, None),
}
# 成績と見直しの合図で比べる ETF（`src.market.signal_inputs.COMPARE_SYMBOL`）の行と終値（値は架空）。
# このファイルと確認用の DB は公開の一式に入り、保有の名前が無いことを試験で見る（tests/test_p5_public_names.py）。
# だから記号と正式名はここに書かず、定数から読む。確認用の DB（`build_check_market`）にはこの行を入れない
_COMPARE_SECURITY = ("Total Market ETF", "NYSE Arca", 1)
_COMPARE_CLOSES = (300_000_000, 300_600_000, None)

# docs/design/SAMPLE_DATA.md の ticker（ACME は架空の銘柄）。id は 1 から並べる
_SECURITIES = (
    ("SMPA", "Sample Pharma Inc.", "NYSE", 0),
    ("SMPE", "Sample Total Market ETF", "NYSE Arca", 1),
    ("SMPS", "Sample Semiconductor Inc.", "NASDAQ", 0),
    ("ACME", "ACME Robotics Inc.", "NASDAQ", 0),
    ("ABBV", "AbbVie Inc.", "NYSE", 0),
    ("AVGO", "Broadcom Inc.", "NASDAQ", 0),
    ("GIS", "General Mills Inc.", "NYSE", 0),
    ("KMB", "Kimberly-Clark Corp.", "NYSE", 0),
    ("KO", "Coca-Cola Co.", "NYSE", 0),
    ("LMT", "Lockheed Martin Corp.", "NYSE", 0),
    ("MO", "Altria Group Inc.", "NYSE", 0),
    ("MSFT", "Microsoft Corp.", "NASDAQ", 0),
    ("PEP", "PepsiCo Inc.", "NASDAQ", 0),
    ("PG", "Procter & Gamble Co.", "NYSE", 0),
    ("SWK", "Stanley Black & Decker Inc.", "NYSE", 0),
    ("TROW", "T. Rowe Price Group Inc.", "NASDAQ", 0),
    ("SMPB", "Sample Bearings Inc.", "NYSE", 0),  # 架空。保有していない候補（候補の一覧は持っている銘柄を除く）
    # 株価の基準にする ETF（本物の公開の core も securities を絞らないので入る。`price_fetch` は SPY が securities に無いと止まる）
    ("SPY", "SPDR S&P 500 ETF Trust", "NYSE Arca", 1),
)
_CIK_BASE = 9_100_000  # 実在しない番号（架空）

@contextmanager
def isolated_env(folder: Path) -> Iterator[None]:
    """DB の場所の環境変数を `folder` の中に向ける（終わったら元に戻す）。本番の `data/private/` に触れないため。"""
    folder.mkdir(parents=True, exist_ok=True)
    saved = {name: os.environ.get(name) for name in _ENV_NAMES}
    market = folder / "market.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{market.as_posix()}"
    os.environ["PERSONAL_DB_PATH"] = str(folder / "personal.db")
    os.environ["PRICES_DB_PATH"] = str(folder / "prices.db")
    os.environ["INVESTMENT_DASHBOARD_PROD_DB"] = str(market)
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _ensure_repo_on_path() -> None:
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))


def expected_heads() -> tuple[str, str]:
    """（market の head, personal の head）。`src.storage.migrate.expected_heads()` と同じ。"""
    _ensure_repo_on_path()
    with tempfile.TemporaryDirectory(prefix="fake-heads-") as folder, isolated_env(Path(folder)):
        from src.storage.migrate import expected_heads as _expected

        return _expected()


def _empty_dbs(market: Path | None, personal: Path | None) -> None:
    """片方（または両方）の DB を、まだ無いパスに alembic で head まで上げて作る。もう片方は捨てる一時の場所に作る。"""
    _ensure_repo_on_path()
    with tempfile.TemporaryDirectory(prefix="fake-db-") as folder, isolated_env(Path(folder)):
        from src.storage.migrate import upgrade_all

        for target in (market, personal):
            if target is not None and target.exists():
                raise FileExistsError(target)
        market_path = market or Path(folder) / "other-market.db"
        personal_path = personal or Path(folder) / "other-personal.db"
        upgrade_all(f"sqlite:///{market_path.as_posix()}", personal_path)


def build_empty_personal(path: Path) -> None:
    """空の personal（head）を `path`（まだ無いパス）に作る。スナップショットの確認用の DB（設計 4-5）。"""
    _empty_dbs(None, path)


def _compact_into(build: Callable[[Path], None], path: Path) -> None:
    """`build` で一時の場所に作った DB を、`VACUUM INTO` で詰め直して `path`（まだ無いパス）に書く。

    マイグレーションが消した表の跡（空きページ）や消した行の残りを、配る DB に持ち込まない。
    同じ入力からは同じバイト列になる（`tools/build_data/allowlist.py` の `_require_no_leftovers` が、空きページが無いことを確かめる）。
    """
    if path.exists():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(prefix="fake-compact-") as folder:
        raw = Path(folder) / "raw.db"
        build(raw)
        conn = sqlite3.connect(raw)
        try:
            conn.execute("VACUUM INTO ?", (str(path),))
        finally:
            conn.close()


def build_check_market(path: Path) -> None:
    """一式に入れる確認用の market（`data/check-market.db`）を作る。`build_fake_market` から比べる ETF を除き、詰め直したもの。"""
    _compact_into(lambda raw: build_fake_market(raw, compare=False), path)


def build_check_personal(path: Path) -> None:
    """一式に入れる確認用の personal（`data/check-personal.db`）を作る。`build_empty_personal` を詰め直したもの。"""
    _compact_into(build_empty_personal, path)


def _insert(conn: sqlite3.Connection, table: str, columns: Sequence[str], rows: Sequence[Sequence[object]]) -> None:
    placeholders = ",".join("?" for _ in columns)
    conn.executemany(
        f'INSERT INTO "{table}" ({",".join(columns)}) VALUES ({placeholders})',
        rows,
    )


def build_fake_market(path: Path, *, compare: bool = True) -> None:
    """市場データ（market.db）に、架空の銘柄と会社の材料を入れる。`path` はまだ無いパス。

    `compare` が False なら、比べる ETF の行を入れない（公開の一式に入る確認用の DB）。
    """
    _empty_dbs(path, None)
    securities = (*_SECURITIES, (_compare_symbol(), *_COMPARE_SECURITY)) if compare else _SECURITIES
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "securities",
            ("id", "symbol", "cik", "name", "exchange", "is_etf", "is_test_issue", "financial_status",
             "eligibility", "reason", "updated_at"),
            [
                (i + 1, symbol, _CIK_BASE + i + 1, name, exchange, is_etf, 0, None, "eligible", None, _TS)
                for i, (symbol, name, exchange, is_etf) in enumerate(securities)
            ],
        )  # fmt: skip
        ids = {symbol: i + 1 for i, (symbol, *_rest) in enumerate(_SECURITIES)}
        _insert_company_data(conn, ids)
        _insert_annual_reports(conn, ids)
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


# 会社の材料（銘柄 → 値）。作り直し② B 部の合図と詳細の画面に出る。比率は小数第 6 位の文字列。値はすべて架空
_MATERIALS_ACCEPTED = "2026-11-04 21:00:00"
_MATERIAL_COLUMNS = (
    "revenue_growth", "gross_profit_growth", "gross_profit_to_assets", "gross_margin", "share_change",
    "asset_profit_gap", "payout_ratio", "fcf_coverage", "dps_ttm", "dps_latest", "dividend_change",
    "dividend_streak_years", "is_loss", "operating_cf_falling", "debt_rising", "dividend_cut",
)  # fmt: skip
_MATERIALS = {
    "SMPS": ("0.120000", "0.150000", "0.320000", "0.550000", "0.010000", "-0.020000", "0.300000", "2.500000",
             "1.200000", "0.300000", "0.000000", 5, 0, 0, 0, "unmet"),
    "ACME": ("0.450000", "0.500000", "0.180000", "0.480000", "0.030000", "-0.050000", None, None,
             None, None, None, None, 1, 0, 1, "unknown"),
    "SMPA": ("0.020000", "0.010000", "0.210000", "0.640000", "0.000000", "-0.010000", "0.880000", "1.100000",
             "1.720000", "0.430000", "0.000000", 12, 0, 0, 0, "unmet"),
    "SMPB": ("0.180000", "0.210000", "0.260000", "0.410000", "-0.010000", "-0.030000", "0.420000", "1.800000",
             "0.960000", "0.240000", "0.000000", 7, 0, 0, 0, "unmet"),
}  # fmt: skip
# 1 つ前の四半期の売上の伸び（仮説の合図に使う）
_PRIOR_GROWTH = {"SMPS": "0.080000", "ACME": "0.400000", "SMPA": "0.010000", "SMPB": "0.070000"}
# 10-K・10-Q の本体（様式・accn の末尾・提出日・期末）。10-Q は材料の基準の提出。ファイル名は架空の形
_REPORT_DOCUMENTS = (
    ("10-K", "26-000003", "2026-02-20", "2025-12-31"),
    ("10-Q", "26-000002", "2026-11-04", "2026-09-30"),
)
# 次の決算の発表日の推定（推定日・使った種類・その種類の最新の提出日）。SMPA は推定できない例
_NEXT_REPORTS = {
    "SMPS": ("2027-02-03", "8-K", "2026-11-04"),
    "ACME": ("2027-02-03", "10-Q", "2026-11-04"),
    "SMPA": (None, None, None),
    "SMPB": ("2027-02-10", "8-K", "2026-11-04"),
}


# 会社の業種（SIC）。架空の会社に付けた番号。保有している銘柄に同じ上 2 桁の組は無い
_SIC = {"SMPA": 2834, "SMPB": 2834, "SMPS": 3674, "ACME": 3569}


# 年度ごとの決算（銘柄 → 項目 → 2022〜2025 年。金額は百万ドル）。値はすべて架空。
# SMPS は稼ぐ力が続く会社（在庫の回転は下がっている）、ACME は赤字から黒字になった借金の多い会社（在庫の値は無い）、
# SMPB は長期負債と費用の利息の値が無く、負債の合計と現金で払った利息で出す会社
_FY_YEARS = (2022, 2023, 2024, 2025)
_FY_TAGS = {
    "revenue": ("Revenues", 4),
    "operating": ("OperatingIncomeLoss", 4),
    "net": ("NetIncomeLoss", 4),
    "cash": ("NetCashProvidedByUsedInOperatingActivities", 4),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment", 4),
    "equity": ("StockholdersEquity", 0),
    "assets": ("Assets", 0),
    "debt": ("LongTermDebtNoncurrent", 0),
    "inventory": ("InventoryNet", 0),
    "interest": ("InterestExpense", 4),
    "interest_paid": ("InterestPaidNet", 4),
}
_FY_FACTS: dict[str, dict[str, tuple[int, ...]]] = {
    "SMPA": {
        "revenue": (8100, 8200, 8350, 8500), "operating": (1900, 1850, 1900, 1950),
        "net": (1400, 1350, 1390, 1420), "cash": (1750, 1700, 1800, 1790), "capex": (300, 310, 300, 320),
        "equity": (9400, 9300, 9200, 9100), "debt": (5200, 5600, 6100, 6400),
        "inventory": (1150, 1190, 1240, 1300), "interest": (190, 215, 250, 270),
    },
    "SMPB": {
        "revenue": (2100, 2400, 2700, 3150), "operating": (420, 510, 600, 730),
        "net": (310, 380, 450, 560), "cash": (390, 450, 560, 640), "capex": (90, 100, 120, 130),
        "equity": (1900, 2150, 2450, 2800), "assets": (3900, 4200, 4600, 5100),
        "inventory": (300, 330, 370, 420), "interest_paid": (35, 38, 40, 41),
    },
    "SMPS": {
        "revenue": (3000, 3300, 3700, 4200), "operating": (900, 1020, 1180, 1390),
        "net": (700, 790, 920, 1080), "cash": (850, 960, 1100, 1310), "capex": (200, 210, 240, 260),
        "equity": (3500, 3800, 4200, 4700), "debt": (1200, 1150, 1100, 1000),
        "inventory": (420, 520, 680, 860), "interest": (45, 44, 42, 38),
    },
    "ACME": {
        "revenue": (210, 330, 520, 760), "operating": (-60, -30, 25, 90),
        "net": (-70, -45, 10, 60), "cash": (-40, -15, 20, 35), "capex": (20, 30, 45, 60),
        "equity": (380, 340, 350, 410), "debt": (300, 380, 460, 540), "interest": (18, 24, 31, 38),
    },
}  # fmt: skip


# 通年の 1 株利益（希薄化後。セント）。値段の高さは、持っている core の銘柄（SMPA）では端末がこの値と日足から計算する
_FY_EPS = {"SMPA": (190, 183, 188, 193)}


def _insert_annual_reports(conn: sqlite3.Connection, ids: Mapping[str, int]) -> None:
    """年度ごとの決算と、その 10-K の記録。"""
    facts, filings = [], []
    for symbol, items in _FY_FACTS.items():
        cik = _CIK_BASE + ids[symbol]
        for index, year in enumerate(_FY_YEARS):
            accn, end = f"{cik:010d}-{(year + 1) % 100:02d}-000003", f"{year}-12-31"
            filings.append(
                (cik, accn, "10-K", f"{year + 1}-02-20", f"{year + 1}-02-20 21:00:00", end, 0, _TS, year, "FY",
                 "1231", "fsds")
            )  # fmt: skip
            facts += [
                (cik, "us-gaap", tag, "USD", end, qtrs, items[name][index] * 1_000_000, 1, accn, _TS)
                for name, (tag, qtrs) in _FY_TAGS.items()
                if name in items
            ]
            if symbol in _FY_EPS:
                cents = _FY_EPS[symbol][index]
                facts.append(
                    (cik, "us-gaap", "EarningsPerShareDiluted", "USD/shares", end, 4, cents, 100, accn, _TS)
                )
    _insert(
        conn,
        "financial_facts",
        ("cik", "taxonomy", "tag", "unit", "end", "qtrs", "val", "scale", "accn", "fetched_at"),
        facts,
    )
    _insert(
        conn,
        "submission_meta",
        ("cik", "accn", "form", "filing_date", "acceptance_datetime", "report_date", "is_amendment",
         "fetched_at", "filing_fy", "filing_fp", "fye", "metadata_source"),
        filings,
    )  # fmt: skip


def _insert_company_data(conn: sqlite3.Connection, ids: Mapping[str, int]) -> None:
    """会社の材料・業種・書類の本体・8-K の一覧（`_MATERIALS` の会社）。公開データの core と facts に切り出される。"""
    _insert(
        conn,
        "sec_company_info",
        ("cik", "sic", "updated_at"),
        [(_CIK_BASE + ids[symbol], sic, _TS) for symbol, sic in _SIC.items()],
    )
    materials, filings, documents = [], [], []
    for symbol, values in _MATERIALS.items():
        cik = _CIK_BASE + ids[symbol]
        reason = "配当の値" if values[-1] == "unknown" else None
        materials.append(
            (cik, "materials-1", f"{cik:010d}-26-000002", "10-Q", "2026-09-30", _MATERIALS_ACCEPTED, *values,
             reason, "2025-11-01", *_NEXT_REPORTS[symbol], _PRIOR_GROWTH[symbol], "fake", _TS)
        )  # fmt: skip
        documents += [
            (cik, form, f"{cik:010d}-{tail}", filed, period_end, f"{symbol.lower()}-{period_end.replace('-', '')}.htm")
            for form, tail, filed, period_end in _REPORT_DOCUMENTS
        ]
        filings.append((cik, f"{cik:010d}-26-000001", "2026-09-10", "8-K", "5.02,9.01"))
        filings.append((cik, f"{cik:010d}-26-000004", "2026-11-04", "8-K", "2.02,9.01"))
    _insert(
        conn,
        "company_materials",
        ("cik", "definition_version", "basis_accn", "basis_form", "basis_period_end", "basis_accepted",
         *_MATERIAL_COLUMNS, "dividend_cut_reason", "filings_8k_from", "next_report_estimate",
         "next_report_source", "last_report_filed", "revenue_growth_prior", "input_signature", "computed_at"),
        materials,
    )  # fmt: skip
    _insert(
        conn, "sec_report_documents", ("cik", "form", "accn", "filed", "period_end", "document"), documents
    )
    _insert(conn, "sec_8k_filings", ("cik", "accn", "filed", "form", "items"), filings)


# ---- 公開データ（置き場①の `data/`）と上書き（置き場③）。P3 判断 16・24 ----

FAKE_PUBLIC_BUILT_AT = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
# 上書きの基準の取引日は、架空の価格 run の基準日（`_RUN_DATE`）と同じ
FAKE_OVERLAY_TRADE_DATE = date.fromisoformat(_RUN_DATE)
FAKE_OVERLAY_FETCHED_AT = datetime(2026, 12, 2, 0, 10, 0)  # 時差なし（UTC）。`candidate_overlay` の約束

# 架空の候補（ticker, 枠, 状態, 並べる値, 条件の結果）。CIK は `_SECURITIES` の並びのもの。
# 持っている銘柄も混ざる（除くのは画面。画面に残るのは SMPB だけ）
_ROTATION_MET = {"quality": "met", "growth": "met", "strength": "met", "not_overextended": "met"}
_MULTIBAGGER_MET = {"fcf": "met", "shares": "met", "gap": "met", "revenue": "met"}
_CANDIDATES: tuple[tuple[str, str, str, int | None, dict[str, str]], ...] = (
    ("SMPB", "rotation", "qualified", 18, _ROTATION_MET),
    ("SMPA", "rotation", "qualified", 12, _ROTATION_MET),
    ("SMPS", "rotation", "overextended", 35, {**_ROTATION_MET, "not_overextended": "unmet"}),
    ("ACME", "rotation", "unknown", None, {**_ROTATION_MET, "growth": "unknown"}),
    ("SMPB", "multibagger", "qualified", 62, _MULTIBAGGER_MET),
    ("ACME", "multibagger", "qualified", 45, _MULTIBAGGER_MET),
    ("SMPS", "multibagger", "unknown", None, {**_MULTIBAGGER_MET, "fcf": "unknown"}),
)

# 架空の株価の位置（ticker → 高値から・安値から〔1 が 1%〕・ふつうの 1 日の値動き〔1 が 0.1%〕）。ACME は株価が無い銘柄の形
_POSITIONS: dict[str, tuple[int, int, int]] = {
    "SMPB": (-4, 85, 21),
    "SMPA": (-7, 34, 14),
    "SMPS": (0, 128, 38),
}


def build_fake_public_data(out: Path) -> PublicData:
    """架空の market から、公開データを `out/data/` に作る（`tools.build_data` と同じ切り出し）。

    `out` はまだ無いパス。中に `data/manifest.json` と `data/<data_id>/core.db.gz`・`facts-NN.db.gz` ができる。
    作った木は切り出しの中で許可リストの検査を通る。
    """
    _ensure_repo_on_path()
    from tools.build_data import extract

    if out.exists():
        raise FileExistsError(out)
    with tempfile.TemporaryDirectory(prefix="fake-public-") as folder:
        market = Path(folder) / "market.db"
        build_fake_market(market)
        return extract.build_public_data(market, out, now=FAKE_PUBLIC_BUILT_AT)


# 値段の高さ（この 3 年のうち、PER が今より低かった日の割合）。SMPA は高い側、SMPB は低い側。値は架空
FAKE_VALUATION = {"SMPA": 82, "SMPB": 34}


def fake_overlay_files(base_data_id: str, *, trade_date: date = FAKE_OVERLAY_TRADE_DATE) -> dict[str, bytes]:
    """置き場③に置く架空の候補の一式 `{"manifest.json": …, "overlay-<16 桁>.json.gz": …}`。

    Actions の `candidates` と同じ道具（`candidate_overlay.build_overlay`・`build_manifest`）で作る。
    `base_data_id` は、一式の元にした公開データの版（`build_fake_public_data` の `data_id`）。
    """
    _ensure_repo_on_path()
    from src.analysis.candidates import PricePosition
    from src.market import candidate_overlay

    ciks = {symbol: _CIK_BASE + i + 1 for i, (symbol, *_rest) in enumerate(_SECURITIES)}
    candidates = candidate_overlay.CandidateSet(
        trade_date=trade_date,
        rows=tuple(
            candidate_overlay.CandidateRow(
                symbol, ciks[symbol], segment, state, rank_value, checks, PricePosition(*_POSITIONS.get(symbol, ()))
            )
            for symbol, segment, state, rank_value, checks in _CANDIDATES
        ),
    )
    valuation = tuple(
        candidate_overlay.ValuationRow(symbol, ciks[symbol], share) for symbol, share in FAKE_VALUATION.items()
    )
    candidates = replace(candidates, market=fake_market_figures(trade_date), valuation=valuation)
    body = candidate_overlay.build_overlay(candidates, base_data_id=base_data_id, fetched_at=FAKE_OVERLAY_FETCHED_AT)
    digest = hashlib.sha256(body).hexdigest()
    manifest = candidate_overlay.OverlayManifest(
        trade_date=trade_date,
        fetched_at=FAKE_OVERLAY_FETCHED_AT,
        base_data_id=base_data_id,
        file=f"overlay-{digest[:16]}.json.gz",
        sha256=digest,
        rows=len(candidates.rows),
    )
    return {
        candidate_overlay.MANIFEST_NAME: candidate_overlay.build_manifest(manifest),
        manifest.file: body,
    }


def fake_market_figures(trade_date: date) -> MarketFigures:
    """架空の市場の数字。いちばん長い値・0・値の無い期間が、画面で 1 度に見える形にする。"""
    from src.analysis.market_figures import (
        SECTOR_SYMBOLS,
        Breadth,
        IndexPosition,
        MarketFigures,
        SectorStrength,
    )

    values = {
        "XLE": (-21, -124, -103), "XLB": (4, -8, 27), "XLI": (12, 31, 46), "XLY": (-3, 0, -15),
        "XLP": (-9, -26, -58), "XLV": (7, 14, -112), "XLF": (-5, 22, 38), "XLK": (18, 47, 126),
        "XLC": (2, 9, None), "XLU": (-14, -35, 5), "XLRE": (6, -17, -41),
    }  # fmt: skip
    return MarketFigures(
        week_date=trade_date - timedelta(days=7),
        index=IndexPosition(now=62, week=48),
        breadth=Breadth(512, above_average=58, above_average_week=51, near_high=44, near_high_week=46),
        sectors=tuple(SectorStrength(symbol, *values[symbol]) for symbol in SECTOR_SYMBOLS),
    )


def fake_guides_files() -> dict[str, bytes]:
    """置き場③に置く架空の合図の説明の数字 `{"guides.json": …}`。数字はどれも架空。"""
    _ensure_repo_on_path()
    from src.market import candidate_overlay
    from src.market.guide_numbers import Guides, GuideTrial, guides_bytes

    def trial(count: int, values: dict[str, int]) -> GuideTrial:
        return GuideTrial("2016-01", "2026-11", count, values, ("survivors_only",))

    guides = Guides(
        rules_version="signals-1",
        trials={
            "T1": trial(400, {"days": 60, "mean_pct": 2, "bad_pct": -11}),
            "T3": trial(400, {"width_pct": 30, "alerts": 900, "recovered": 150, "alerts_per_10_years": 7}),
            "T6": trial(
                400, {"with_mean_pct": 1, "with_bad_pct": -9, "without_mean_pct": 3, "without_bad_pct": -21}
            ),
        },
    )
    return {candidate_overlay.GUIDES_NAME: guides_bytes(guides)}


def fake_followup_files(trade_date: date, *, months: int = 7) -> dict[str, bytes]:
    """置き場③に置く架空の答え合わせの集計 `{"followup-summary.json": …}`。`months` か月前から控えた形。数字はどれも架空。"""
    _ensure_repo_on_path()
    from src.analysis.candidates import CANDIDATES_VERSION
    from src.analysis.followup import (
        GROUPS,
        HORIZONS,
        Entry,
        Move,
        Rule,
        Sale,
        rules_of,
        summarize,
    )
    from src.market.candidate_followup import SUMMARY_NAME, summary_bytes

    entries = []
    for number in range(months * 6):
        day = trade_date - timedelta(days=30 * months - 5 * number)
        age = (trade_date - day).days
        pct = (number * 7) % 23 - 9
        for segment, groups in GROUPS.items():
            for group in groups:
                moves = {
                    days: Move(pct + days // 20, 2, pct + days // 20 > 0, pct + days // 20 > 2)
                    for days in HORIZONS
                    if age > days * 3 // 2
                }
                sales = {
                    rule: Sale(pct, 1, pct > 0, pct > 1, 9 + number % 40)
                    for rule in rules_of(segment)
                    if age > (90 if rule is Rule.NOW else 180)
                }
                entries.append(
                    Entry(segment, group, f"F{number}", 1, day, 1, CANDIDATES_VERSION, moves=moves, sales=sales)
                )
    summary = summarize(entries, rules_version=CANDIDATES_VERSION, trade_date=trade_date)
    return {SUMMARY_NAME: summary_bytes(summary)}


# 架空の株価で日足を持つ銘柄（id は `_SECURITIES` の並びの id。SPY は並びの最後）。
# 並びは端末の取得の対象（`price_fetch.browser_targets`）と同じ（rotation → multibagger → core → SPY）。
# 比べる ETF は、この後ろ（id は `_SECURITIES` の次）に `build_fake_prices` が足す
_PRICE_SYMBOLS = (("SMPS", 3), ("ACME", 4), ("SMPA", 1), ("SMPE", 2), ("SPY", len(_SECURITIES)))


def _compare_symbol() -> str:
    """比べる ETF の記号。"""
    _ensure_repo_on_path()
    from src.market.signal_inputs import COMPARE_SYMBOL

    return COMPARE_SYMBOL


def _fake_close(symbol: str, i: int, day: str, count: int) -> int:
    """`i` 本目（古い順。0 が `_BAR_START`）の終値（マイクロドル）。最後の 2 本と高値の日は `_CLOSES` の値にする。"""
    before, latest, peak = _CLOSES.get(symbol, _COMPARE_CLOSES)
    if day == _RUN_DATE:
        return latest
    if day == _PREV_DATE:
        return before
    if peak is not None and day == peak[0]:
        return peak[1]
    if i < 0:  # 値段の高さのために長く取った古い足。過去へさかのぼるほど高い
        return _fake_close(symbol, 0, "", count) + min(-i, 300) * (before // 500)
    # 前の取引日の値へ緩やかに近づく架空の値動き（1 本で 0.1% ずつと、±0.5% の揺れ）
    return before - (count - 2 - i) * (before // 1000) + ((i * 37) % 11 - 5) * (before // 1000)


def build_fake_prices(path: Path) -> None:
    """株価の DB（prices.db）に、架空の完了した価格 run 1 つと、保有 4 つと SPY・比べる ETF の日足を入れる。`path` はまだ無いパス。

    日足は `_BAR_START` から基準の日までの取引日 × 調整の種類（保有は `splits`・`none`、core は `all` も。
    SPY は `splits`。比べる ETF は `splits` と、core を持っているので成績に使う `all`）。
    core の個別株の `splits`・`none` は、端末の取得と同じく `VALUATION_OUTPUTSIZE` 本（値段の高さに使う）。
    表は `ensure_prices_schema` で作る（本物と同じ形）。日時はすべて固定の値。
    """
    _ensure_repo_on_path()
    if path.exists():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(prefix="fake-prices-") as folder, isolated_env(Path(folder)):
        from src.storage.engine import build_engine
        from src.storage.prices_schema import ensure_prices_schema

        # market と personal は使わない（空のまま捨てる一時の場所に向ける）。表を作るのは prices だけ
        engine = build_engine(
            f"sqlite:///{(Path(folder) / 'unused-market.db').as_posix()}",
            personal_path=Path(folder) / "unused-personal.db",
            prices_path=path,
        )
        try:
            ensure_prices_schema(engine)
        finally:
            engine.dispose()
    from src.market import us_market_calendar
    from src.market.price_fetch import (
        VALUATION_MODES,
        VALUATION_OUTPUTSIZE,
        targets_json,
    )
    from src.market.price_selection import SelectionItem

    # core は配当込みの足も取る（値は架空なので、分割だけ調整した足と同じにする）
    core = {row[1] for row in _INSTRUMENTS if row[4] == "core" and row[5] == "holding"}
    valued = {row[1] for row in _INSTRUMENTS if row[1] in core and row[3] == "stock"}

    compare = _compare_symbol()
    benchmarks: dict[str, tuple[str, ...]] = {"SPY": ("splits",), compare: ("splits", "all")}

    def modes(symbol: str) -> tuple[str, ...]:
        if symbol in benchmarks:
            return benchmarks[symbol]
        return ("splits", "none", "all") if symbol in core else ("splits", "none")

    items = tuple(
        SelectionItem(
            symbol=symbol,
            security_id=security_id,
            basis="benchmark" if symbol in benchmarks else "holding",
            rank=rank,
            status="selected",
            reason="",
            modes=modes(symbol),
        )
        for rank, (symbol, security_id) in enumerate(
            (*_PRICE_SYMBOLS, (compare, len(_SECURITIES) + 1)), start=1
        )
    )
    series = [(item, mode) for item in items for mode in item.modes]
    all_days = [
        day.isoformat()
        for day in us_market_calendar.trading_days(
            _BAR_START - timedelta(days=VALUATION_OUTPUTSIZE * 2), date.fromisoformat(_RUN_DATE)
        )
    ]
    days = [day for day in all_days if day >= _BAR_START.isoformat()]
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "price_fetch_runs",
            ("id", "as_of_date", "screening_run_id", "status", "started_at", "finished_at", "note",
             "targets_json", "outputsize"),
            [(1, _RUN_DATE, 1, "completed", _TS, _TS, "", targets_json(items), len(days))],
        )  # fmt: skip
        _insert(
            conn,
            "price_selections",
            ("price_run_id", "security_id", "symbol", "basis", "rank", "radar_score", "status", "reason"),
            [
                (1, i.security_id, i.symbol, i.basis, i.rank, None, i.status, i.reason)
                for i in items
            ],
        )  # fmt: skip
        bars = []
        for item, mode in series:
            is_long = item.symbol in valued and mode in VALUATION_MODES
            size = VALUATION_OUTPUTSIZE if is_long else len(days)
            for i, day in enumerate(all_days[-size:], start=len(days) - size):
                close = _fake_close(item.symbol, i, day, len(days))
                bars.append(
                    (1, item.security_id, mode, day, close - 300_000, close + 900_000, close - 900_000, close,
                     max(1_000_000 + i * 1_000, 0), "twelve_data")
                )  # fmt: skip
        _insert(
            conn,
            "price_bars",
            ("price_run_id", "security_id", "adjustment_mode", "bar_date", "open_micros", "high_micros",
             "low_micros", "close_micros", "volume", "source"),
            bars,
        )  # fmt: skip
        _insert(
            conn,
            "price_api_calls",
            ("price_run_id", "called_at", "symbol", "adjustment_mode", "credits", "outcome", "detail"),
            [(1, _TS, item.symbol, mode, 1, "ok", "") for item, mode in series],
        )
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


_THESIS = {
    "SMPA": ("配当を長く受け取れる体力があるか確かめる（架空）。", "配当性向が高すぎない。", "減配の発表があった。"),
    "SMPE": ("市場全体に広く分散する土台（架空）。", "経費率が低いまま。", "運用方針が変わった。"),
    "SMPS": ("決算ごとに需要の回復を確かめる（架空）。", "売上の回復が続いている。", "在庫が積み上がった。"),
    "ACME": ("事業の成長そのものを根拠にする（架空）。", "売上の伸びが続いている。", "成長が止まった。"),
    "KO": ("安定した配当の候補（架空）。", "配当の継続。", "利益率の低下。"),
    "AVGO": ("成長と収益性の両方を見たい候補（架空）。", "売上の伸びが続く。", "利益率が崩れた。"),
}
# （id, ticker, 名前, 種類, 枠, 状態, 売買の番号, 判定の回, 買った日, 1 株の買値〔マイクロドル〕, 買値の出どころ）。
# 一度も持っていない候補は番号と回が 0。KO は一度持って全部売った（番号と回は 1 のまま）。候補の買った日・買値は None。
# ACME は rotation から multibagger へ付け替えた（回は 2。起点は `_SEGMENT_ENTRY`）
_INSTRUMENTS = (
    (1, "SMPA", "サンプル製薬", "stock", "core", "holding", 1, 1, "2025-03-14", 28_500_000, "fill"),
    (2, "SMPE", "サンプル全米株式ETF", "etf", "core", "holding", 1, 1, None, 268_000_000, "legacy_average"),
    (3, "SMPS", "サンプル半導体", "stock", "rotation", "holding", 1, 1, "2026-08-04", 182_300_000, "fill"),
    (4, "ACME", "アクメ・ロボティクス（架空銘柄）", "stock", "multibagger", "holding", 1, 2, "2026-02-20",
     45_000_000, "fill"),
    (5, "KO", "コカ・コーラ", "stock", "core", "candidate", 1, 1, None, None, None),
    (6, "AVGO", "ブロードコム", "stock", "multibagger", "candidate", 0, 0, None, None, None),
)  # fmt: skip
# 枠を付け替えた保有の起点（ticker → 枠に入った日, その日の終値〔マイクロドル〕）
_SEGMENT_ENTRY = {"ACME": ("2026-05-20", 58_000_000)}
# 仮説（作り直し③）を採った日時。判定の行の仮説の 2 種別に入る印（`thesis_at`）もこの日時
_THESIS_ADOPTED_AT = "2026-11-20 09:00:00"
# 資料メモ（銘柄の id, ticker, 様式, 提出日, accn の末尾, 問いの鍵, 本文, 場所, 本文に入れるか）。
# 買値と買った日に当たる数字を書かない（当たると本文が作れない）
_FILING_MEMOS = (
    (4, "ACME", "10-K", "2026-02-20", "26-000003", "growth_sources",
     "会社は、工場の自動化向けの保守契約が伸びる源だと説明しています（架空の資料メモ）。", "事業の説明（架空）", 1),
    (4, "ACME", "10-Q", "2026-11-04", "26-000002", "margin_reason",
     "会社は、部品の値上がりで粗利益率が動いたと説明しています（架空の資料メモ）。", None, 0),
)  # fmt: skip
# 前の形（見立ての 1 語）の本文と回答。検証記録で読むだけの行。今の形の行は `fake_readings` が作る
_OLD_FORM_PROMPT_ID = 6
_OLD_FORM_PROMPT = (_OLD_FORM_PROMPT_ID, 1, "SMPA", "regular", "2026-09-20")
_OLD_FORM_ANSWER = (_OLD_FORM_PROMPT_ID, "claude", "caution", "配当性向が高い点に注意（架空）。")


def _text(label: str) -> str:
    return f"{label}（架空の文章）。"


def _json(value: Mapping[str, object]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _thesis_numbers(symbol: str) -> ThesisNumbers:
    """仮説の基準の値（`thesis_checks.ThesisNumbers`）。今の会社の材料と同じ値なので、決算はまだ 0 個。"""
    _ensure_repo_on_path()
    from src.analysis.thesis_checks import ThesisNumbers

    values = dict(zip(_MATERIAL_COLUMNS, _MATERIALS[symbol], strict=True))
    return ThesisNumbers(
        (Fraction(_PRIOR_GROWTH[symbol]), Fraction(str(values["revenue_growth"]))),
        Fraction(str(values["gross_margin"])),
        Fraction(str(values["share_change"])),
    )


def thesis_row(instrument_id: int, symbol: str, position_no: int) -> dict[str, object]:
    """`theses` の 1 行（今の仮説）。基準の決算期は材料の基準と同じ（「次の決算を待っています」の状態）。

    架空の個人データと、e2e の下ごしらえ（`tests/web/vault_helpers.thesis_sql`）で使う。
    """
    _ensure_repo_on_path()
    from src.analysis.thesis_checks import (
        TYPE_VERSION,
        ThesisType,
        numbers_to_json,
        type_to_json,
    )

    numbers = _thesis_numbers(symbol)
    cik = _CIK_BASE + 1 + [name for name, *_rest in _SECURITIES].index(symbol)
    what_grows = "工場の自動化向けの保守サービス（架空）。"
    draft = {
        "what_grows": what_grows,
        "basis": "保守契約を結ぶ工場が増えています（架空）。",
        "in_numbers": "売上の伸びに表れます（架空）。",
        "unknowns": "契約が続く割合は資料にありません（架空）。",
        "break_events": "主な客が契約をやめることです（架空）。",
    }
    return {
        "instrument_id": instrument_id,
        "symbol": symbol,
        "position_no": position_no,
        "what_grows": what_grows,
        "source": "claude",
        "source_prompt_id": None,
        "draft_json": json.dumps({"draft": draft, "raw_text": "架空の下書きの回答です。"}, ensure_ascii=False),
        "baseline_json": _json({**json.loads(numbers_to_json(numbers)), "basis_accn": f"{cik:010d}-26-000002"}),
        "basis_period_end": "2026-09-30",
        "baseline_as_of": _THESIS_ADOPTED_AT,
        "type_version": TYPE_VERSION,
        "type_values_json": type_to_json(ThesisType()),
        "adopted_at": _THESIS_ADOPTED_AT,
    }


def _insert_thesis_and_memos(conn: sqlite3.Connection) -> None:
    """multibagger の保有 ACME の仮説と、資料メモ 2 件（1 件は本文に入れない）。"""
    row = thesis_row(4, "ACME", 1)
    _insert(conn, "theses", tuple(row), [tuple(row.values())])
    _insert(
        conn,
        "filing_memos",
        ("instrument_id", "symbol", "form", "filed", "accn", "question_key", "memo_text", "place", "use_in_prompt",
         "created_at"),
        [
            (ident, symbol, form, filed, f"{_CIK_BASE + ident:010d}-{tail}", key, text, place, use, _TS)
            for ident, symbol, form, filed, tail, key, text, place, use in _FILING_MEMOS
        ],
    )  # fmt: skip


def _insert_positions(conn: sqlite3.Connection) -> None:
    """保有 4 つの判定の行（前の取引日と基準の日）、合図の記録、KO の売った記録、ACME の付け替えの記録。

    行の中身は `signal_run` が作る形（種別ごとの state・missing・evidence）。判定の関数をそのまま呼んで作る。
    """
    from src.analysis import signals
    from src.analysis.thesis_checks import ThesisType
    from src.domain.types import DEFAULT_SETTINGS as settings
    from src.market import us_market_calendar

    # ACME の仮説の 2 種別は、基準と同じ決算しか無いので待ちの状態（`signal_run` と同じ関数と印）
    baseline = _thesis_numbers("ACME")
    thesis_mark = {"thesis_at": datetime.fromisoformat(_THESIS_ADOPTED_AT).isoformat()}
    waiting = {
        kind: signals.Evaluation(e.state, e.missing, {**e.evidence, **thesis_mark})
        for kind, e in (
            (signals.SignalKind.THESIS_BROKEN,
             signals.thesis_broken(baseline, baseline, reports=0, values=ThesisType())),
            (signals.SignalKind.THESIS_STALLED,
             signals.thesis_stalled(baseline, baseline, reports=0, values=ThesisType())),
        )
    }  # fmt: skip

    def money(micros: int) -> Fraction:
        return Fraction(micros, 1_000_000)

    # ticker → （id, 回, 枠, 起点の値, 高値, 高値の日）
    holdings = {
        "SMPS": (3, 1, "rotation", 182_300_000, 186_000_000, "2026-09-15"),
        "ACME": (4, 2, "multibagger", 58_000_000, 80_000_000, "2026-10-05"),
        "SMPA": (1, 1, "core", 28_500_000, 28_500_000, "2025-03-14"),
        "SMPE": (2, 1, "core", 268_000_000, None, None),
    }
    # rotation の時間切れ（`rotation_timeout_days` 本目の取引日に出て、「持ち続ける」と判断した）
    timeout_days = us_market_calendar.trading_days(_SMPS_ENTRY, date.fromisoformat(_RUN_DATE))
    timed_out_on = timeout_days[settings.rotation_timeout_days - 1].isoformat()

    rows = []
    for day, close_index in ((_PREV_DATE, 0), (_RUN_DATE, 1)):
        for ticker, (ident, run_no, segment, entry, high, high_date) in holdings.items():
            close_micros = _CLOSES[ticker][close_index]
            close = money(close_micros)
            judged: dict[str, signals.Evaluation] = {}
            materials_accepted = None
            if ticker == "SMPS":
                held = len(us_market_calendar.trading_days(_SMPS_ENTRY, date.fromisoformat(day)))
                judged = {
                    signals.SignalKind.STOP: signals.stop_line(close, money(entry), pct=settings.rotation_stop_pct),
                    signals.SignalKind.TRAIL: signals.trail_line(close, money(high), pct=settings.rotation_trail_pct),
                    signals.SignalKind.TIMEOUT: signals.timeout(held, limit=settings.rotation_timeout_days),
                }
            elif ticker == "ACME":
                materials_accepted = _MATERIALS_ACCEPTED
                values = dict(zip(_MATERIAL_COLUMNS, _MATERIALS[ticker], strict=True))
                judged = {
                    signals.SignalKind.DRAWDOWN: signals.drawdown(
                        close, money(high), pct=settings.multibagger_drawdown_pct
                    ),
                    signals.SignalKind.GROWTH_WORSE: signals.growth_worse(
                        Fraction(str(values["asset_profit_gap"])),
                        Fraction(str(values["share_change"])),
                        share_pct=settings.multibagger_share_increase_pct,
                    ),
                    signals.SignalKind("multibagger_vti_lag"): signals.vti_lag(
                        [], times=settings.multibagger_vti_lag_years
                    ),
                    **waiting,
                }
            elif ticker == "SMPA":
                materials_accepted = _MATERIALS_ACCEPTED
                judged = {signals.SignalKind.DIVIDEND_CUT: signals.dividend_cut_signal("unmet", "")}
            body = {
                str(kind): {"state": str(e.state), "missing": e.missing, "evidence": dict(e.evidence)}
                for kind, e in judged.items()
            }
            rows.append(
                (ident, 1, run_no, day, segment, close_micros, entry, high, high_date, _json(body),
                 signals.RULES_VERSION, "as_of", materials_accepted, 0, f"{day} 23:00:00")
            )  # fmt: skip
    _insert(
        conn,
        "daily_evaluations",
        ("instrument_id", "position_no", "run_no", "trade_date", "segment", "close_micros", "entry_value_micros",
         "high_micros", "high_date", "signals", "rules_version", "settings_source", "materials_accepted",
         "backfilled", "created_at"),
        rows,
    )  # fmt: skip

    stop = signals.stop_line(
        money(_CLOSES["SMPS"][1]), money(182_300_000), pct=settings.rotation_stop_pct
    )
    timed_out = signals.timeout(settings.rotation_timeout_days, limit=settings.rotation_timeout_days)
    drop = signals.drawdown(money(48_000_000), money(72_000_000), pct=settings.multibagger_drawdown_pct)
    # （id, 回, 種別, 発生日, 設定値, 根拠, 終わった日, 判断, 判断の日時, 判断のときの下げ幅）
    events = (
        (3, 1, signals.SignalKind.STOP, _RUN_DATE, {"rotation_stop_pct": settings.rotation_stop_pct},
         stop.evidence, None, None, None, None),
        (3, 1, signals.SignalKind.TIMEOUT, timed_out_on,
         {"rotation_timeout_days": settings.rotation_timeout_days}, timed_out.evidence, None, "keep",
         f"{timed_out_on} 23:00:00", None),
        (4, 2, signals.SignalKind.DRAWDOWN, "2026-08-10",
         {"multibagger_drawdown_pct": settings.multibagger_drawdown_pct}, drop.evidence, "2026-10-05", "keep",
         "2026-08-11 23:00:00", "-0.333333"),
    )  # fmt: skip
    _insert(
        conn,
        "signal_events",
        ("instrument_id", "position_no", "run_no", "kind", "occurred_on", "found_on", "evaluated_on", "stage",
         "rules_version", "settings", "basis_key", "evidence", "resolved_on", "decision", "decided_at",
         "decision_level", "created_at"),
        [
            (ident, 1, run_no, str(kind), day, day, day, 1, signals.RULES_VERSION, _json(used), "",
             _json(evidence), resolved, decision, decided_at, level, f"{day} 23:00:00")
            for ident, run_no, kind, day, used, evidence, resolved, decision, decided_at, level in events
        ],
    )  # fmt: skip
    _insert(
        conn,
        "closed_trades",
        ("ticker", "name", "kind", "segment", "position_no", "entry_date", "entry_price_micros",
         "entry_price_source", "entry_value_at_exit_micros", "exit_date", "exit_price_micros",
         "exit_price_source", "closed_at"),
        [("KO", "コカ・コーラ", "stock", "core", 1, "2026-05-11", 60_000_000, "fill", 60_000_000, "2026-09-10",
          66_000_000, "fill", "2026-09-10 23:00:00")],
    )  # fmt: skip
    _insert(
        conn,
        "segment_changes",
        ("ticker", "position_no", "changed_on", "from_segment", "to_segment", "reason", "close_micros",
         "from_entry_date", "from_entry_value_micros", "from_entry_value_at_change_micros", "created_at"),
        [("ACME", 1, _SEGMENT_ENTRY["ACME"][0], "rotation", "multibagger", "架空の理由（長く持つ）",
          _SEGMENT_ENTRY["ACME"][1], "2026-02-20", 45_000_000, 45_000_000, "2026-05-20 23:00:00")],
    )  # fmt: skip


def build_fake_personal(path: Path) -> None:
    """個人データ（personal.db）に、ホーム・保有・設定・履歴の画面に出る架空の行を入れる。`path` はまだ無いパス。"""
    _empty_dbs(None, path)
    # _empty_dbs がリポジトリを import できるようにした後で読む
    from src.domain.types import DEFAULT_SETTINGS
    from tools.build_web.fake_readings import reading_rows

    settings = asdict(DEFAULT_SETTINGS)
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "instruments",
            ("id", "ticker", "name", "kind", "segment", "status", "position_no", "run_no", "entry_date",
             "entry_price_micros", "entry_price_source", "created_at", "updated_at", "thesis", "hold_conditions",
             "review_conditions", "exit_reasons", "segment_entry_date", "segment_entry_value_micros"),
            [
                (*row, _TS, _TS, _THESIS[row[1]][0], _THESIS[row[1]][1], _THESIS[row[1]][2], None,
                 *_SEGMENT_ENTRY.get(row[1], (None, None)))
                for row in _INSTRUMENTS
            ],
        )  # fmt: skip
        _insert_positions(conn)
        _insert_thesis_and_memos(conn)
        _insert(
            conn,
            "app_settings",
            ("id", *settings, "updated_at"),
            [(1, *settings.values(), _TS)],
        )  # fmt: skip
        # 株価の 4 表は personal には無い（prices.db。`build_fake_prices`）。判定履歴は銘柄と取引日で 1 件
        # （価格 run の番号の列は無い。p0003）
        evidence = {
            "start_date": "2026-08-04",
            "weeks_since_start": 17,
            "gain_from_start": "0.100000",
            "overheat": "0.050000",
            "stop": {"pct_from_close": "-0.100000"},
            "materials": {},
            "trend_missing": False,
        }
        _insert(
            conn,
            "rotation_snapshots",
            ("instrument_id", "symbol", "evaluation_date", "entry_price_micros", "close_micros",
             "definition_version", "protection_stage", "protection_stage_max", "trend_stage", "trend_health",
             "stop_price_micros", "stop_basis", "event_risk", "earnings_date", "state", "reasons",
             "unevaluated", "evidence", "created_at"),
            [
                (3, "SMPS", _RUN_DATE, 182_300_000, 198_200_000, "rotation-mvp-1", "NORMAL", "NORMAL", None, None,
                 None, None, None, "2027-01-27", "hold_condition_kept", "[]", "[]",
                 json.dumps(evidence, sort_keys=True), _TS)
            ],
        )  # fmt: skip
        _insert(
            conn,
            "earnings_dates",
            ("instrument_id", "earnings_date", "entered_at"),
            [(3, "2027-01-27", _TS)],
        )
        prompt_rows, answer_rows = reading_rows()
        for table, rows in (("analysis_prompts", prompt_rows), ("analysis_answers", answer_rows)):
            _insert(conn, table, tuple(rows[0]), [tuple(row.values()) for row in rows])
        _insert(
            conn,
            "analysis_prompts",
            ("id", "instrument_id", "symbol", "kind", "basis_date", "prompt_text", "prompt_sha256",
             "facts_json", "created_at"),
            [(*_OLD_FORM_PROMPT, _text("SMPA の前の形のプロンプト"), f"{_OLD_FORM_PROMPT_ID:064x}", "{}", _TS)],
        )  # fmt: skip
        _insert(
            conn,
            "analysis_answers",
            ("prompt_id", "ai_service", "evaluation", "summary", "raw_text", "pros", "cons", "conditions",
             "pasted_at"),
            [(*_OLD_FORM_ANSWER, _text("claude の前の形の回答"), _text("良い点"), _text("注意点"),
              _text("判断を変える条件"), _TS)],
        )  # fmt: skip
        _insert(
            conn,
            "rule_changes",
            ("occurred_at", "instrument_id", "symbol", "field", "old_value", "new_value", "reason"),
            [(_TS, None, None, "protection_ready_pct", "5", "10", "架空の理由（上限の見直し）")],
        )
        conn.commit()
        conn.execute("VACUUM")
    finally:
        conn.close()


# ---- 置き場②（P2）に置く、分けて封じたファイル一式 ----

_VAULT_MAIN_PATH = "vault/main.enc"
_VAULT_ARCHIVE_PREFIX = "vault/archive/"
# 先月以前の行（固定の日時）。今日が 2026-12 以降なら、これらがチャンクになる（`tests/test_worker_entry_p2.py` と同じ形）
_OLD_PROMPTS = (
    (4, 3, "SMPS", "regular", "2026-10-04", _text("SMPS の 10 月のプロンプト"), f"{4:064x}", "{}", "2026-10-05 08:00:00"),
    (5, 1, "SMPA", "regular", "2026-11-09", _text("SMPA の 11 月のプロンプト"), f"{5:064x}", "{}", "2026-11-10 08:00:00"),
)
_OLD_ANSWERS = (
    (100, 4, "claude", _text("claude の 10 月の回答"), "good", "10 月の要約（架空）。", "良い点", "注意点", "条件",
     "2026-10-05 09:00:00"),
    (102, 5, "chatgpt", _text("chatgpt の 11 月の回答"), "steady", "11 月の要約（架空）。", "良い点", "注意点", "条件",
     "2026-11-11 09:00:00"),
)  # fmt: skip


def build_vault_personal(path: Path) -> None:
    """置き場②に置く個人データの DB。`build_fake_personal` に、先月以前の回答（月ごとのチャンクになる行）を足す。

    ブラウザの e2e で PC のサーバーの画面と比べるときは、PC 側もこの DB を使う（置き場の中身と同じにするため）。
    """
    build_fake_personal(path)
    conn = sqlite3.connect(path)
    try:
        _insert(
            conn,
            "analysis_prompts",
            ("id", "instrument_id", "symbol", "kind", "basis_date", "prompt_text", "prompt_sha256", "facts_json",
             "created_at"),
            _OLD_PROMPTS,
        )  # fmt: skip
        _insert(
            conn,
            "analysis_answers",
            ("id", "prompt_id", "ai_service", "raw_text", "evaluation", "summary", "pros", "cons", "conditions",
             "pasted_at"),
            _OLD_ANSWERS,
        )  # fmt: skip
        conn.commit()
    finally:
        conn.close()


def fake_vault_files(*, passphrase: str = FAKE_PASSPHRASE, today: date) -> dict[str, bytes]:
    """架空の個人データを分けて封じた、置き場②のファイル一式 `{"vault/main.enc": …, "vault/archive/<表>/<YYYY-MM>.enc": …}`。

    PC の道具（`tools/personal_vault.py` の `_seal_all`）と同じ規則: `split_personal` で分け、kdf は
    `DEFAULT_KDF`・通し番号 1・前のハッシュは 0 埋め・新しい salt で、main の目録にチャンクの暗号文の sha256 を入れる。
    違いは、`today` を引数で受けること（`_seal_all` は今の日付）と、保存日時を `FAKE_SAVED_AT` に固定すること。
    今月より前の行がチャンクになる（先月以前の行を `build_vault_personal` が足す）ので、`today` が 2026-12-01 以降なら
    チャンクが 1 つ以上できる。scrypt が遅い（1 回 約 1 秒）ので、使う側は 1 度作って使い回してよい。
    """
    _ensure_repo_on_path()
    from src.storage import vault_split, vault_v2

    with tempfile.TemporaryDirectory(prefix="fake-vault-") as folder:
        plain = Path(folder) / "personal.db"
        build_vault_personal(plain)
        split = vault_split.split_personal(plain.read_bytes(), today=today)
    kdf = vault_v2.DEFAULT_KDF
    salt = vault_v2.new_salt()
    key = vault_v2.subkey(vault_v2.derive_root(passphrase, salt, kdf), "personal")
    chunks = {
        path: vault_v2.seal_chunk(data, key=key, kdf=kdf, salt=salt) for path, data in split.chunks.items()
    }
    manifest = vault_v2.Manifest(chunks={path: vault_v2.cipher_hash(blob).hex() for path, blob in chunks.items()})
    header = vault_v2.MainHeader(kdf=kdf, salt=salt, seq=1, saved_at=FAKE_SAVED_AT, prev_hash=bytes(32))
    files = dict(chunks)
    files[_VAULT_MAIN_PATH] = vault_v2.seal_main(split.main_db, manifest, key=key, header=header)
    return files


def open_vault_files(files: Mapping[str, bytes], passphrase: str = FAKE_PASSPHRASE) -> bytes:
    """置き場②のファイル一式を開き、目録と照らして、戻した personal の DB のバイト列を返す。

    見るのは `vault/main.enc` と `vault/archive/` の下だけ（`README.md` など、ほかのパスは無視する）。
    合言葉が違えば `VaultError`、目録とチャンクが合わなければ `ValueError`。
    """
    _ensure_repo_on_path()
    from src.storage import vault_split, vault_v2

    main_blob = files.get(_VAULT_MAIN_PATH)
    if main_blob is None:
        raise ValueError(f"{_VAULT_MAIN_PATH} がありません")
    peeked = vault_v2.peek_header(main_blob)
    key = vault_v2.subkey(vault_v2.derive_root(passphrase, peeked.salt, peeked.kdf), "personal")
    _header, manifest, main_db = vault_v2.open_main(main_blob, key=key)
    archive = {path: blob for path, blob in files.items() if path.startswith(_VAULT_ARCHIVE_PREFIX)}
    if set(manifest.chunks) != set(archive):
        raise ValueError("main の目録とチャンクのファイルが一致しません")
    plains: dict[str, bytes] = {}
    for path, blob in archive.items():
        if vault_v2.cipher_hash(blob).hex() != manifest.chunks[path]:
            raise ValueError(f"チャンクの内容が目録と違います: {path}")
        plains[path] = vault_v2.open_chunk(blob, key=key)
    return vault_split.join_personal(main_db, plains)


def seal_personal(plain: Path, out: Path) -> None:
    """personal.db を `vault.seal` で `FAKE_PASSPHRASE`・n=`FAKE_SCRYPT_N` で封じて `out`（まだ無いパス）に書く。"""
    _ensure_repo_on_path()
    from src.storage import vault

    if out.exists():
        raise FileExistsError(out)
    salt = vault.new_salt()
    key = vault.derive_key(FAKE_PASSPHRASE, salt, n=FAKE_SCRYPT_N)
    header = vault.VaultHeader(counter=1, saved_at=FAKE_SAVED_AT)
    out.write_bytes(vault.seal(plain.read_bytes(), key=key, salt=salt, header=header))
