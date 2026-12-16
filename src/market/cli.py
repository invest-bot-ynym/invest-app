"""取り込みバッチの入口。

    python -m src.market.cli universe
    python -m src.market.cli scores
    python -m src.market.cli scores --without-prices   # 株価なしの採点（公開用。P3）
    python -m src.market.cli prices --credit-limit 720 --per-minute 7 --usage-from-api   # Actions の枠（P3 判断 21）
    python -m src.market.cli score-overlay --out <dir> --base-manifest <manifest.json> \
        [--previous <dir> --published-manifest <manifest.json>]   # 株価つきの採点との差分（上書き。P3）
    python -m src.market.cli sec-daily --through 2026-12-10 [--max-days 10] [--fill-shares [--fill-shares-budget-seconds 2700]]   # 毎日の決算の取り込み（P3）。最後の行が caught_up=true|false
    python -m src.market.cli fsds-fetch --quarter 2025q1
    python -m src.market.cli fsds-import --fsds-quarters 2023q3 ... 2026q2 \
        --baseline data/baselines/fsds-window-2023q3-2026q2.json
    python -m src.market.cli fsds-gate-approve --run <run_id> --approvals approve.jsonl
    python -m src.market.cli fsds-release-check
    python -m src.market.cli technicals   # 最新の価格 run のテクニカル指標の原値を数える（読み取り専用）
    python -m src.market.cli valuations   # 最新の価格 run のバリュエーション指標の原値を数える（読み取り専用）
    python -m src.market.cli rotation     # 乗換戦略の保有を判定し、判定履歴を保存する（prices の後に実行）

SEC は User-Agent に連絡先を求めている。名乗らずに叩くとブロックされるので、
環境変数 SEC_USER_AGENT が未設定なら実行しない（既定値を勝手に入れない）。
"""

import argparse
import getpass
import logging
import math
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

import httpx2
from sqlalchemy import make_url, select
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.orm import Session

from src.market.credit_limiter import CreditLimiter
from src.market.fsds.approvals import ApprovalError, approvals_path, approve
from src.market.fsds.cache import (
    FetchFn,
    FetchOutcome,
    approve_quarantined,
    ensure_quarter,
    list_quarantined,
)
from src.market.fsds.import_run import (
    A_COMPAT_SHA,
    STATUS_PROMOTED,
    GitError,
    GitProbe,
    ImportOptions,
    SubprocessGit,
    run_import,
)
from src.market.fsds.quarter import Quarter
from src.market.fsds.window_record import (
    WindowPhase,
    WindowRecordError,
    read_history,
    read_last,
    resolve_previous,
    window_record_path,
)
from src.market.http import FetchError, RateLimiter, fetch_text, fetch_to_file
from src.market.nasdaq_symbols import SymbolFormatError
from src.market.price_fetch import (
    DAILY_CREDIT_LIMIT,
    InsufficientCreditsError,
    credits_used_on,
    run_price_fetch,
)
from src.market.price_metric_inputs import PriceMetricSnapshot, load_price_metrics
from src.market.rotation_run import evaluate_rotation_holdings
from src.market.score_overlay import OverlayError, run_score_overlay
from src.market.scoring_run import (
    PreparedSecurity,
    prepare_one,
    score_population,
    to_score_rows,
)
from src.market.sec_daily import SecDailyError
from src.market.sec_daily.ingest import (
    INGESTED,
    NO_FACTS,
    PRESENT,
    QUARANTINED,
    SHARES_FAILED,
    SHARES_GAVE_UP,
    SHARES_NO_VALUE,
    SHARES_NOT_FOUND,
    SHARES_OK,
    STOPPED_MAX_DAYS,
    STOPPED_UNPUBLISHED,
    catch_up,
    fill_shares,
    shares_ready,
)
from src.market.sec_tickers import TickerFormatError
from src.market.shares_import import import_shares
from src.market.submissions_import import SubmissionsFormatError, import_submissions
from src.market.technical_inputs import summarize, technical_inputs_for_latest_run
from src.market.twelve_data import (
    TwelveDataAuthError,
    TwelveDataClient,
    TwelveDataError,
    build_get_json,
)
from src.market.universe_import import import_universe
from src.market.valuation_inputs import (
    summarize_valuations,
    valuation_inputs_for_latest_run,
)
from src.storage.engine import build_engine, build_session_factory
from src.storage.models import ScreeningRun
from src.storage.prices_schema import ensure_prices_schema
from src.storage.promotion import (
    PromotionTargetError,
    canonical_prod_db,
    lock_path_for_db,
    lock_path_for_promotion,
)
from src.storage.score_adoptions_repo import AdoptionRow, replace_adoptions
from src.storage.screening_runs_repo import (
    mark_failed,
    mark_validated,
    publish,
    start_run,
)
from src.storage.screening_scores_repo import record_price_basis, replace_scores
from src.storage.securities_repo import EligibleSecurity, list_eligible_securities

logger = logging.getLogger(__name__)

_ENV_KEY = "SEC_USER_AGENT"
_TWELVE_DATA_KEY_ENV = "TWELVE_DATA_API_KEY"
# SEC の上限は 10 リクエスト/秒。余裕を持たせて 8 にする
# 出典: https://www.sec.gov/os/webmaster-faq#developers
# 設定可能にはしない（変える理由がないため）
_MAX_PER_SECOND = 8
# Twelve Data の 1 分あたりのクレジットの既定（`prices --per-minute`。今までの値）
_PRICES_PER_MINUTE = 8
# sec-daily が 1 回に処理する平日の既定（P3 判断 22。手動の起動では 30 まで増やす）
_SEC_DAILY_MAX_DAYS = 10
# 株価なしの採点で価格 run の代わりに使うスナップショットの「理由」（`scores --without-prices`）
_UNPRICED_REASON = "株価なしの採点"
# スコアの計算規則の版。run へ記録し、あとで「どの規則で出した値か」を辿る
# （軸スコアの丸め前の値は保存しないので、再現はこの版と as_of からの再計算で行う）
_RULE_VERSION = "3b-5"
# このファイルは <repo>/src/market/cli.py にあるので、3つ上がリポジトリのルート。
# ⚠ **キャッシュの置き場にだけ使う。ロックには使わない。**
# worktree ごとに別のロックになり、主 worktree のバッチと排他できなくなる
# （正本: docs/specs/2026-09-19-db-swap-design.md 3-1節）
_REPO_ROOT = Path(__file__).resolve().parents[2]
_SEC_CACHE_DIR = _REPO_ROOT / "data" / "private" / "sec_cache"
_FSDS_CACHE_DIR = _REPO_ROOT / "data" / "private" / "fsds_cache"

# 名乗りを要求するのは SEC を叩くコマンドだけ。
# ⚠ `!= "scores"` で書くと、コマンドが増えるたびに「ネットワークを
# 使わないのに名乗りを求める」側へ倒れる（fsds-quarantine / fsds-approve は
# ローカルのファイルしか触らない）。
_NETWORK_COMMANDS = frozenset({"universe", "submissions", "fsds-fetch", "shares", "sec-daily"})

# FSDS 系のコマンド。`main()` の DB セッションを開かない。
# ⚠ `fsds-import` は DB を触るが、昇格先と作業用コピーを自分で開く
# （`run_import`。セッションの接続先は DATABASE_URL ではなく昇格先から決まる）。
# ⚠ `fsds-release-check` はここに入れない。ロックを取らずに `main()` の冒頭で
# 分岐する（画面起動の直前に人が実行する読み取り専用の検証なので）。
_FSDS_COMMANDS = frozenset(
    {"fsds-fetch", "fsds-quarantine", "fsds-approve", "fsds-import", "fsds-gate-approve"}
)

# 画面起動前の検証で使う接続先の環境変数（src/storage/config.py と同じ名前）
_DATABASE_URL_ENV = "DATABASE_URL"

