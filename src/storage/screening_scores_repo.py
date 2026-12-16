"""スクリーニングスコアの保存と読み出し。

⚠ 読み出すのは**公開中の run のぶんだけ**（market 5-8章「検証を通った完了版
だけを `/screening` に公開する」）。書きかけの run は画面から見えない。
⚠ 並び順の正本は scoring 7-5章。最終スコア降順 → symbol 昇順 →
cik 昇順（NULL は最後）→ id 昇順。算出できなかった行は末尾。
⚠ 日時は naive UTC。commit はこの層が行う。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from fractions import Fraction
from math import gcd

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.storage.models import ScreeningRun, ScreeningScore
from src.storage.screening_runs_repo import ensure_score_writable


@dataclass(frozen=True)
class ScoreRow:
    """1銘柄・1スコア種別ぶんの書き込み内容。"""

    security_id: int
    cik: int | None
    symbol: str
    name: str
    score_kind: str
    status: str
    final: int | None
    # Base Score の丸め前の値（7-5章）。⚠ 保存は `"分子/分母"` の文字列
    # （`base_exact` 列）。分母が 64bit を超えるので整数2列には入らない（2026-09-23）
    base: Fraction | None
    risk_total: int
    growth_score: int | None
    profitability_score: int | None
    soundness_score: int | None
    valuation_score: int | None
    technical_score: int | None
    insufficient_axes: tuple[str, ...]
    not_acquired_axes: tuple[str, ...]
    out_of_scope_axes: tuple[str, ...]


@dataclass(frozen=True)
class StoredScore:
    """読み出した1行。`base` は丸め前の値（7-5章）。"""

    security_id: int
    cik: int | None
    symbol: str
    name: str
    status: str
    final: int | None
    base: Fraction | None
    risk_total: int
    axis_scores: dict[str, int | None]
    insufficient_axes: tuple[str, ...]
    not_acquired_axes: tuple[str, ...]
    out_of_scope_axes: tuple[str, ...]


@dataclass(frozen=True)
class PublishedScores:
    """公開中の run のメタとスコア。**同じ読み取りから作る**。

    ⚠ `finished_at` は run の完了時刻（naive UTC）で、`as_of`（評価の基準日時）
    とは別物。画面の「最終更新」に使う（market 5-8章）。
    """

    run_id: int
    finished_at: datetime | None
    scores: tuple[StoredScore, ...]


def _join(axes: tuple[str, ...]) -> str:
    return ",".join(axes)


def _split(value: str) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(value.split(","))


def _encode_exact(value: Fraction | None) -> str | None:
    """丸め前の値を `"分子/分母"` の文字列にする。

    ⚠ **近似・途中丸めはしない**（7-5章「丸め前の値も保存する」）。
    ⚠ 分母が正・既約であることを**書く前にここで検査する**。DB の CHECK は
    `/` を含むことしか見ない（多倍長の gcd を SQL で書けない）ので、
    崩れた値を書くと読み出し時まで気付けない。
    """
    if value is None:
        return None
    if not isinstance(value, Fraction):
        raise ValueError(f"丸め前の値は Fraction で渡す: {value!r}")
    num, den = value.numerator, value.denominator
    if den <= 0:
        raise ValueError(f"丸め前の値の分母が正でない: {num}/{den}")
    if gcd(num, den) != 1:
        raise ValueError(f"丸め前の値が既約でない: {num}/{den}")
    return f"{num}/{den}"


def _decode_exact(text: str | None) -> Fraction | None:
    """`"分子/分母"` を Fraction へ戻す。形が崩れていれば ValueError。"""
    if text is None:
        return None
    num_text, sep, den_text = text.partition("/")
    if not sep:
        raise ValueError(f"丸め前の値の形が不正: {text!r}")
    return Fraction(int(num_text), int(den_text))


def replace_scores(
    session: Session,
    run_id: int,
    rows: Sequence[ScoreRow],
    *,
    now: datetime | None = None,
) -> int:
    """その run のスコアを丸ごと置き換え、書いた件数を返す。

    ⚠ 部分的に書き足さない。**同じ run を2度計算したら前の結果は捨てる**
    （途中まで古い結果が混ざると、どこで不整合が起きたか特定できない）。
    ⚠ **書けるのは実行中（running）の run だけ。** 許す状態の宣言は
    `screening_runs_repo._SCORE_WRITABLE_FROM`（検査は `ensure_score_writable`）。
    公開中の run へ書けると画面が読んでいる内容が黙って入れ替わり、検証済みの run へ
    書けると**未検証の内容がそのまま公開される**（market 5-8章）。
    ⚠ **存在しない run へも書けない。** 外部キーを張らない方針（models.py）なので、
    孤児行が作れてしまう。ここで止める。
    """
    run = session.get(ScreeningRun, run_id)
    if run is None:
        raise ValueError(f"run が見つからない: {run_id}")
    ensure_score_writable(run)
    stamp = now if now is not None else datetime.now(UTC).replace(tzinfo=None)
    # 検査は削除より前に全行ぶん済ませる（途中の行で落ちたとき、
    # 前の結果を消しただけの状態をセッションに残さない）
    exacts = [_encode_exact(r.base) for r in rows]
    session.execute(
        delete(ScreeningScore).where(ScreeningScore.run_id == run_id)
    )
    session.add_all(
        ScreeningScore(
            run_id=run_id,
            security_id=r.security_id,
            cik=r.cik,
            symbol=r.symbol,
            name=r.name,
            score_kind=r.score_kind,
            status=r.status,
            final=r.final,
            base_exact=exact,
            risk_total=r.risk_total,
            growth_score=r.growth_score,
            profitability_score=r.profitability_score,
            soundness_score=r.soundness_score,
            valuation_score=r.valuation_score,
            technical_score=r.technical_score,
            insufficient_axes=_join(r.insufficient_axes),
            not_acquired_axes=_join(r.not_acquired_axes),
            out_of_scope_axes=_join(r.out_of_scope_axes),
            computed_at=stamp,
        )
        for r, exact in zip(rows, exacts, strict=True)
    )
    session.commit()
    return len(rows)


def record_price_basis(
    session: Session,
    run_id: int,
    *,
    price_run_id: int | None,
    price_as_of: date | None,
) -> None:
    """バリュエーション軸が基準にした価格 run の id と評価日を run へ記録する（F8）。

    ⚠ **書けるのは実行中（running）の run だけ。** `replace_scores` と同じ検査
    （`ensure_score_writable`）を使う。検証済み・公開中の run へ書くと、
    検証を通った内容が黙って入れ替わる（market 5-8章）。
    ⚠ **存在しない run へも書けない。** 外部キーを張らない方針（models.py）なので、
    ここで止める。
    ⚠ 価格 run が無い・未完了のときは `price_run_id=None`・`price_as_of=None` を
    そのまま記録する（F5。スコア run 自体は止めない）。
    """
    run = session.get(ScreeningRun, run_id)
    if run is None:
        raise ValueError(f"run が見つからない: {run_id}")
    ensure_score_writable(run)
    run.price_run_id = price_run_id
    run.price_as_of = price_as_of
    session.commit()


def read_published(
    session: Session, *, score_kind: str
) -> PublishedScores | None:
    """公開中の run のメタとスコアを、**1回の読み取り**でまとめて返す。

    ⚠ run の特定・完了日時・スコアを別々の文で読まない。別々にすると、その間に
    `publish()` が走ったとき **run A のスコアへ run B の完了日時**を並べて
    表示できてしまう（利用者が古い評価を最新と誤認する）。
    ⚠ 公開 run が無ければ None。run はあってもその種別のスコアが無ければ
    `scores` が空の `PublishedScores` を返す（この2つは別の状態）。
    """
    # 公開 run を左外部結合の左に置く。スコアが1件も無い公開 run も1行返るので、
    # 「公開 run が無い」と「公開 run はあるが空」を取り違えない。
    rows = session.execute(
        select(ScreeningRun.id, ScreeningRun.finished_at, ScreeningScore)
        .outerjoin(
            ScreeningScore,
            (ScreeningScore.run_id == ScreeningRun.id)
            & (ScreeningScore.score_kind == score_kind),
        )
        .where(ScreeningRun.status == "published")
    ).all()
    if not rows:
        return None
    run_id, finished_at = rows[0][0], rows[0][1]
    return PublishedScores(
        run_id=run_id,
        finished_at=finished_at,
        scores=_sorted_stored(
            [row[2] for row in rows if row[2] is not None]
        ),
    )


def list_published_scores(
    session: Session, *, score_kind: str
) -> tuple[StoredScore, ...]:
    """公開中の run のスコアを、7-5章の並び順で返す。

    ⚠ 完了日時もあわせて要るときは `read_published` を使う（別々に読むと
    スコアと日時が別 run 由来になりうる）。
    """
    published = read_published(session, score_kind=score_kind)
    if published is None:
        return ()
    return published.scores


def _sorted_stored(rows: Sequence[ScreeningScore]) -> tuple[StoredScore, ...]:
    """DB の行を 7-5章の並び順に整えて読み出し用の型へ移す。"""

    def _sort_key(row: ScreeningScore) -> tuple[int, int, str, int, int]:
        # 算出できなかった行を末尾へ（第1キー）。以降は 7-5章の順。
        unscorable = 1 if row.final is None else 0
        descending = -(row.final or 0)
        cik_missing_last = row.cik if row.cik is not None else 2**62
        return (unscorable, descending, row.symbol, cik_missing_last, row.id)

    return tuple(
        StoredScore(
            security_id=row.security_id,
            cik=row.cik,
            symbol=row.symbol,
            name=row.name,
            status=row.status,
            final=row.final,
            base=_decode_exact(row.base_exact),
            risk_total=row.risk_total,
            axis_scores={
                "growth": row.growth_score,
                "profitability": row.profitability_score,
                "soundness": row.soundness_score,
                "valuation": row.valuation_score,
                "technical": row.technical_score,
            },
            insufficient_axes=_split(row.insufficient_axes),
            not_acquired_axes=_split(row.not_acquired_axes),
            out_of_scope_axes=_split(row.out_of_scope_axes),
        )
        for row in sorted(rows, key=_sort_key)
    )


@dataclass(frozen=True)
class ScoreHistoryPoint:
    """スコア推移の1点（計画 H5）。"""

    price_as_of: date
    run_id: int
    final: int | None


def score_history(
    session: Session, *, symbol: str, score_kind: str
) -> tuple[ScoreHistoryPoint, ...]:
    """`price_as_of` ごとに1点のスコア推移を、古い順で返す（計画 H5）。

    ⚠ run は削除されず `published` から `validated` へ降格されるだけなので、
    過去に公開されていた run も含めて履歴として読める（`running`・`failed` は除く）。
    ⚠ 同じ価格日で `scores` を再実行した run が複数あるとき、**`run_id` が
    最大の1行だけ**を残す（重ねて描くと同じ価格日に複数点が並んでしまう）。
    """
    rows = session.execute(
        select(ScreeningRun.id, ScreeningRun.price_as_of, ScreeningScore.final)
        .join(ScreeningScore, ScreeningScore.run_id == ScreeningRun.id)
        .where(
            ScreeningRun.status.in_(("published", "validated")),
            ScreeningRun.price_as_of.is_not(None),
            ScreeningScore.symbol == symbol,
            ScreeningScore.score_kind == score_kind,
        )
    ).all()

    latest_by_date: dict[date, tuple[int, int | None]] = {}
    for run_id, price_as_of, final in rows:
        assert price_as_of is not None  # WHERE 句で除外済み（mypy 向け）
        current = latest_by_date.get(price_as_of)
        if current is None or run_id > current[0]:
            latest_by_date[price_as_of] = (run_id, final)

    return tuple(
        ScoreHistoryPoint(price_as_of=price_as_of, run_id=run_id, final=final)
        for price_as_of, (run_id, final) in sorted(latest_by_date.items())
    )
