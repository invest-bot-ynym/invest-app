"""スクリーニング run の状態遷移（設計
docs/specs/2026-08-14-phase3-market-data-design.md 5-8章）。

⚠ 状態は running → validated → published / failed の一方向。
**検証を通っていない run は公開しない**（書きかけを画面へ見せないため）。
⚠ **どの状態から遷移してよいかは `_ALLOWED_FROM` が正**。各関数はそこを参照する。
⚠ 日時は naive UTC。commit はこの層が行う（既存リポジトリと同じ作法）。
"""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.storage.models import ScreeningRun

# 状態遷移で許す「遷移前の状態」。⚠ **新しい遷移を足したらここへ書く。**
# 関数ごとに個別の if で検査していたため、関数を足すたびに検査が抜けた
# （replace_scores・mark_failed。2026-09-17）。許す状態の宣言はこの1箇所に置く。
_ALLOWED_FROM: dict[str, frozenset[str]] = {
    "validated": frozenset({"running"}),
    "published": frozenset({"validated"}),
    "failed": frozenset({"running", "validated"}),
}

# スコアの書き込みを許す run の状態。状態遷移ではないので上の表とは分けるが、
# 「どの状態を許すか」を1箇所で宣言する点は同じ。
# ⚠ validated を含めない。検証後に中身を差し替えると、**未検証の内容が公開される**。
_SCORE_WRITABLE_FROM: frozenset[str] = frozenset({"running"})

# 状態の表示名。どの検査でも同じ書式のエラー文にするため1箇所に置く。
_STATUS_LABELS: dict[str, str] = {
    "running": "実行中",
    "validated": "検証済み",
    "published": "公開中",
    "failed": "失敗",
}

# 遷移先ごとの操作名。エラー文の「〜だけ○○できる」に入る。
_TRANSITION_ACTIONS: dict[str, str] = {
    "validated": "検証済みにできる",
    "published": "公開できる",
    "failed": "失敗として閉じられる",
}


def _label(status: str) -> str:
    return _STATUS_LABELS.get(status, status)


def _require_status(
    run: ScreeningRun, allowed: frozenset[str], *, action: str, advice: str = ""
) -> None:
    """許す状態でなければ ValueError にする。検査の実体はここだけ。"""
    if run.status in allowed:
        return
    names = "／".join(_label(status) for status in sorted(allowed))
    raise ValueError(
        f"{names}の run だけ{action}"
        f"（run {run.id} は現在 {_label(run.status)}）{advice}"
    )


def _require_transition(run: ScreeningRun, *, to: str) -> None:
    """`to` へ遷移してよい状態かを `_ALLOWED_FROM` に照らして確かめる。"""
    _require_status(run, _ALLOWED_FROM[to], action=_TRANSITION_ACTIONS[to])


def ensure_score_writable(run: ScreeningRun) -> None:
    """その run へスコアを書き込んでよいかを確かめる（screening_scores_repo 用）。

    ⚠ 許す状態は `_SCORE_WRITABLE_FROM` が正。検証済み・公開中の run へ書くと、
    検証を通った内容が黙って入れ替わる（market 5-8章）。
    """
    _require_status(
        run,
        _SCORE_WRITABLE_FROM,
        action="スコアを書き換えられる",
        advice="。新しい run を作ってから書き、検証を通して公開すること",
    )


def _now(now: datetime | None) -> datetime:
    if now is not None:
        return now
    return datetime.now(UTC).replace(tzinfo=None)


def _get(session: Session, run_id: int) -> ScreeningRun:
    run = session.get(ScreeningRun, run_id)
    if run is None:
        raise ValueError(f"run が見つからない: {run_id}")
    return run


def start_run(
    session: Session,
    *,
    as_of: datetime,
    rule_version: str,
    now: datetime | None = None,
) -> int:
    """running の run を1つ作り、その id を返す。"""
    run = ScreeningRun(
        as_of=as_of,
        status="running",
        rule_version=rule_version,
        started_at=_now(now),
    )
    session.add(run)
    session.commit()
    return run.id


def mark_validated(
    session: Session, run_id: int, *, now: datetime | None = None
) -> None:
    """running の run を検証済みにする。許す状態は `_ALLOWED_FROM` が正。"""
    run = _get(session, run_id)
    _require_transition(run, to="validated")
    run.status = "validated"
    run.finished_at = _now(now)
    session.commit()


def mark_failed(
    session: Session, run_id: int, *, note: str, now: datetime | None = None
) -> None:
    """開いたままの run を失敗として閉じる。理由は note に残す。

    ⚠ **公開中の run は閉じられない**（許す状態は `_ALLOWED_FROM` が正）。
    閉じられると、公開済みの結果が画面から丸ごと消える。とくに `publish()` の
    commit が結果不明のまま例外になった経路で、実際には成功した公開を消しかねない。
    """
    run = _get(session, run_id)
    _require_transition(run, to="failed")
    run.status = "failed"
    run.note = note
    run.finished_at = _now(now)
    session.commit()


def publish(session: Session, run_id: int, *, now: datetime | None = None) -> None:
    """検証を通った run を公開する。前の公開 run は validated へ降ろす。

    許す状態は `_ALLOWED_FROM` が正。
    """
    run = _get(session, run_id)
    _require_transition(run, to="published")
    previous = (
        session.execute(select(ScreeningRun).where(ScreeningRun.status == "published"))
        .scalars()
        .all()
    )
    for old in previous:
        old.status = "validated"
    # ⚠ 降格を先に DB へ反映しないと、部分ユニークインデックスに触れる。
    session.flush()
    run.status = "published"
    run.finished_at = _now(now)
    session.commit()


def published_run_id(session: Session) -> int | None:
    """公開中の run の id。無ければ None。

    ⚠ **本番の経路からは呼ばない**（2026-09-17。下の `published_run_finished_at`
    と同じ理由）。**残してあるのはテストが状態遷移を1つずつ確かめるため。**
    """
    return session.execute(
        select(ScreeningRun.id).where(ScreeningRun.status == "published")
    ).scalar_one_or_none()


def published_run_finished_at(session: Session) -> datetime | None:
    """公開中の run が完了した日時（naive UTC）。無ければ None。

    ⚠ 画面の「最終更新」に使う。正本は market 5-8章
    「画面には**データ源ごとの基準日時と、最後に成功した日時**を出す」。
    ⚠ `as_of`（評価の基準日時）とは別物。こちらは**計算が終わった時刻**である。

    ⚠ **本番の経路からは呼ばない**（2026-09-17 に明記）。
    **スコアと完了日時は `screening_scores_repo.read_published` で1回にまとめて読む。**
    別々に読むと、その間に公開 run が切り替わったとき
    **別の run の日時を並べてしまう**（3b-5 の最終ゲートで実際に指摘された型）。
    ⚠ **残してあるのはテストが個別に確かめるため**で、
    `src/` から使うと上の危険が戻る。
    """
    return session.execute(
        select(ScreeningRun.finished_at).where(ScreeningRun.status == "published")
    ).scalar_one_or_none()