# ⚠ `FetchOutcome` の全列挙子を必ず網羅する（`.get(..., "不明")` で握りつぶすと、
# 列挙子が増えたときに黙って「不明」と出る）。
# ⚠ **mypy はこの網羅を検査しない**（`dict[FetchOutcome, str]` はキーの欠落を
# エラーにしない。2026-09-22 に実測）。**網羅はテストが見張る**
# （tests/test_market_cli_fsds.py が set の一致を確かめる）。
_FSDS_OUTCOME_TEXT: dict[FetchOutcome, str] = {
    FetchOutcome.UNCHANGED: "記録と一致（変更なし）",
    FetchOutcome.BASELINE_CREATED: "初回。基準を作った",
    FetchOutcome.QUARANTINED: (
        "上流が改訂された可能性。隔離した（fsds-quarantine で確認）"
    ),
    FetchOutcome.REPAIRED: "取得が不安定だったので取り直した",
}


class MissingUserAgentError(Exception):
    """名乗りが未設定。実行しない。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AlreadyRunningError(Exception):
    """既に走っている。二重に走らせない。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class SubmissionsSinceError(Exception):
    """submissions の補充の起点（since）を窓記録から決められない。推測で決めない。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _lock_path() -> Path:
    """取り込みバッチの排他ロック。**昇格先の正本から導く**。

    ⚠ ソースの置き場（`__file__`）から作らない。リンク worktree から
    起動したバッチが別のロックを掴み、主 worktree のバッチと排他
    できなくなる（正本 3-1節 196-210行）。

    ⚠ **その実行が触る DB からも導かない。** このロックは DB の保護だけ
    でなく **SEC のレート制限の保護**も担っている（`run_lock` の docstring）。
    レートリミッターはプロセス内にしかないので、別の DB を触る実行どうし
    でも同時に走らせてはいけない。DB ごとに別のロックにすると、その保護が
    消える。
    """
    return lock_path_for_db(canonical_prod_db())


@contextmanager
def run_lock(path: Path) -> Iterator[None]:
    """ロックファイルを排他作成する。二重起動なら AlreadyRunningError。

    レートリミッターはプロセス内にしか無いので、二重起動すると
    実際の秒間リクエスト数が2倍になり SEC の上限を破る（仕様 5-7章）。

    **強制終了（kill・電源断）では finally が走らずロックが残る。**
    PID の生存確認までは作らない（Windows で確実にやるには手数が要り、
    個人が手で走らせるバッチには過剰）。代わりに **中身に PID と開始時刻を
    書き、衝突時にそれを見せて人が判断できる**ようにする。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise AlreadyRunningError(
            "取り込みバッチが既に動いています。"
            f"別のプロセスが動いていないなら、{path} を消してから再実行してください"
            f"（ロックの中身: {_read_lock(path)}）"
        ) from exc
    # ⚠ **os.open が成功した時点で、もうファイルは存在する。**
    # 後始末はここから始めないと、中身を書く途中で落ちたときにロックが residual で
    # 残る（ディスク不足・I/O 障害）。残ると、実プロセスが居なくても次回以降が
    # AlreadyRunningError になり、人が消すまでバッチが永久に起動できなくなる。
    # ⚠ **書き込みを try の外に置かない**（tmp ファイルを書く submissions_import.py
    # も、try を書き込みの前から始めている）。
    try:
        # ⚠ os.fdopen 自体が失敗すると fd は閉じられないが、その OSError は
        # main() が終了コード1にして終わるので、プロセス終了時に回収される。
        # ロックファイルのほうは、下の finally で必ず消える。
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(
                f"pid={os.getpid()} started={datetime.now(UTC).isoformat()}"
            )
        yield
    finally:
        # 通常の例外で落ちてもロックを残さない。残ると次回が起動できなくなる
        path.unlink(missing_ok=True)


def _read_lock(path: Path) -> str:
    """衝突したロックの中身。読めなければその旨を返す（例外にしない）。"""
    try:
        return path.read_text(encoding="utf-8").strip() or "（空）"
    except OSError:
        return "（読めません）"


def user_agent_from_env(env: Mapping[str, str]) -> str:
    """SEC_USER_AGENT を読む。空白だけも未設定として扱う。"""
    value = env.get(_ENV_KEY, "").strip()
    if not value:
        raise MissingUserAgentError(
            f"環境変数 {_ENV_KEY} に連絡先を含む名乗りを設定してください"
        )
    return value


def build_fetch(
    user_agent: str, *, client: httpx2.Client, limiter: RateLimiter
) -> Callable[[str], str]:
    """URL を渡すと本文を返す関数を作る。取り込み側は HTTP を知らない。"""

    def fetch(url: str) -> str:
        return fetch_text(
            url, user_agent=user_agent, limiter=limiter, client=client
        )

    return fetch


def build_fetch_to_file(
    user_agent: str, *, client: httpx2.Client, limiter: RateLimiter
) -> FetchFn:
    """URL と保存先を渡すと書いたバイト数を返す関数を作る。

    キャッシュ層は HTTP を知らない（build_fetch と同じ分離）。
    """

    def fetch(url: str, dest: Path) -> int:
        return fetch_to_file(
            url, dest, user_agent=user_agent, limiter=limiter, client=client
        )

    return fetch


def _nonnegative_int(text: str) -> int:
    """--max-age-days の検証。0（常に取り直す）は許すが負数は認めない。"""
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError("0 以上を指定してください")
    return value


def _positive_int(text: str) -> int:
    """--credit-limit・--per-minute の検証。1 以上の整数だけ。"""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("1 以上を指定してください")
    return value


def _positive_seconds(text: str) -> float:
    """--fill-shares-budget-seconds の検証。0 より大きい有限の数だけ（nan・inf は認めない）。"""
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("0 より大きい数（秒）を指定してください")
    return value


