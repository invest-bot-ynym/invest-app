"""財務の事実の読み書き。naive UTC への変換はここだけ。

同じ (cik, taxonomy, tag, unit, end, qtrs, accn) は2度入れない。
何度走らせても結果が同じになる（dividends の dedup_key と同じ考え方）。
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from src.storage.models import AnalysisFact, FinancialFact

_IDENTITY = (
    FinancialFact.cik,
    FinancialFact.taxonomy,
    FinancialFact.tag,
    FinancialFact.unit,
    FinancialFact.end,
    FinancialFact.qtrs,
    FinancialFact.accn,
)

# identity の組。⚠ **一意制約 `uq_financial_facts_identity` と同じ並びにする。**
# ずれると重複判定をすり抜けた行が DB 側で IntegrityError になり、バッチごと落ちる
_Key = tuple[int, str, str, str, date, int, str]

# SQLite のバインド変数の上限（SQLITE_MAX_VARIABLE_NUMBER の既定値 32766）から逆算する。
# 存在確認クエリは 1件あたり len(_IDENTITY) 個のバインド変数を消費するため、
# 上限を超えないようこのサイズでチャンクに分割して問い合わせる。
# 実データでは Assets が 5,649社、StockholdersEquity が 5,518社を返し、
# 分割しないと1回のクエリで 32,766 を超えて OperationalError になる。
_CHUNK_SIZE = 32000 // len(_IDENTITY)


@dataclass(frozen=True)
class FactInput:
    """`add_facts` が受ける1行。⚠ 期間の正本は `(end, qtrs)`（設計 6-0節）。

    ⚠ 取得経路（frames / FSDS）の型をそのまま受けない。
    経路ごとの都合（`FrameFact.frame` / `FsdsFact.adsh`）を storage へ持ち込むと、
    経路を1本にした意味が無くなる。
    """

    cik: int
    taxonomy: str
    tag: str
    unit: str
    end: date
    qtrs: int
    val: int
    accn: str
    start: date | None = None
    scale: int = 1


@dataclass(frozen=True)
class FactConflict:
    """同じ identity なのに値が違った1件。

    ⚠ **identity の7項目すべてと、新旧の値を持つ。**
    これが無いと行を一意に特定できず、「倍率を変えたせい」なのか
    「SEC が同じ accn で値を差し替えた」のかも区別できない。
    利用者に削除を案内するなら、何を消すのかを示せなければならない。
    """

    cik: int
    taxonomy: str
    tag: str
    unit: str
    end: date
    qtrs: int
    accn: str
    stored_val: int
    stored_scale: int
    incoming_val: int
    incoming_scale: int


@dataclass(frozen=True)
class AddFactsResult:
    """追加した件数と、既にあって飛ばした件数。

    ⚠ **`conflicts` は「同じ identity なのに値が違う」行。**
    identity（cik/taxonomy/tag/unit/end/qtrs/accn）は1つの提出の1つの事実を指すので、
    値が変わるのは**こちらの表現を変えたとき**（倍率の導入など）か、
    SEC が同じ accn で値を差し替えたときしかない。どちらも黙って
    「既存」として飛ばすと、**古い表現の行が直らないまま残る。**
    2026-08-24 の倍率導入では、これが無かったため EPS の行を手で消す必要があった。
    """

    new_count: int
    skipped_count: int
    conflicts: tuple[FactConflict, ...] = ()


def _now_naive_utc(now: datetime | None) -> datetime:
    """naive は UTC とみなす（instruments_repo と同じ規約）。"""
    aware = now or datetime.now(UTC)
    if aware.tzinfo is None:
        return aware
    return aware.astimezone(UTC).replace(tzinfo=None)


def _key(fact: FactInput) -> _Key:
    return (
        fact.cik,
        fact.taxonomy,
        fact.tag,
        fact.unit,
        fact.end,
        fact.qtrs,
        fact.accn,
    )


def _existing_values(
    session: Session, keys: set[_Key]
) -> dict[_Key, tuple[int, int]]:
    """既に保存済みのキーと、その値（val, scale）を返す。

    ⚠ **値も一緒に取る。** キーの有無だけを見ると、倍率や表現を変えたあとに
    再取得しても「既存」として飛ばされ、古い行が直らない。
    バインド変数の上限を超えないよう分割して問い合わせる。
    """
    found: dict[_Key, tuple[int, int]] = {}
    ordered = list(keys)
    for start in range(0, len(ordered), _CHUNK_SIZE):
        chunk = ordered[start : start + _CHUNK_SIZE]
        rows = session.execute(
            select(*_IDENTITY, FinancialFact.val, FinancialFact.scale).where(
                tuple_(*_IDENTITY).in_(chunk)
            )
        ).all()
        for row in rows:
            found[tuple(row[: len(_IDENTITY)])] = (row[-2], row[-1])
    return found


def add_facts(
    session: Session,
    facts: tuple[FactInput, ...],
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> AddFactsResult:
    """既にある事実は飛ばす。投入の中の重複も1件に畳む。

    ⚠ **同じ identity で値が違うものは「既存」で済ませず、conflicts に出す。**
    黙って飛ばすと、こちらの表現を変えて取り直しても古い行が残る。

    `commit=False` なら commit せず flush までにする（呼び出し側が、提出メタ・株式数と
    同じ保存点の中で入れ、conflicts があれば戻せるように。毎日の取り込み）。
    """
    if not facts:
        return AddFactsResult(new_count=0, skipped_count=0)

    keys = {_key(fact) for fact in facts}
    existing = _existing_values(session, keys)

    stamp = _now_naive_utc(now)
    # ⚠ key -> (val, scale) で持つ。集合にすると、同じ投入の中に同じ identity で
    # 値が違う行があっても、後続が黙って捨てられて気づけない
    seen: dict[_Key, tuple[int, int]] = {}
    rows = []
    conflicts: list[FactConflict] = []

    def _conflict(fact: FactInput, stored: tuple[int, int]) -> FactConflict:
        return FactConflict(
            cik=fact.cik,
            taxonomy=fact.taxonomy,
            tag=fact.tag,
            unit=fact.unit,
            end=fact.end,
            qtrs=fact.qtrs,
            accn=fact.accn,
            stored_val=stored[0],
            stored_scale=stored[1],
            incoming_val=fact.val,
            incoming_scale=fact.scale,
        )

    for fact in facts:
        key = _key(fact)
        incoming = (fact.val, fact.scale)
        if key in seen:
            # 同じ投入の中の重複。同値なら畳むだけ、異値なら人が見るべき
            if seen[key] != incoming:
                conflicts.append(_conflict(fact, seen[key]))
            continue
        if key in existing:
            stored = existing[key]
            if stored != incoming:
                # 同じ提出の同じ事実なのに値が違う。表現を変えたか、
                # SEC が同じ accn で差し替えたか。どちらも人が見るべき
                conflicts.append(_conflict(fact, stored))
            # ⚠ 既存キーも seen へ入れる。入れないと、同じ投入に同じ行が
            # 複数あったときに同じ conflict を何度も報告する。
            # 入れるのは**今回の値**——同じ値が再び来たら単なる重複として畳み、
            # 違う値が来たら投入の中の食い違いとして別に報告するため
            seen[key] = incoming
            continue
        seen[key] = incoming
        rows.append(
            FinancialFact(
                cik=fact.cik,
                taxonomy=fact.taxonomy,
                tag=fact.tag,
                unit=fact.unit,
                start=fact.start,
                end=fact.end,
                qtrs=fact.qtrs,
                val=fact.val,
                scale=fact.scale,
                accn=fact.accn,
                fetched_at=stamp,
            )
        )
    session.add_all(rows)
    if commit:
        session.commit()
    else:
        session.flush()
    return AddFactsResult(
        new_count=len(rows),
        skipped_count=len(facts) - len(rows),
        conflicts=tuple(conflicts),
    )


@dataclass(frozen=True, kw_only=True)
class AnalysisFactInput(FactInput):
    """`add_analysis_facts` が受ける 1 行。`FactInput` に、提出日（companyfacts の `filed`）と様式を足したもの。"""

    filed: date
    form: str


_ANALYSIS_IDENTITY = (
    AnalysisFact.cik,
    AnalysisFact.taxonomy,
    AnalysisFact.tag,
    AnalysisFact.unit,
    AnalysisFact.end,
    AnalysisFact.qtrs,
    AnalysisFact.accn,
)  # ⚠ 一意制約 `uq_analysis_facts_identity` と同じ並び。`_key` とも同じ


def _existing_analysis_values(
    session: Session, keys: set[_Key]
) -> dict[_Key, tuple[int, int]]:
    """`analysis_facts` に既にあるキーと値（val, scale）。バインド変数の上限を超えないよう分割して問い合わせる。"""
    found: dict[_Key, tuple[int, int]] = {}
    ordered = list(keys)
    for start in range(0, len(ordered), _CHUNK_SIZE):
        chunk = ordered[start : start + _CHUNK_SIZE]
        rows = session.execute(
            select(*_ANALYSIS_IDENTITY, AnalysisFact.val, AnalysisFact.scale).where(
                tuple_(*_ANALYSIS_IDENTITY).in_(chunk)
            )
        ).all()
        for row in rows:
            found[tuple(row[: len(_ANALYSIS_IDENTITY)])] = (row[-2], row[-1])
    return found


def add_analysis_facts(
    session: Session,
    facts: tuple[AnalysisFactInput, ...],
    *,
    now: datetime | None = None,
    commit: bool = True,
) -> AddFactsResult:
    """`analysis_facts` に入れる。`add_facts` と同じ規則（既にある事実は飛ばす・投入の中の重複は 1 件に畳む・
    同じ鍵で値が違うものは入れずに `conflicts` に出す）。`commit=False` なら flush まで。
    """
    if not facts:
        return AddFactsResult(new_count=0, skipped_count=0)

    existing = _existing_analysis_values(session, {_key(fact) for fact in facts})
    stamp = _now_naive_utc(now)
    seen: dict[_Key, tuple[int, int]] = {}
    rows: list[AnalysisFact] = []
    conflicts: list[FactConflict] = []

    def _conflict(fact: AnalysisFactInput, stored: tuple[int, int]) -> FactConflict:
        return FactConflict(
            cik=fact.cik, taxonomy=fact.taxonomy, tag=fact.tag, unit=fact.unit, end=fact.end,
            qtrs=fact.qtrs, accn=fact.accn, stored_val=stored[0], stored_scale=stored[1],
            incoming_val=fact.val, incoming_scale=fact.scale,
        )  # fmt: skip

    for fact in facts:
        key = _key(fact)
        incoming = (fact.val, fact.scale)
        if key in seen:
            if seen[key] != incoming:
                conflicts.append(_conflict(fact, seen[key]))
            continue
        if key in existing:
            if existing[key] != incoming:
                conflicts.append(_conflict(fact, existing[key]))
            seen[key] = incoming
            continue
        seen[key] = incoming
        rows.append(
            AnalysisFact(
                cik=fact.cik, taxonomy=fact.taxonomy, tag=fact.tag, unit=fact.unit, start=fact.start,
                end=fact.end, qtrs=fact.qtrs, val=fact.val, scale=fact.scale, accn=fact.accn,
                fetched_at=stamp, filed=fact.filed, form=fact.form,
            )  # fmt: skip
        )
    session.add_all(rows)
    if commit:
        session.commit()
    else:
        session.flush()
    return AddFactsResult(
        new_count=len(rows), skipped_count=len(facts) - len(rows), conflicts=tuple(conflicts)
    )


def count_facts(session: Session) -> int:
    """保存済みの事実の件数。取り込みバッチの報告に使う。"""
    return session.scalar(select(func.count()).select_from(FinancialFact)) or 0