def _quarter(text: str) -> Quarter:
    """--quarter の検証。`2025q1` の形だけを受ける。"""
    try:
        return Quarter.parse(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv: list[str] | None = None) -> int:
    """常に終了コードを返す。0=成功 / 1=失敗・部分失敗。

    取得・解析の失敗（FetchError・各 FormatError）もここで受け止める。
    素の例外を出すと traceback だけが出て、何が起きたか読めない。
    """
    parser = argparse.ArgumentParser(prog="src.market.cli")
    parser.add_argument(
        "command",
        choices=(
            "universe",
            "submissions",
            "scores",
            "fsds-fetch",
            "fsds-quarantine",
            "fsds-approve",
            "fsds-import",
            "fsds-gate-approve",
            "fsds-release-check",
            "prices",
            "shares",
            "technicals",
            "valuations",
            "rotation",
            "score-overlay",
            "sec-daily",
        ),
    )
    parser.add_argument(
        "--max-age-days",
        type=_nonnegative_int,
        default=7,
        help="submissions のキャッシュ有効期限（既定 7。0 で常に取り直す）",
    )
    parser.add_argument(
        "--submissions-since",
        type=date.fromisoformat,
        default=None,
        help=(
            "submissions が補充する提出の受理日の下限（YYYY-MM-DD）。"
            "省略時は本番の窓記録で最後に committed になった窓の最初の四半期の初日"
        ),
    )
    # ⚠ 単一パーサなので required=True は使えない（他コマンドまで必須になる）。
    # 欠けていたら、それを要求するコマンドの分岐で案内して 1 を返す。
    parser.add_argument(
        "--quarter",
        type=_quarter,
        default=None,
        help="fsds-fetch / fsds-approve が対象にする四半期（例 2025q1）",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=_FSDS_CACHE_DIR,
        help="fsds 系のキャッシュ置き場（既定 data/private/fsds_cache）",
    )
    parser.add_argument(
        "--sha256",
        default=None,
        help="fsds-approve が承認する隔離中の SHA-256",
    )
    # ⚠ 旧 --quarters（facts の整数）と別の引数にした（計画 Task 7）。
    # facts と --quarters は B-5 で撤去した（この引数の名前は変えていない）。
    parser.add_argument(
        "--fsds-quarters",
        type=_quarter,
        nargs="+",
        default=None,
        help="fsds-import が取り込む四半期（例 2023q3 2023q4 ...。基準の window と一致させる）",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help=(
            "fsds-import が照合する基準 JSON（tools/fsds_baseline の出力）。"
            "初回は窓全体の基準が必須、2回目以降は新規四半期があるときだけ"
            "その四半期の counts-only 基準を渡す"
        ),
    )
    parser.add_argument(
        "--stop-before-replace",
        action="store_true",
        help="fsds-import を差し替えの直前（手順8 の照合の後）で止める（E8 の分類用）",
    )
    parser.add_argument(
        "--approved-run",
        default=None,
        help="fsds-import が参照する承認済みの run_id（fsds-gate-approve で承認した run）",
    )
    parser.add_argument(
        "--run",
        default=None,
        help="fsds-gate-approve が承認する不一致の run_id",
    )
    parser.add_argument(
        "--approvals",
        type=Path,
        default=None,
        help="fsds-gate-approve の承認ファイル（1行1件の JSON: kind, key, reason, evidence）",
    )
    parser.add_argument(
        "--as-of-date",
        type=date.fromisoformat,
        default=None,
        help="prices が取得する基準日（YYYY-MM-DD）。省略時は UTC の今日",
    )
    parser.add_argument(
        "--max-candidates",
        type=_nonnegative_int,
        default=None,
        help="prices が取得する候補の上限（省略時は上限なし）",
    )
    parser.add_argument(
        "--credit-limit",
        type=_positive_int,
        default=DAILY_CREDIT_LIMIT,
        help=f"prices が 1 日に使ってよいクレジットの上限（既定 {DAILY_CREDIT_LIMIT}）",
    )
    parser.add_argument(
        "--per-minute",
        type=_positive_int,
        default=_PRICES_PER_MINUTE,
        help=f"prices が 1 分に使ってよいクレジットの上限（既定 {_PRICES_PER_MINUTE}）",
    )
    parser.add_argument(
        "--usage-from-api",
        action="store_true",
        help=(
            "prices がその日の使用量を Twelve Data の api_usage から読む。"
            "読めなければ開始しない（Actions は DB が空で、DB の集計では前の回の分が分からない）"
        ),
    )
    parser.add_argument(
        "--without-prices",
        action="store_true",
        help="scores が株価を使わずに採点する（公開用の「株価なしの採点」。価格の 2 軸は欠ける）",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="score-overlay が上書きの一覧と本体を書くフォルダ",
    )
    parser.add_argument(
        "--base-manifest",
        type=Path,
        default=None,
        help="score-overlay が照合する公開データの manifest.json（data_id と base_rows_sha256）",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        default=None,
        help="score-overlay が前の版を引き継ぐ、今の置き場③の写しのフォルダ",
    )
    parser.add_argument(
        "--published-manifest",
        type=Path,
        default=None,
        help="score-overlay が残す版を決める、置き場①でいま配っている data/manifest.json",
    )
    parser.add_argument(
        "--through",
        type=date.fromisoformat,
        default=None,
        help="sec-daily が取り込みを進める最後の日（YYYY-MM-DD。その日を含む）",
    )
    parser.add_argument(
        "--max-days",
        type=_positive_int,
        default=_SEC_DAILY_MAX_DAYS,
        help=f"sec-daily が 1 回に処理する平日の上限（既定 {_SEC_DAILY_MAX_DAYS}。祝日も数える）",
    )
    parser.add_argument(
        "--fill-shares",
        action="store_true",
        help="sec-daily が、記録の無い会社と失敗した会社の発行済株式数も取る（全社ぶん。初回は約 12 分）",
    )
    parser.add_argument(
        "--fill-shares-budget-seconds",
        type=_positive_seconds,
        default=None,
        help=(
            "sec-daily が株式数を取る時間の上限（秒。--fill-shares と一緒に使う）。"
            "過ぎたら新しい会社に手を付けずに止まり、次の回で続きから取る"
        ),
    )
    args = parser.parse_args(argv)
    if args.fill_shares_budget_seconds is not None and not args.fill_shares:
        parser.error("--fill-shares-budget-seconds は --fill-shares と一緒に指定してください")

    # ⚠ fsds-release-check はロックも DB も SEC も使わない（読み取り専用の検証）。
    # build_engine より前に分岐する（検証対象の DATABASE_URL が壊れていても、
    # 例外ではなく「満たさない項目」として報告するため）。
    if args.command == "fsds-release-check":
        return _run_fsds_release_check(git=SubprocessGit(), env=os.environ)

    # ⚠ `scores` は保存済みの財務データだけを読み、HTTP を一度も踏まない。
    # ネットワークを使わないコマンドに SEC_USER_AGENT を要求しないため、
    # 取得系のコマンドのときだけ user_agent を求める。
    user_agent = ""
    if args.command in _NETWORK_COMMANDS:
        try:
            user_agent = user_agent_from_env(os.environ)
        except MissingUserAgentError as exc:
            print(exc.message, file=sys.stderr)
            return 1

    limiter = RateLimiter(_MAX_PER_SECOND)
    engine = build_engine()
    # prices.db は取り直せるキャッシュで alembic の鎖を持たない。表が無ければ作る（版が違えば作り直す）
    ensure_prices_schema(engine)
    factory = build_session_factory(engine)

    try:
        with run_lock(_lock_path()):
            if args.command == "scores":
                # HTTP クライアントを開かずに済ませる（fetch を使わないため）。
                with factory() as session:
                    return _run_scores(
                        session,
                        as_of=datetime.now(UTC).replace(tzinfo=None),
                        with_prices=not args.without_prices,
                    )
            if args.command == "score-overlay":
                # ⚠ 読むだけ（DB には書かない）。HTTP も使わない
                if args.out is None or args.base_manifest is None:
                    print(
                        "score-overlay には --out と --base-manifest の両方が要ります",
                        file=sys.stderr,
                    )
                    return 1
                with factory() as session:
                    return _run_score_overlay(session, args)
            if args.command == "technicals":
                # ⚠ 価格 run を読むだけ。HTTP も書き込みもしない（3c-3 計画 T2）
                with factory() as session:
                    return _run_technicals(session)
            if args.command == "valuations":
                # ⚠ 読むだけ。HTTP も書き込みもしない（3c-4 計画 V2）
                with factory() as session:
                    return _run_valuations(session)
            if args.command == "rotation":
                # ⚠ 判定履歴を書くのは CLI だけ（G4）。HTTP は使わない
                with factory() as session:
                    return _run_rotation(session)
            # ⚠ fsds 系は DB セッションを開かない（キャッシュのファイルだけを触る）。
            # ロックは取る（_lock_path の docstring のとおり、DB の保護だけでなく
            # SEC のレート制限の保護も担うため）。
            if args.command in _FSDS_COMMANDS:
                return _run_fsds(args, user_agent=user_agent, limiter=limiter)
            if args.command == "prices":
                # ⚠ SEC を叩かない（_NETWORK_COMMANDS に入れていない）ので
                # user_agent は使わない。follow_redirects も Twelve Data には不要
                return _run_prices(
                    factory,
                    as_of_date=args.as_of_date or datetime.now(UTC).date(),
                    max_candidates=args.max_candidates,
                    credit_limit=args.credit_limit,
                    per_minute=args.per_minute,
                    usage_from_api=args.usage_from_api,
                )
            # httpx2.Client の既定は follow_redirects=False。転送されると
            # fetch_text の再試行対象（429/500/502/503/504）に入らず、
            # 3xx がそのまま失敗になる（universe は1ファイルの失敗で全体中止）
            with httpx2.Client(follow_redirects=True) as client:
                fetch = build_fetch(user_agent, client=client, limiter=limiter)
                with factory() as session:
                    if args.command == "universe":
                        return _run_universe(session, fetch)
                    if args.command == "shares":
                        return _run_shares(session, fetch)
                    if args.command == "sec-daily":
                        return _run_sec_daily(session, fetch, args)
                    # 残る取得系は submissions だけ（shares・sec-daily は上で分岐済み。
                    # argparse の choices が保証する）
                    return _run_submissions(
                        session, fetch, args.max_age_days, args.submissions_since
                    )
    except AlreadyRunningError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    except PromotionTargetError as exc:
        # ⚠ _lock_path() は try の中で呼ばれるので、ここで受かる。
        # 昇格先を同定できないまま走ると、排他しないまま DB を触ることになる
        print(exc.message, file=sys.stderr)
        return 1
    except (
        FetchError,
        SymbolFormatError,
        TickerFormatError,
        SecDailyError,
    ) as exc:
        # universe は「全部取れてから保存」なので、途中で失敗すると
        # DB は前回のまま。何も壊れていないが、取り込めていないので 1 を返す
        print(f"取り込みに失敗しました: {exc.message}", file=sys.stderr)
        return 1
    except OSError as exc:
        # 取得系（universe / submissions）はキャッシュの
        # 読み書きで OSError を出しうる（ディスク不足・権限・パスの不整合）。
        # ここで受けないと traceback だけが出て、この関数の契約
        # 「常に終了コードを返す・素の例外を外へ出さない」から外れる。
        #
        # ⚠ scores はここへ来ない（_run_scores の except Exception が先に受け、
        #   finally で run を閉じる）。取得系は run を持たないので孤立 run も出ない。
        # ⚠ ロックは run_lock の finally が解放済み。ここで消す必要はない。
        # ⚠ FileExistsError は run_lock が AlreadyRunningError へ変換するので、
        #   上の except が先に受ける（二重起動の案内文が潰れない）。
        #
        # ⚠ **traceback を捨てない。** 1行にまとめると、どの工程の読み書きで
        # 落ちたのかが分からなくなる（OSError は str に errno とファイル名しか
        # 出ないので、呼び出し元が残らない）。利用者向けの1行と診断用のスタックを
        # 分けて出す（_run_submissions などが既に使っている形）。
        logger.warning("ファイルの読み書きに失敗しました", exc_info=True)
        print(f"ファイルの読み書きに失敗しました: {exc}", file=sys.stderr)
        return 1


def _run_universe(session: Session, fetch: Callable[[str], str]) -> int:
    result = import_universe(session, fetch=fetch)
    print(
        f"母集団 {result.total} 件 "
        f"(適格 {result.eligible} / 除外 {result.excluded} "
        f"/ 保留 {result.pending})"
    )
    return 0


def _run_shares(session: Session, fetch: Callable[[str], str]) -> int:
    """発行済株式数の取り込み（Phase 3c-2 Task 4）。

    価格 run（3c-1）が無いと対象を決められない（`import_shares` が
    `ValueError` を投げる）ので、それを案内へ変えて 1 を返す。
    """
    try:
        summary = import_shares(
            session,
            fetch=fetch,
            now=lambda: datetime.now(UTC).replace(tzinfo=None),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        f"発行済株式数: 対象 {summary.targets} 社・追加 {summary.inserted_rows} 行・"
        f"値なし {summary.no_value}・companyfacts なし(404) {summary.not_found}・"
        f"失敗 {summary.failed}"
    )
    # ⚠ 部分失敗は 1（_run_submissions と同じ流儀）
    return 1 if summary.failed else 0


def _counts_text(counts: Mapping[str, int], names: tuple[str, ...]) -> str:
    return "・".join(f"{name} {counts.get(name, 0)}" for name in names)


def _run_sec_daily(
    session: Session, fetch: Callable[[str], str], args: argparse.Namespace
) -> int:
    """毎日の決算の取り込み（P3 Task 5）。`--through` まで追いつき、`--fill-shares` なら株式数も取る。

    件数だけを出し、銘柄・値は出さない。最後の行は `caught_up=true|false`（`sec_daily_state.through` が
    `--through` に届き、かつ `shares_ready`）。追いついていないだけなら 0、失敗（取得・一覧の形・起点が無い）は 1。
    """
    if args.through is None:
        print("sec-daily には --through が要ります", file=sys.stderr)
        return 1

    def now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    result = catch_up(
        session, through=args.through, max_days=args.max_days, fetch=fetch, now=now
    )
    print(
        f"毎日の決算: 日数 {result.days}・提出 {result.filings}"
        f"（{_counts_text(result.statuses, (INGESTED, PRESENT, NO_FACTS, QUARANTINED))}）"
        f"・sec_through {result.through}"
    )
    if result.stopped == STOPPED_UNPUBLISHED:
        print("  full-index にまだ出ていない日で止まりました（次の回で続きます）")
    elif result.stopped == STOPPED_MAX_DAYS:
        print("  1 回の日数の上限（--max-days）で止まりました（次の回で続きます）")
    if args.fill_shares:
        shares = fill_shares(
            session, fetch=fetch, now=now, budget_seconds=args.fill_shares_budget_seconds
        )
        print(
            f"株式数: 対象 {shares.targets} 社・追加 {shares.inserted_rows} 行"
            f"（{_counts_text(shares.statuses, (SHARES_OK, SHARES_NO_VALUE, SHARES_NOT_FOUND, SHARES_FAILED, SHARES_GAVE_UP))}）"
        )
        if shares.stopped_by_budget:
            print(
                f"  時間の上限（--fill-shares-budget-seconds {args.fill_shares_budget_seconds:g}）で"
                f"株式数の取得を止めました（残り {shares.remaining} 社。次の回で続きます）"
            )
    ready = shares_ready(session)
    if not ready:
        print("  株式数の記録が無い、または failed の適格な銘柄が残っています")
    caught_up = result.through >= args.through and ready
    print(f"caught_up={'true' if caught_up else 'false'}")
    return 0


def _run_technicals(session: Session) -> int:
    """テクニカル指標の原値を数える（Phase 3c-3 Task 3）。

    件数だけを出し、実データの値は出さない（値を見るのは tools/show_technicals.py）。
    価格 run が無い・完了していない・SPY が無いときは案内して 1。
    """
    try:
        summary = summarize(technical_inputs_for_latest_run(session))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    unavailable_total = sum(summary.unavailable.values())
    print(
        f"テクニカル指標: 価格 run {summary.price_run_id}・評価日 {summary.evaluation_date}・"
        f"対象 {summary.targets}・全項目 {summary.complete}・一部欠け {summary.partial}・"
        f"算出なし {unavailable_total}"
    )
    if summary.unavailable:
        detail = "・".join(f"{reason} {n}" for reason, n in sorted(summary.unavailable.items()))
        print(f"  算出なしの内訳: {detail}")
    if summary.missing_by_field:
        detail = "・".join(f"{name} {n}" for name, n in summary.missing_by_field.items())
        print(f"  欠けた項目: {detail}")
    return 0


def _run_valuations(session: Session) -> int:
    """バリュエーション指標の原値を数える（Phase 3c-4 Task 3）。

    件数だけを出し、実データの値は出さない（値を見るのは tools/show_valuations.py）。
    """
    try:
        summary = summarize_valuations(valuation_inputs_for_latest_run(session))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        f"バリュエーション: 価格 run {summary.price_run_id}・評価日 {summary.evaluation_date}・"
        f"対象 {summary.targets}・算出 {summary.computed}・"
        f"算出なし {sum(summary.unavailable.values())}"
    )
    if summary.unavailable:
        detail = "・".join(f"{r} {n}" for r, n in sorted(summary.unavailable.items()))
        print(f"  算出なしの内訳: {detail}")
    for name, states in summary.by_metric.items():
        detail = "・".join(f"{s} {n}" for s, n in sorted(states.items()))
        print(f"  {name}: {detail}")
    return 0


def _run_rotation(session: Session) -> int:
    """乗換戦略の保有を判定し、判定履歴 `rotation_snapshots` へ保存する（Phase 3c-6 Task 8）。

    件数だけを出し、実データの数値は出さない。書くのはこのコマンドだけ（G4）。
    価格 run が無い・完了していないときは案内して 1。
    """
    try:
        summary = evaluate_rotation_holdings(session)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(
        f"Rotation 判定: 価格 run {summary.price_run_id}・評価日 {summary.evaluation_date}・"
        f"保存 {summary.saved}"
    )
    print(f"  保留 {summary.held}・最新日の置き換え {summary.replaced}")
    if summary.skipped:
        detail = "・".join(f"{reason} {n}" for reason, n in sorted(summary.skipped.items()))
        print(f"  対象外の内訳: {detail}")
    if summary.states:
        detail = "・".join(f"{state} {n}" for state, n in sorted(summary.states.items()))
        print(f"  状態名の内訳: {detail}")
    return 0


def _run_score_overlay(session: Session, args: argparse.Namespace) -> int:
    """株価つきの採点との差分（上書き）を作る（P3 Task 3）。読むだけで、DB には書かない。

    件数と日付だけを出し、点数・株価の値は出さない。
    """
    try:
        return run_score_overlay(
            session,
            out_dir=args.out,
            base_manifest=args.base_manifest,
            previous_dir=args.previous,
            published_manifest=args.published_manifest,
            now=datetime.now(UTC).replace(tzinfo=None),
        )
    except (OverlayError, SQLAlchemyError) as exc:
        logger.warning("上書きを作れませんでした", exc_info=True)
        print(f"上書きを作れませんでした: {exc}", file=sys.stderr)
        return 1


def _twelve_data_auth_rejected() -> int:
    print("APIキーが拒否されました（401/403）", file=sys.stderr)
    return 1


def _run_prices(
    factory: Callable[[], Session],
    *,
    as_of_date: date,
    max_candidates: int | None,
    credit_limit: int = DAILY_CREDIT_LIMIT,
    per_minute: int = _PRICES_PER_MINUTE,
    usage_from_api: bool = False,
) -> int:
    """株価取得バッチの入口（Phase 3c-1 Task 6）。

    `TWELVE_DATA_API_KEY` が空なら開始しない（値は表示しない）。API 側の
    使用量（`api_usage`。1クレジット消費）を先に取り、DB の記録との差分を
    `offset` として `run_price_fetch` の予算計算へ足す。アプリの外で同じ
    キーを使った分（手動での確認など）も予算に入れるため
    （ynym 要望「未更新は避けたい」）。

    `credit_limit`・`per_minute` は 1 日・1 分に使ってよいクレジット（既定は今までの 800・8。
    Actions は 720・7 で動かす。P3 判断 21）。`usage_from_api` のときは、使用量を API から
    読めなければ開始しない（既定は、読めなければ DB の記録だけで続ける）。Actions の `prices.db` は
    回ごとに空なので、読めないまま 0 から数えると 1 日の上限を超えうる。
    """
    api_key = os.environ.get(_TWELVE_DATA_KEY_ENV, "").strip()
    if not api_key:
        print(f"環境変数 {_TWELVE_DATA_KEY_ENV} を設定してください", file=sys.stderr)
        return 1

    def _now() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    with httpx2.Client() as client:
        twelve_client = TwelveDataClient(api_key, get_json=build_get_json(client))
        credit_limiter = CreditLimiter(per_minute)
        with factory() as session:
            offset = 0
            start_day = _now().date()
            try:
                # api_usage も1クレジット消費するので、1分あたりの制限を通す
                credit_limiter.acquire()
                api_used = twelve_client.api_usage()
            except TwelveDataAuthError:
                return _twelve_data_auth_rejected()
            except TwelveDataError:
                if usage_from_api:
                    print(
                        "使用量を取得できなかったため開始しませんでした（--usage-from-api）",
                        file=sys.stderr,
                    )
                    return 1
                print(
                    "使用量を取得できませんでした"
                    "（アプリの記録だけで予算を計算します）",
                    file=sys.stderr,
                )
            else:
                offset = max(0, api_used - credits_used_on(session, start_day))

            def _used_credits_today(day: date) -> int:
                # 外部で使った分（offset）が分かっているのは取得開始時点の日付だけ。
                # 取得が UTC 0時をまたいで日付が変わった分には足さない
                base = credits_used_on(session, day)
                return base + offset if day == start_day else base

            try:
                summary = run_price_fetch(
                    session,
                    client=twelve_client,
                    limiter=credit_limiter,
                    as_of_date=as_of_date,
                    now=_now,
                    max_candidates=max_candidates,
                    used_credits_today=_used_credits_today,
                    daily_credit_limit=credit_limit,
                )
            except TwelveDataAuthError:
                return _twelve_data_auth_rejected()
            except InsufficientCreditsError as exc:
                print(
                    f"本日のクレジット残が足りないため開始しませんでした: {exc}",
                    file=sys.stderr,
                )
                return 1

    print(
        f"価格 run {summary.price_run_id}（再開: {'はい' if summary.resumed else 'いいえ'}）: "
        f"取得 {summary.fetched_series} 系列・失敗 {summary.failed}・"
        f"未更新 {summary.not_updated}・枠外 {summary.excluded_by_cap}"
    )
    return 0


def _run_fsds(
    args: argparse.Namespace, *, user_agent: str, limiter: RateLimiter
) -> int:
    """fsds 系3コマンドの入口。`ValueError` をここだけで受ける。

    ⚠ **`main()` の末尾で `except ValueError` を張らない。** そこで受けると、
    取得系4コマンドが投げた無関係な `ValueError` まで「FSDS のキャッシュ操作に
    失敗しました」と表示され、FSDS のせいに見える（2026-09-22 の裁定 D13）。

    キャッシュ層が `ValueError` を投げるのは「基準を書き換えてよいか」の判断に
    失敗したとき（初回の2回取得が一致しない・検査に落ちた zip を基準にできない・
    取り直しても SHA が安定しない・隔離されていない sha の承認）。
    どれも**何も壊していないが進めなかった**状態なので 1 を返す。
    """
    try:
        if args.command == "fsds-quarantine":
            # ⚠ DB もネットワークも使わない（ローカルのキャッシュだけ）
            return _run_fsds_quarantine(args.cache_dir)
        if args.command == "fsds-approve":
            if args.quarter is None or args.sha256 is None:
                print(
                    "fsds-approve には --quarter と --sha256 の両方が要ります",
                    file=sys.stderr,
                )
                return 1
            return _run_fsds_approve(args.cache_dir, args.quarter, args.sha256)
        if args.command == "fsds-import":
            # ⚠ ネットワークへ出ない（verified_zip を通らない四半期があれば止める＝D11）
            return _run_fsds_import(args)
        if args.command == "fsds-gate-approve":
            # ⚠ DB もネットワークも使わない（ローカルのキャッシュだけ）
            if args.run is None or args.approvals is None:
                print(
                    "fsds-gate-approve には --run と --approvals の両方が要ります",
                    file=sys.stderr,
                )
                return 1
            return _run_fsds_gate_approve(args.cache_dir, args.run, args.approvals)
        if args.quarter is None:
            print("fsds-fetch には --quarter が要ります", file=sys.stderr)
            return 1
        # ⚠ 取得系の既存ブロックと Client を共用しない（あちらは DB セッションを
        # 開くが、fsds は開かないため）
        with httpx2.Client(follow_redirects=True) as client:
            fetch_file = build_fetch_to_file(
                user_agent, client=client, limiter=limiter
            )
            return _run_fsds_fetch(
                args.cache_dir,
                args.quarter,
                fetch=fetch_file,
                # ⚠ CacheRecord.fetched_at は naive UTC 必須
                now=datetime.now(UTC).replace(tzinfo=None),
            )
    except ValueError as exc:
        print(f"FSDS のキャッシュ操作に失敗しました: {exc}", file=sys.stderr)
        return 1


def _run_fsds_fetch(
    cache_dir: Path, quarter: Quarter, *, fetch: FetchFn, now: datetime
) -> int:
    """FSDS の zip を1四半期ぶん取得し、結果を1行で伝える。"""
    outcome = ensure_quarter(cache_dir, quarter, fetch=fetch, now=now)
    print(f"FSDS {quarter}: {_FSDS_OUTCOME_TEXT[outcome]}")
    return 0


def _run_fsds_quarantine(cache_dir: Path) -> int:
    """隔離中の候補を一覧する。

    ⚠ 隔離が1件でもあることは異常ではない（審査待ちなので）。終了コードは 0。
    """
    records = list_quarantined(cache_dir)
    if not records:
        print("隔離中の候補はありません")
        return 0
    print(f"隔離中 {len(records)} 件")
    for record in records:
        check = "検査OK" if record.check_ok else f"検査NG: {record.check_detail}"
        print(
            f"  {record.quarter} sha256={record.sha256} "
            f"{record.size_bytes} bytes {check}"
        )
    return 0


def _run_fsds_approve(cache_dir: Path, quarter: Quarter, sha256: str) -> int:
    """隔離中の候補を基準として承認する（手順7の審査は人が行う）。"""
    approve_quarantined(cache_dir, quarter, sha256)
    print(f"FSDS {quarter}: {sha256} を基準として承認しました")
    return 0


def _run_fsds_gate_approve(cache_dir: Path, run_id: str, approvals_file: Path) -> int:
    """照合の不一致を個別承認する（計画 B-4b の F7）。0=追記した / 1=拒否（何も書いていない）。"""
    try:
        count = approve(
            cache_dir,
            run_id,
            approvals_file,
            now=datetime.now(UTC),
            user=getpass.getuser(),
        )
    except ApprovalError as exc:
        print(f"承認を受け付けませんでした（何も書いていません）: {exc}", file=sys.stderr)
        return 1
    print(f"run {run_id} の不一致 {count} 件を承認しました（{approvals_path(cache_dir)}）")
    return 0


def _run_fsds_import(args: argparse.Namespace) -> int:
    """FSDS の取り込みと初回の差し替え（計画 B-4a の E6・Task 7）。

    終了コードは既存の規約（0=成功 / 1=失敗）に合わせ、**`promoted` だけ 0**。
    `stopped` / `restored` / `refused` はすべて 1（どれも「差し替えが完了して
    画面を再開してよい」状態ではない）。区別は表示する status で行う。
    ⚠ `--stop-before-replace` で狙いどおり止まった場合も `stopped` なので 1。
    """
    # ⚠ --baseline の要否は場面で変わるので、ここでは見ない（run_import の手順1 が判定する。
    # 初回系は必須、2回目以降は新規四半期があるときだけ要る。計画 B-4b の F4）
    if not args.fsds_quarters:
        print("fsds-import には --fsds-quarters が要ります", file=sys.stderr)
        return 1
    # ⚠ ロックは main() 共通の run_lock(_lock_path()) が既に持っている（E6）。
    # 二重に取らず、B-4 の昇格手順が使うべきロック（本番を照合してから導く）と
    # 同じパスであることだけを確かめる。違えば排他の前提が崩れているので止める。
    prod = canonical_prod_db()
    expected_lock = lock_path_for_promotion(prod)
    held_lock = _lock_path()
    if expected_lock != held_lock:
        print(
            "取り込みのロックが昇格先から導いたロックと一致しません。実行しません"
            f"（保持: {held_lock} / 昇格先から: {expected_lock}）",
            file=sys.stderr,
        )
        return 1
    outcome = run_import(
        ImportOptions(
            quarters=tuple(args.fsds_quarters),
            baseline=args.baseline,
            cache_dir=args.cache_dir,
            stop_before_replace=args.stop_before_replace,
            approved_run=args.approved_run,
        ),
        prod=prod,
        now=datetime.now(UTC),
    )
    text = f"FSDS 取り込み [{outcome.status}] run_id={outcome.run_id}: {outcome.message}"
    if outcome.status == STATUS_PROMOTED:
        print(text)
        return 0
    print(text, file=sys.stderr)
    return 1


def _identity(path: Path) -> str:
    """パスの同一性の比較用（resolve＋normcase。promotion.py と同じ正規形）。"""
    return os.path.normcase(str(path.resolve()))


def _database_url_problem(env: Mapping[str, str], prod: Path) -> str | None:
    """④ DATABASE_URL が昇格先の絶対パスを指すか。満たさなければ理由を返す。

    ⚠ 既定値（src/storage/config.py の相対パス）に頼らない（設計 2-1節の4点の4）。
    """
    raw = env.get(_DATABASE_URL_ENV, "").strip()
    if not raw:
        return f"{_DATABASE_URL_ENV} が未設定です（既定値に頼らず、昇格先の絶対パスを明示してください）"
    try:
        url = make_url(raw)
    except ArgumentError as exc:
        return f"{_DATABASE_URL_ENV} を URL として読めません: {exc}"
    if url.get_backend_name() != "sqlite":
        return f"{_DATABASE_URL_ENV} が SQLite ではありません: {url.get_backend_name()}"
    database = url.database
    if not database or database == ":memory:":
        return f"{_DATABASE_URL_ENV} に DB ファイルのパスがありません"
    if not Path(database).is_absolute():
        return f"{_DATABASE_URL_ENV} の DB パスが絶対パスではありません: {database}"
    if _identity(Path(database)) != _identity(prod):
        return (
            f"{_DATABASE_URL_ENV} が昇格先を指していません"
            f"（指定: {database} / 昇格先: {prod}）"
        )
    return None


def _run_fsds_release_check(*, git: GitProbe, env: Mapping[str, str]) -> int:
    """画面起動前の4点検証（計画 E7・設計 2-1節「成功する経路でも、コードの版を固定する」）。

    期待する HEAD は窓記録の最後の行で決める:
    `committed` → その行の `b_run_sha`、`rolled-back` → `A_COMPAT_SHA`。

    ⚠ **窓記録が無い・最後の行が `pending` なら拒否する**（fail-closed）。
    記録が無ければ `RELEASE_WORKTREE` が固定されておらず、4点の1を検証できない。
    `pending` は差し替えの結末が記録されていない（途中で止まった）状態。

    ⚠ 4点は途中で打ち切らず全部調べ、満たさない項目をすべて表示する。
    """
    try:
        prod = canonical_prod_db(env=env)
    except PromotionTargetError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    record = window_record_path(prod)
    try:
        last = read_last(record)
    except WindowRecordError as exc:
        print(f"窓記録を読めません。起動しないでください: {exc.message}", file=sys.stderr)
        return 1
    if last is None:
        print(
            f"窓記録がありません（{record}）。リリース対象が固定されていないので"
            "検証できません。起動しないでください",
            file=sys.stderr,
        )
        return 1
    phase = last.get("phase")
    if phase == WindowPhase.COMMITTED.value:
        expected_sha = last.get("b_run_sha")
    elif phase == WindowPhase.ROLLED_BACK.value:
        expected_sha = A_COMPAT_SHA
    else:
        print(
            f"窓記録の最後の相が {phase} です（差し替えの結末が記録されていない）。"
            "起動しないでください",
            file=sys.stderr,
        )
        return 1
    release_worktree = last.get("release_worktree")
    if not isinstance(expected_sha, str) or not expected_sha:
        print(f"窓記録に期待する SHA がありません（{record}）", file=sys.stderr)
        return 1
    if not isinstance(release_worktree, str) or not release_worktree:
        print(f"窓記録に release_worktree がありません（{record}）", file=sys.stderr)
        return 1

    problems: list[str] = []
    # ① 起動元 worktree の実パスが RELEASE_WORKTREE と一致
    try:
        here = _identity(git.toplevel())
        if here != _identity(Path(release_worktree)):
            problems.append(
                f"① worktree が違います（ここ: {here} / リリース対象: {release_worktree}）"
            )
    except GitError as exc:
        problems.append(f"① worktree を取れません: {exc.message}")
    # ② git status --porcelain が空
    try:
        if git.status_porcelain().strip():
            problems.append("② 作業ツリーが clean ではありません（git status --porcelain が空でない）")
    except GitError as exc:
        problems.append(f"② git status を取れません: {exc.message}")
    # ③ HEAD が期待する SHA
    try:
        head = git.head()
        if head != expected_sha:
            problems.append(
                f"③ HEAD が一致しません（HEAD: {head} / 期待: {expected_sha}・相: {phase}）"
            )
    except GitError as exc:
        problems.append(f"③ HEAD を取れません: {exc.message}")
    # ④ DATABASE_URL が昇格先の絶対パスを指す
    db_problem = _database_url_problem(env, prod)
    if db_problem is not None:
        problems.append(f"④ {db_problem}")

    if problems:
        print("画面を起動しないでください。満たさない項目:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(
        f"4点とも満たしています（相: {phase}・HEAD: {expected_sha}・"
        f"worktree: {release_worktree}・DB: {prod}）"
    )
    return 0


def _eligible_ciks(session: Session) -> list[int]:
    """スクリーニング母集団の CIK（昇順・重複なし）。"""
    from src.storage.models import Security

    rows = session.scalars(
        select(Security.cik)
        .where(Security.eligibility == "eligible", Security.cik.is_not(None))
        .distinct()
    )
    # SQL の is_not(None) で既に除いているが、mypy は WHERE 句を追えないので
    # int | None のままになる。ここは型の境界なので Python 側でも明示する
    # （⚠ 実行時の挙動は変わらない）
    return sorted(cik for cik in rows if cik is not None)


def _default_submissions_since(env: Mapping[str, str]) -> date:
    """submissions の補充の起点（計画 2026-09-23-b5 の G6 契約④）。

    本番の窓記録で最後に committed になった窓の、最初の四半期の初日。
    ⚠ 記録が無い・壊れている・前回窓を決められないときは推測で決めず
    `SubmissionsSinceError`（呼び出し側が止めて 1 を返す）。
    """
    try:
        path = window_record_path(canonical_prod_db(env=env))
        previous = resolve_previous(read_history(path))
    except (WindowRecordError, PromotionTargetError) as exc:
        raise SubmissionsSinceError(
            f"窓記録から補充の起点を決められません: {exc.message}"
        ) from exc
    if previous is None:
        raise SubmissionsSinceError(
            f"窓記録に committed の窓がありません（{path}）"
        )
    try:
        # window はソート済み（resolve_previous）なので先頭が最初の四半期
        return Quarter.parse(previous.window[0]).start_date()
    except ValueError as exc:
        raise SubmissionsSinceError(
            f"窓記録の四半期を読めません: {previous.window[0]!r}"
        ) from exc


def _run_submissions(
    session: Session,
    fetch: Callable[[str], str],
    max_age_days: int,
    since: date | None,
) -> int:
    """適格銘柄の提出メタを取り込む。失敗した CIK は飛ばして続ける。

    `since` が None なら窓記録から起点を決める（`_default_submissions_since`）。
    """
    ciks = _eligible_ciks(session)
    if not ciks:
        print("適格銘柄がありません", file=sys.stderr)
        return 1
    if since is None:
        try:
            since = _default_submissions_since(os.environ)
        except SubmissionsSinceError as exc:
            print(
                f"{exc.message}。--submissions-since YYYY-MM-DD で起点を指定してください",
                file=sys.stderr,
            )
            return 1
    inserted_total = 0
    items_filled_total = 0
    api_updated_total = 0
    cached = 0
    short: list[int] = []
    failed: list[int] = []
    empty: list[int] = []
    for i, cik in enumerate(ciks, start=1):
        try:
            result = import_submissions(
                session, cik=cik, fetch=fetch,
                cache_dir=_SEC_CACHE_DIR, max_age_days=max_age_days,
                since=since,
            )
        except (FetchError, SubmissionsFormatError):
            logger.warning("submissions を取得できません: cik=%d", cik,
                           exc_info=True)
            failed.append(cik)
            continue
        inserted_total += result.inserted
        items_filled_total += result.items_filled
        api_updated_total += result.api_updated
        cached += int(result.from_cache)
        if result.short_of_since:
            short.append(cik)
        if result.parsed_total > 0 and result.dropped == result.parsed_total:
            empty.append(cik)
        if i % 500 == 0:
            print(f"  {i}/{len(ciks)} 件処理", file=sys.stderr)
        # commit は merge_api_submission_metas（リポジトリ層）が行う。ここでは呼ばない
    print(
        f"提出メタ 新規 {inserted_total} 件 / items 補充 {items_filled_total} 件"
        f" / API 行の更新 {api_updated_total} 件 / キャッシュ利用 {cached} CIK"
    )
    # ⚠ 情報表示だけ（終了コードは変えない）。古いページ（filings.files）を取るかは
    # Catalyst 層の設計で決める（計画 G6）
    print(f"窓の起点（since）まで届かない CIK: {len(short)} 件")
    if empty:
        print(f"提出メタを1件も取り込めなかった CIK: {len(empty)} 件", file=sys.stderr)
    if failed:
        print(f"取得できなかった CIK: {len(failed)} 件", file=sys.stderr)
        return 1
    if empty:
        return 1
    return 0


def _close_failed(session: Session, run_id: int, *, note: str) -> bool:
    """開いたままの run を failed で閉じる。閉じられたかを返す。

    ⚠ 途中まで書いた分を rollback してから閉じる。壊れたままの session で
    commit すると、失敗した工程の書き込みが一緒に確定しかねない。
    ⚠ **mark_failed 自体が失敗することもある**（DB が壊れている等）。
    ここで例外を出すと CLI が traceback で終わるので、ログに残して False を返す。
    """
    try:
        session.rollback()
        mark_failed(session, run_id, note=note)
    except Exception:
        # ⚠ **例外型を数えない。** (SQLAlchemyError, ValueError) だけを見ていると、
        # 想定していない型で落ちたときに「閉じ損ねが黙る」。閉じられたかどうかを
        # 戻り値で返すのがこの関数の契約なので、型に関わらずここで受け止める
        logger.warning("run %d を failed で閉じられません", run_id, exc_info=True)
        return False
    return True


def _ensure_run_closed(session: Session, run_id: int) -> None:
    """開いたままの run を failed で閉じる、最後の後始末。

    ⚠ **例外型ごとに捕捉を足す直し方をやめるための受け皿。** 計算の途中が
    どんな例外で抜けても（Exception では捕まえない KeyboardInterrupt を含む）、
    running / validated のまま残った run をここで閉じる。
    ⚠ 既に failed / published なら何もしない。各経路の `_close_failed` が
    note を書いて閉じたあとは、ここは no-op になる（文言を上書きしない）。
    ⚠ **ここから例外を外へ出さない。** 後始末の失敗で元の例外を置き換えると、
    本当の原因が消える。
    """
    try:
        # 壊れたままの session では状態も読めないので、先に巻き戻す
        session.rollback()
        status = session.execute(
            select(ScreeningRun.status).where(ScreeningRun.id == run_id)
        ).scalar_one_or_none()
        if status not in ("running", "validated"):
            return
        mark_failed(session, run_id, note="想定外の例外で中断した")
    except Exception:
        logger.warning("run %d を failed で閉じられません", run_id, exc_info=True)
        print(
            f"run {run_id} を failed で閉じられませんでした。"
            "次の実行の前に状態を確認してください",
            file=sys.stderr,
        )


def _unpriced_snapshot() -> PriceMetricSnapshot:
    """株価なしの採点（`scores --without-prices`）の入力。価格 run を読まず、株価の指標は全部欠ける。"""
    return PriceMetricSnapshot(
        price_run_id=None,
        evaluation_date=None,
        by_security={},
        missing_reason=_UNPRICED_REASON,
    )


def _run_scores(
    session: Session,
    *,
    as_of: datetime,
    with_prices: bool = True,
) -> int:
    """保存済みの財務データからスコアを計算し、公開する。

    `with_prices=False` なら価格 run を読まず（`load_price_metrics` を呼ばず）、株価由来の指標を
    すべて欠けた状態で採点する（公開の置き場に出す「株価なしの採点」。P3 判断 3。run の
    `price_run_id`・`price_as_of` は空のまま）。

    ⚠ 母集団全体を1回で計算する（Percentile が母集団に依存するため。設計 5-2章）。
    ⚠ **1銘柄でも失敗したら公開しない。** スコアは相対評価を含むので、
    除外された1銘柄が成功した全銘柄の順位と点数を変える（＝母集団全体の誤計算）。
    失敗した銘柄はログに残し、run は failed で閉じて旧公開 run を維持する。
    """
    try:
        securities = list_eligible_securities(session)
    except SQLAlchemyError as exc:
        # ⚠ run はまだ無いので閉じる対象も無い。守るのは「素の例外を外へ
        # 出さない」だけ（main の契約。常に終了コードを返す）
        logger.warning("適格銘柄を読み出せませんでした", exc_info=True)
        print(f"適格銘柄を読み出せませんでした: {exc}", file=sys.stderr)
        return 1
    if not securities:
        print("適格銘柄がありません", file=sys.stderr)
        return 1

    try:
        run_id = start_run(session, as_of=as_of, rule_version=_RULE_VERSION)
    except SQLAlchemyError as exc:
        # ⚠ run が作られていないので _close_failed は呼べない（閉じる id が無い）
        logger.warning("run を開始できませんでした", exc_info=True)
        print(f"run を開始できませんでした: {exc}", file=sys.stderr)
        return 1

    try:
        return _score_and_publish(
            session,
            run_id,
            securities,
            as_of=as_of,
            with_prices=with_prices,
        )
    except Exception as exc:
        # ⚠ **例外型ごとに捕捉を足す直し方はしない。** 型を1つ足すたびに、
        # 拾い漏れた例外で run が開いたまま残る経路が復活してきた
        # （concept_fetch の path.stat() が出す OSError で5回目）。
        # ここを最終境界にして、想定外の例外でも終了コードを返す
        # （main の契約: 素の例外を外へ出さず、常に終了コードを返す）
        logger.warning("スコアの計算が想定外の例外で中断しました", exc_info=True)
        print(f"スコアの計算が中断しました: {exc}", file=sys.stderr)
        return 1
    finally:
        # ⚠ except より外側で効く。Exception では捕まえない中断
        # （KeyboardInterrupt 等）でも、開いたままの run をここで閉じる
        _ensure_run_closed(session, run_id)


def _score_and_publish(
    session: Session,
    run_id: int,
    securities: tuple[EligibleSecurity, ...],
    *,
    as_of: datetime,
    with_prices: bool = True,
) -> int:
    """開いている run に対して、計算・保存・公開を行う本体。

    ⚠ ここを抜けたときに run が開いたままにならないことは、呼び元
    `_run_scores` の `finally`（`_ensure_run_closed`）が保証する。
    各経路の `_close_failed` は note を残すために引き続きここで呼ぶ。
    """
    prepared: list[PreparedSecurity] = []
    failed: list[int] = []
    try:
        # F5・F8: 最新の価格 run から株価由来8指標を1回だけ組み、run へ記録する。
        # 価格 run が無い・未完了でも `load_price_metrics` は例外を外へ出さない
        # （`price_run_id=None` を返す。スコア run 自体は止めない）
        price_snapshot = load_price_metrics(session) if with_prices else _unpriced_snapshot()
        record_price_basis(
            session,
            run_id,
            price_run_id=price_snapshot.price_run_id,
            price_as_of=price_snapshot.evaluation_date,
        )
        for i, security in enumerate(securities, start=1):
            try:
                prepared.append(
                    prepare_one(
                        session,
                        security,
                        as_of=as_of,
                        price_metrics=price_snapshot.metrics_for(
                            security.security_id
                        ),
                        rotation_trend_break=price_snapshot.trend_break_for(
                            security.security_id
                        ),
                    )
                )
            except ValueError:
                # ⚠ 取れなかったデータは例外ではなく NotAcquired / Missing として
                # **戻り値で**返る（src/scoring/ の Provider 契約。AcquisitionError は
                # 例外ではなく Enum）。HTTP も踏まないので FetchError も来ない。
                # ここへ来るのは src/scoring/ の契約検査＝その銘柄のデータの
                # 食い違いだけ。途中で止めずに全件ぶんの失敗を集めてから閉じる
                # （どの銘柄が悪いのかを1回の実行でまとめて出すため）
                logger.warning(
                    "スコアを計算できません: cik=%d", security.cik, exc_info=True
                )
                failed.append(security.cik)
            if i % 500 == 0:
                print(f"  {i}/{len(securities)} 件処理", file=sys.stderr)
    except SQLAlchemyError as exc:
        # ⚠ DB 障害は「1銘柄の失敗」ではなく実行全体の問題（ロック・接続断）。
        # 1銘柄だけ飛ばして続けても残りが同じ理由で落ちるだけなので、
        # ループごと抜けて run を閉じる（旧公開 run はそのまま残る）
        logger.warning("財務データを読み出せませんでした", exc_info=True)
        print(f"財務データを読み出せませんでした: {exc}", file=sys.stderr)
        note = f"財務データの読み出しに失敗: {exc}"
        if not _close_failed(session, run_id, note=note):
            print(
                f"run {run_id} を failed で閉じられませんでした。"
                "次の実行の前に状態を確認してください",
                file=sys.stderr,
            )
        return 1

    if not prepared:
        _close_failed(session, run_id, note="1銘柄も計算できなかった")
        print("1銘柄も計算できませんでした", file=sys.stderr)
        return 1

    if failed:
        # ⚠ 欠けた銘柄を除いて計算すると、残った銘柄の Percentile まで変わる。
        # 一部だけ正しい結果を「完成版」として公開しないため、行も書かずに
        # run を閉じる。旧公開 run はそのまま残る
        note = f"{len(failed)}銘柄の計算に失敗した"
        _close_failed(session, run_id, note=note)
        print(
            f"計算できなかった銘柄: {len(failed)} 件。"
            "母集団が欠けると順位が変わるので公開しませんでした",
            file=sys.stderr,
        )
        return 1

    try:
        rows = to_score_rows(score_population(prepared))
    except ValueError as exc:
        # ⚠ 母集団の相対評価で上がる食い違い（同じ cik で入力が違う等。
        # population.py）。**握りつぶさない。** 一部だけ正しい結果を公開すると
        # 画面が黙って誤った順位を出すので、run を失敗として閉じる
        logger.warning("母集団の相対評価に失敗しました", exc_info=True)
        _close_failed(session, run_id, note=f"相対評価に失敗: {exc}")
        print(f"スコアを計算できませんでした: {exc}", file=sys.stderr)
        return 1

    # commit は replace_scores・各状態遷移（リポジトリ層）が行う。ここでは呼ばない
    try:
        written = replace_scores(session, run_id, rows)
        adoption_rows: list[AdoptionRow] = [
            adoption for p in prepared for adoption in p.adoptions
        ]
        adoptions_written = replace_adoptions(session, run_id, adoption_rows)
        mark_validated(session, run_id)
        publish(session, run_id)
    except (SQLAlchemyError, ValueError) as exc:
        # ⚠ ここは4工程を続けて走らせるので、どこで落ちたかによって run が
        # running のまま／validated のまま残る。開いたままの run は次回の実行が
        # 状態を判断できなくなるので、必ず failed で閉じる（旧公開 run は残る）。
        # ⚠ 素の例外を外へ出さない（main の契約。常に終了コードを返す）
        logger.warning("スコアの保存・公開に失敗しました", exc_info=True)
        print(f"スコアを保存・公開できませんでした: {exc}", file=sys.stderr)
        if not _close_failed(session, run_id, note=f"保存・公開に失敗: {exc}"):
            print(
                f"run {run_id} を failed で閉じられませんでした。"
                "次の実行の前に状態を確認してください",
                file=sys.stderr,
            )
        return 1
    print(
        f"スコアを {written} 件保存し（由来 {adoptions_written} 件）、"
        f"run {run_id} を公開しました"
    )
    rotation_count = sum(
        1 for r in rows if r.score_kind == "rotation" and r.final is not None
    )
    multibagger_count = sum(
        1 for r in rows if r.score_kind == "multibagger" and r.final is not None
    )
    if price_snapshot.price_run_id is not None:
        print(
            f"Rotation 算出 {rotation_count}・Multibagger 算出 {multibagger_count}・"
            f"価格 run {price_snapshot.price_run_id}"
            f"（評価日 {price_snapshot.evaluation_date}）"
        )
    else:
        print(
            f"Rotation / Multibagger: 価格 run なし（{price_snapshot.missing_reason}）"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
