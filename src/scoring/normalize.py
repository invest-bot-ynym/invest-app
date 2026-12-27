"""正規化の統合（3b-1 の完了条件。設計 4-1章全体）。

1銘柄 × 1指標入力について、Provider から候補を集め、
正規化済みの TTM / FY / 残高と由来を返す。
指標の計算・スコア化はしない（3b-2 以降）。
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from src.scoring.balances import select_balance
from src.scoring.periods import (
    grid_index,
    is_consecutive_on_grid,
    is_full_year,
    is_quarter,
    windows_comparable_on_grid,
)
from src.scoring.point_in_time import CandidateFact, SelectionStatus, select_fact
from src.scoring.provenance import (
    AdoptedFact,
    BalanceValue,
    QuarterValue,
    SourceKind,
    TtmValue,
    check_scale,
    check_val,
)
from src.scoring.q4_derivation import PeriodInput, resolve_q4
from src.scoring.rescale import (
    RescaleOverflow,
    check_int64_result,
    common_scale,
    rescaled_quarter,
)
from src.scoring.tag_selection import SPECS, MetricInputSpec, Quarterization, fix_tag
from src.scoring.values import Available, Missing, MissingKind, NotAcquired
from src.scoring.ytd_quarterize import quarterize


class FactsProvider(Protocol):
    def candidates(
        self, *, taxonomy: str, tag: str, unit: str
    ) -> Sequence[CandidateFact]: ...



@dataclass(frozen=True)
class FyValue:
    """FY（通年）1本。val は scale 倍整数（実額 = val / scale）。

    期間の正本は `(end, qtrs, fye_month)`（設計 6-0節・計画 F7）。
    `start` は旧経路のための参考値で、方式B の行では `None` になる。
    fye_month は決算期末グリッドの月（1..12）。

    ⚠ 値の妥当性を `__post_init__` で守る（`QuarterValue` / `BalanceValue` と同じ形）。
    これが無いと `FyValue(scale=0)` が作れてしまい、そこから作った `MetricInput` が
    後段の比率計算でゼロ除算になる（2026-09-11 の pl 第2周で指摘）。
    """

    start: date | None
    end: date
    qtrs: int
    fye_month: int
    val: int
    scale: int
    fact: AdoptedFact

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        # FyValue は通年1本という意味なので、通年でない期間は作らせない
        if not is_full_year(self.qtrs):
            raise ValueError(f"FyValue の qtrs は 4 にしてください: {self.qtrs}")
        # グリッドの月が範囲外だと期間の判定そのものが成り立たない
        # （`QuarterValue.__post_init__` と同じ検査。B-1 のレビュー R19）
        if not 1 <= self.fye_month <= 12:
            raise ValueError(f"fye_month は 1〜12 にしてください: {self.fye_month}")


@dataclass(frozen=True)
class NormalizedPeriodMetric:
    metric: str
    adopted_tag: str | None
    current_ttm: Available[TtmValue] | Missing | NotAcquired
    prior_ttm: Available[TtmValue] | Missing | NotAcquired
    window_comparable: bool | None
    # 採用しなかった候補の記録（4-1-3章 手順6）。quarterize の rejected と、
    # frames 経路で選択に失敗した期間（selection_status 付き）をここへ集める
    rejected: tuple[str, ...] = ()


@dataclass(frozen=True)
class NormalizedFyMetric:
    metric: str
    adopted_tag: str | None
    latest_fy: Available[FyValue] | Missing
    prior_fy: Available[FyValue] | Missing


def _select_periods(
    candidates: Sequence[CandidateFact],
    *,
    tag: str,
    as_of: datetime,
    qtrs_ok: Callable[[int], bool],
) -> tuple[list[CandidateFact], list[str]]:
    """期間ごとに point-in-time 選択を行う（設計 4-1-5章）。

    候補の絞り込みは**期間の正本である `qtrs` だけ**で行う（設計 6-0節）。
    ⚠ B-2 で `CandidateFact.qtrs` が必須になったので、`start` と日数
    （旧 `length_ok`）で見る二本立ては畳んだ。方式B（FSDS 形）の行は `start` が
    常に `None` で、日数では期間を測れない。
    ⚠ instant 行（`qtrs == 0`）は `qtrs_ok`（`is_quarter` / `is_full_year`）が
    どちらも False を返すのでここで落ちる。

    四半期・FY の呼び分けは、呼び出し側が `qtrs_ok`（`is_quarter` /
    `is_full_year`）を差し替えて行う。選択に失敗した期間はタグ名・期間・
    selection_status を含む文字列で rejected へ記録する
    （統合側の監査 `any("Revenues" in r for r in result.rejected)` が効くように。B-3）。

    end が as_of より後の期間は上の判別を満たしていても選択対象にしない
    （FY 経路・TTM 経路の両方で共通に適用する。acceptance が as_of 以前でも
    end が未来なら「まだ終わっていない期間」であり採用しない。`qtrs_ok` を
    満たさない期間と同じ扱いで rejected には載せず黙って外す）。
    """
    # キーは (end, qtrs) の2つ組＝期間の正本そのもの（設計 6-0節）。
    # 第1要素を end にする（並び順を従来どおり期末順に保つため）
    periods: dict[tuple[date, int], list[CandidateFact]] = {}
    for c in candidates:
        if not qtrs_ok(c.qtrs):
            continue
        if c.end > as_of.date():
            continue
        periods.setdefault((c.end, c.qtrs), []).append(c)

    selected: list[CandidateFact] = []
    rejected: list[str] = []
    for (end, qtrs), group in sorted(periods.items()):
        selection = select_fact(group, as_of=as_of)
        if selection.status is SelectionStatus.SELECTED and selection.fact is not None:
            selected.append(selection.fact)
        else:
            # 方式B は start が無いので `..`（start..end）形式にできない
            rejected.append(f"{tag} end={end} qtrs={qtrs}: {selection.status.value}")
    return selected, rejected


def _reported_quarters(
    selected: Sequence[CandidateFact], *, fye_month: int
) -> list[QuarterValue]:
    """採用 fact を REPORTED_3M の QuarterValue にする（由来1件）。

    期間の正本は `(end, qtrs)`（設計 6-0節）。呼び出し側が四半期長で絞った
    fact だけを渡す約束なので、ここで組む四半期は `qtrs=1`（四半期単独）。
    `fye_month` は会社ごとの決算期末グリッドの月で、最初の1本を組むときは
    外から与えるしかない（計画 D5）。
    """
    quarters: list[QuarterValue] = []
    for fact in selected:
        # 時点値（残高）は期間経路の対象外。方式B では start が無いので qtrs で
        # 判別する（設計 6-0節。B-2 で qtrs が必須になり、start を見る旧経路は
        # 畳んだ）
        if fact.qtrs == 0:
            raise ValueError(
                f"期間指標の採用 fact が時点値です: {fact.tag} end={fact.end}"
            )
        acceptance = fact.acceptance
        if acceptance is None:
            raise ValueError(
                f"期間指標の採用 fact に acceptance がありません: {fact.tag} end={fact.end}"
            )
        origin = AdoptedFact(
            tag=fact.tag, unit=fact.unit, accn=fact.accn,
            start=fact.start, end=fact.end, acceptance=acceptance,
            qtrs=1,  # 由来の期間も四半期単独。値と由来で期間の表現を揃える
        )
        quarters.append(
            QuarterValue(
                end=fact.end, qtrs=1, fye_month=fye_month,
                val=fact.val, scale=fact.scale,
                source_kind=SourceKind.REPORTED_3M, inputs=(origin,),
            )
        )
    return quarters


def _quarters_before_fy_end(
    ordered: Sequence[QuarterValue], fy_end: date, *, fye_month: int,
) -> tuple[QuarterValue, QuarterValue, QuarterValue] | None:
    """FY の期末から決算期末グリッドを遡って Q1〜Q3 を拾う（設計 12-7-3章）。

    旧実装は「start が FY の start と同じ四半期」を Q1 として探し、整列順で
    2本進めて Q2・Q3 としていた。start が無くなった（設計 6-0節）ので、
    FY の end からグリッド上の1つ前の点を3回たどる（同じ年度の Q3・Q2・Q1 が
    順に出る）。3本揃わなければ `None`。

    ⚠ `qtrs=1` の四半期だけを材料にする（累計値を Q1〜Q3 に混ぜない）。
    ⚠ グリッドの月が違う四半期は材料にしない（決算期の変更をまたいで
    Q4 を導出しない。設計 12-7-2 (1)(B)）。
    """
    chain: list[QuarterValue] = []
    next_end = fy_end
    for _ in range(3):
        prev = next(
            (
                q
                for q in reversed(ordered)
                if is_quarter(q.qtrs)
                and q.fye_month == fye_month
                and is_consecutive_on_grid(q.end, next_end, fye_month=fye_month)
            ),
            None,
        )
        if prev is None:
            return None
        chain.append(prev)
        next_end = prev.end
    q3, q2, q1 = chain
    return q1, q2, q3


def _with_derived_q4(
    quarters: Sequence[QuarterValue],
    fy_facts: Sequence[CandidateFact],
    *,
    fye_month: int,
) -> tuple[list[QuarterValue], list[str]]:
    """FY と Q1〜Q3 が揃えば導出 Q4 を足す（4-1-12章 手順9）。

    end 単位で重複排除し、報告値を優先する（B-4）。既に quarters にある end と
    同じ end へ導出結果を重ねると `TtmValue.__post_init__` の
    `len(set(ends)) != 4` で落ちるので、報告 Q4 がある期間には足さない。
    報告値優先そのものは `resolve_q4`（Task 11）が関数として固定する。

    ⚠ 呼び出し側の約束: quarters は REPORTED_3M（単一由来）で渡すこと。
    Q1〜Q3 の由来を `q.inputs[0]` から取るため、複数由来の QuarterValue を
    混ぜて渡すと由来が壊れる（`_quarters_for_tag` は `_reported_quarters` の
    結果をそのまま渡す。2026-09-01 pl）。

    `_select_periods` と同じ流儀で `(quarters, rejected)` のタプルを返す
    （`resolve_q4` が `Missing` を返した理由・FY の期間・detail を rejected へ
    書き加える。正常経路の戻り値・挙動は変えない。一貫性対応・2026-09-07）。

    ⚠ `resolve_q4` が報告 Q4 を不整合と判定した（`Missing` を返した）ときは、
    その報告 Q4 を戻り値から取り除く。導出値では埋め直さない（矛盾を
    隠さないため。その期間は欠損のまま）。取り除くのは `reported_q4 is not
    None` のとき（報告 Q4 が無く導出へ進んだ場合の挙動は変えない）。
    """
    ordered = sorted(quarters, key=lambda q: q.end)
    existing_ends = {q.end for q in ordered}

    result = list(quarters)
    rejected: list[str] = []
    for fy in fy_facts:
        found = _quarters_before_fy_end(ordered, fy.end, fye_month=fye_month)
        if found is None:
            continue
        q1, q2, q3 = found

        period_inputs = [
            PeriodInput(
                tag=q.inputs[0].tag, unit=q.inputs[0].unit, scale=q.scale,
                end=q.end, qtrs=q.qtrs, fye_month=q.fye_month, val=q.val,
                accn=q.inputs[0].accn, acceptance=q.inputs[0].acceptance,
            )
            for q in (q1, q2, q3)
        ]
        fy_acceptance = fy.acceptance
        if fy_acceptance is None:
            raise ValueError(
                f"FY fact に acceptance がありません: {fy.tag} end={fy.end}"
            )
        reported_q4 = next((q for q in ordered if q.end == fy.end), None)
        resolved = resolve_q4(
            reported_q4=reported_q4,
            fy=PeriodInput(
                tag=fy.tag, unit=fy.unit, scale=fy.scale,
                # FY 経路の候補は `is_full_year` で絞ってあるので通年（qtrs=4）
                end=fy.end, qtrs=4, fye_month=fye_month, val=fy.val,
                accn=fy.accn, acceptance=fy_acceptance,
            ),
            q1=period_inputs[0], q2=period_inputs[1], q3=period_inputs[2],
        )
        if not isinstance(resolved, Available):
            rejected.append(f"{fy.tag} FY end={fy.end}: {resolved.detail}")
            if reported_q4 is not None:
                # 不整合と判定された報告 Q4 を残さない。導出値では埋め直さず
                # (矛盾を隠さない)、その期間は欠損のままにする
                result = [q for q in result if q.end != fy.end]
            continue
        if fy.end in existing_ends:
            continue  # 報告値が既にある。重複 end を作らない（B-4）
        result.append(resolved.value)
    return result, rejected


def _build_ttm(
    quarters: Sequence[QuarterValue], adopted_tag: str, *, fye_month: int,
) -> Available[TtmValue] | Missing:
    """4本の QuarterValue を TtmValue へまとめる。scale は窓の4本で揃える。

    quarters は end 昇順で4本渡すこと（呼び出し側の約束。`TtmValue` の
    `__post_init__` が厳密昇順・本数・タグ整合を検査する）。

    ⚠ 4本のグリッドが揃っていることは、`TtmValue` を作る前にここで検査する。
    `TtmValue.__post_init__` は混在を `ValueError` で拒否するので（設計
    12-7-2 (1)(B)）、そのまま渡すと例外が呼び出し側へ漏れる。データの性質で
    組めないだけなので `Missing(DATA_INSUFFICIENT)` へ落とす。

    四半期単独（qtrs=1）でない値が混ざった窓も同じ扱い。TTM を組める条件は
    連続4点のそれぞれに qtrs=1 の値が在ることなので（設計 12-7-3章）、
    半期や累計が混ざった窓は TTM ではない。

    ⚠ scale が混在しても棄却しない。窓の4本の共通 scale（LCM）へ揃えてから
    合計する（設計 7-4節。方式B は行ごとに scale が変わるので、一致を要求すると
    棄却が常時発動する）。揃えた結果 64bit を超えたら、その TTM だけを
    `? データ不足` にする（行を捨てるのではない）。
    """
    if not all(is_quarter(q.qtrs) for q in quarters):
        return Missing(MissingKind.DATA_INSUFFICIENT, "not_single_quarter")
    # ⚠ 空の窓はここで弾かれる（`common_scale` は空の列を ValueError にするので、
    # 下の再スケールへ空のまま進ませない）
    if {q.fye_month for q in quarters} != {fye_month}:
        return Missing(MissingKind.DATA_INSUFFICIENT, "fye_month_mismatch")
    try:
        to_scale = common_scale([q.scale for q in quarters])
        rescaled = tuple(rescaled_quarter(q, to_scale=to_scale) for q in quarters)
        # ⚠ 4本それぞれが収まっても、合計が 64bit を超えうる（計画 D17。
        # 2026-09-21 の同型の横断列挙で見つけた。Codex は挙げていない）
        val = sum(q.val for q in rescaled)
        check_int64_result(val, what="共通scaleへ揃えて取ったTTMの合計")
    except RescaleOverflow:
        return Missing(MissingKind.DATA_INSUFFICIENT, "rescale_overflow")
    return Available(
        TtmValue(
            quarters=rescaled, val=val, scale=to_scale,
            adopted_tag=adopted_tag,
        )
    )


def recent_quarter_chain(
    quarters: Sequence[QuarterValue], *, fye_month: int,
) -> list[QuarterValue]:
    """最新の四半期を起点に、後ろへ最大 8 本の連続チェーンを組む（新しい順）。

    end 昇順に整列し、境界ごとに `is_consecutive_on_grid` を検査しながら遡る。
    間が欠けたらそこで止める（欠けより新しい側だけを返す）。`assemble_ttms` と
    `newest_quarter_chain` が同じ規則を使う。
    """
    ordered = sorted(quarters, key=lambda q: q.end)
    if not ordered:
        return []
    chain = [ordered[-1]]
    for q in reversed(ordered[:-1]):
        if len(chain) == 8:
            break
        # q が前・chain[-1] が次（降順にたどっているので q のほうが古い）
        if not is_consecutive_on_grid(q.end, chain[-1].end, fye_month=fye_month):
            break
        chain.append(q)
    return chain


def assemble_ttms(
    quarters: Sequence[QuarterValue], adopted_tag: str, *, fye_month: int,
) -> tuple[Available[TtmValue] | Missing, Available[TtmValue] | Missing, bool | None]:
    """最新の四半期を起点に、後ろへ8本の連続チェーンを組む（4-1-3章 手順4）。

    end 昇順に整列し、境界ごとに `is_consecutive_on_grid` を検査しながら遡る
    （前の四半期の end と次の四半期の end が、決算期末グリッド上で隣り合う
    2点であること。設計 12-7-3章）。前4本が直近 TTM、後4本が前年 TTM。
    グリッドが混在したら `? データ不足`。scale は窓内（`_build_ttm`）でも
    窓間（直近4本 vs 前年4本）でも共通 scale へ揃えるので、混在を理由に
    棄却しない（設計 7-4節）。直近4本が組めなければ
    両方 Missing、前年だけ組めなければ `(Available, Missing, None)`。
    両方組めたら `windows_comparable_on_grid(直近の窓, 前年の窓)` を返す。

    `fye_month` は会社ごとの決算期末グリッドの月（計画 D5）。⚠ 判定はこの
    グリッドで行い、四半期が持つ `fye_month` との一致は `_build_ttm` が見る。
    """
    if not quarters:
        missing = Missing(MissingKind.DATA_INSUFFICIENT, "no_quarters")
        return missing, missing, None

    # 最新を起点に、境界の連続性を検査しながら遡る。8本集まれば打ち切る
    chain = recent_quarter_chain(quarters, fye_month=fye_month)

    if len(chain) < 4:
        missing = Missing(MissingKind.DATA_INSUFFICIENT, "current_ttm_gap")
        return missing, missing, None

    current = _build_ttm(list(reversed(chain[:4])), adopted_tag, fye_month=fye_month)
    if not isinstance(current, Available):
        return current, current, None

    if len(chain) < 8:
        return current, Missing(MissingKind.DATA_INSUFFICIENT, "prior_ttm_gap"), None

    prior = _build_ttm(list(reversed(chain[4:8])), adopted_tag, fye_month=fye_month)
    if not isinstance(prior, Available):
        return current, prior, None

    if current.value.scale != prior.value.scale:
        # 窓内は _build_ttm が揃えるが、窓間（直近4本 vs 前年4本）は別々に
        # 決まるので違いうる。棄却せず、8本をまたいだ共通 scale へ揃えて
        # 両方を組み直す（設計 7-4節。方式B では窓間の不一致も常時起きる）。
        # ⚠ 揃えるのはここまで来たときだけにする。前年が組めない場合に
        # 直近まで前年の scale へ巻き込むと、不要な再スケールで 64bit を超えうる
        overflowed = (
            current,
            Missing(MissingKind.DATA_INSUFFICIENT, "window_rescale_overflow"),
            None,
        )
        try:
            window_scale = common_scale([current.value.scale, prior.value.scale])
            current_quarters = [
                rescaled_quarter(q, to_scale=window_scale)
                for q in current.value.quarters
            ]
            prior_quarters = [
                rescaled_quarter(q, to_scale=window_scale) for q in prior.value.quarters
            ]
        except RescaleOverflow:
            # 揃えた結果が 64bit を超えた。前年を落として直近はそのまま返す
            return overflowed
        rebuilt_current = _build_ttm(current_quarters, adopted_tag, fye_month=fye_month)
        rebuilt_prior = _build_ttm(prior_quarters, adopted_tag, fye_month=fye_month)
        if not isinstance(rebuilt_current, Available) or not isinstance(
            rebuilt_prior, Available
        ):
            # 期間・タグ・グリッドは揃え直しで変わらず、scale も揃えた後なので
            # ここへは来ない想定。組めない窓を黙って返さないための保険
            return overflowed
        current, prior = rebuilt_current, rebuilt_prior

    comparable = windows_comparable_on_grid(
        [(q.end, q.qtrs) for q in current.value.quarters],
        [(q.end, q.qtrs) for q in prior.value.quarters],
        fye_month=fye_month,
    )
    return current, prior, comparable


def _quarters_for_tag(
    spec: MetricInputSpec,
    tag: str,
    provider: FactsProvider,
    *,
    as_of: datetime,
    fye_month: int,
) -> tuple[list[QuarterValue], list[str], NotAcquired | None]:
    """1つのタグについて、四半期化済みの `QuarterValue` を集める。

    ⚠ **第3要素が取得失敗**（`NotAcquired | None`）。取得失敗のときは
    quarters・rejected を空で返す。呼び出し側はタプルの偽値判定で
    見落とさないよう、**必ず第3要素を先に検査**すること（全文ブリーフ 5）。

    `fye_month` は会社ごとの決算期末グリッドの月（計画 D5）。両経路の
    `QuarterValue` へそのまま渡す（行ごとに違う月を当てない）。
    """
    if spec.quarterization is Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED:
        # ⚠ taxonomy / tag / unit の絞り込みは `candidates` の契約（Provider が
        # SQL の where で絞る。B-2 の計画 D1）。ここで重ねない——重ねると契約
        # 違反の Provider を黙って通してしまう。
        # instant 行（qtrs == 0）は _select_periods の qtrs_ok
        # （is_quarter / is_full_year）が落とす
        candidates = list(
            provider.candidates(taxonomy=spec.taxonomy, tag=tag, unit=spec.unit)
        )
        quarter_sel, rejected_q = _select_periods(
            candidates, tag=tag, as_of=as_of, qtrs_ok=is_quarter,
        )
        fy_sel, rejected_fy = _select_periods(
            candidates, tag=tag, as_of=as_of, qtrs_ok=is_full_year,
        )
        # _with_derived_q4 は「単一由来（REPORTED_3M）の quarters」を前提に
        # q.inputs[0] から Q1〜Q3 の由来を取る。_reported_quarters の結果を
        # そのまま渡してこの前提を満たす
        quarters, q4_rejected = _with_derived_q4(
            _reported_quarters(quarter_sel, fye_month=fye_month), fy_sel,
            fye_month=fye_month,
        )
        return quarters, rejected_q + rejected_fy + q4_rejected, None

    if spec.quarterization is Quarterization.YTD_DIFFERENCE_ONLY:
        # ⚠ 方式B では取得経路が1本なので、四半期経路と同じ源から取る
        # （B-2 の計画 D1）。`NotAcquired` の分岐は消えた——`candidates` は
        # DB だけを引くので「キャッシュが無い」という状態が存在しない
        # ⚠ taxonomy / tag / unit の絞り込みは `candidates` の契約（上と同じ）
        candidates = list(
            provider.candidates(taxonomy=spec.taxonomy, tag=tag, unit=spec.unit)
        )
        # 会社の決算期末グリッドはどの行にも同じものを当てる（行ごとの選択は
        # `select_fye` の仕事で、供給は B-2。ここで月を推測しない）
        result = quarterize(
            candidates, as_of=as_of, fye_month_of=lambda fact: fye_month,
        )
        return list(result.quarters), list(result.rejected), None

    raise ValueError(f"未対応の quarterization: {spec.quarterization}")


def normalize_period_metric(
    name: str, provider: FactsProvider, *, as_of: datetime, fye_month: int,
) -> NormalizedPeriodMetric:
    """`spec` のタグ優先順を明示ループで回す（`fix_tag` は使わない）。

    ⚠ `fye_month`（決算期末グリッドの月。1〜12）は必須で、既定値を置かない。
    会社ごとの値なので、暗黙の 12 で埋めると12月決算以外の会社が静かに壊れる
    （計画 D5）。B-1 では呼び出し側が明示的に渡し、B-2 で提出メタ（`sub.fye`）
    から供給する接続を作る。

    `can_build` が `bool` しか返せず、取得失敗（`NotAcquired`）を検出しても
    探索を中断できないため（2026-09-01 pl で変更）。取得失敗はタグ打ち切りに
    使わない（Datum 契約設計 1節・5節）: 試行中のタグで `NotAcquired` が
    返ったら、下位タグへ進まず指標全体を `NotAcquired` にする（下位へ進むと
    取得失敗がデータ欠損と同じ効果になり、`? データ不足` への変換禁止が破れる）。
    どのタグでも両 TTM が揃わなければ指標全体を `? データ不足` とする（4-1-4-1章）。
    """
    spec = SPECS[name]
    all_rejected: list[str] = []
    for tag in spec.tag_priority:  # Task 9 の MetricInputSpec が定める優先順
        quarters, rejected, not_acquired = _quarters_for_tag(
            spec, tag, provider, as_of=as_of, fye_month=fye_month
        )
        all_rejected.extend(rejected)
        if not_acquired is not None:
            # 取得失敗をタグ打ち切りに使わない（下位へ進むとデータ欠損と
            # 同じ効果になる）。同一オブジェクトのまま両欄へ入れて返す
            return NormalizedPeriodMetric(
                metric=name, adopted_tag=None,
                current_ttm=not_acquired, prior_ttm=not_acquired,
                window_comparable=None, rejected=tuple(all_rejected),
            )
        current, prior, comparable = assemble_ttms(
            quarters, tag, fye_month=fye_month
        )
        if isinstance(current, Available) and isinstance(prior, Available):
            return NormalizedPeriodMetric(
                metric=name, adopted_tag=tag,
                current_ttm=current, prior_ttm=prior,
                window_comparable=comparable, rejected=tuple(all_rejected),
            )

    # どのタグでも両 TTM が揃わなかった（4-1-4-1章）
    unavailable = Missing(MissingKind.DATA_INSUFFICIENT, "no_tag_builds_all_periods")
    return NormalizedPeriodMetric(
        metric=name, adopted_tag=None,
        current_ttm=unavailable, prior_ttm=unavailable,
        window_comparable=None, rejected=tuple(all_rejected),
    )


def newest_quarter_chain(
    name: str, provider: FactsProvider, *, as_of: datetime, fye_month: int,
) -> tuple[QuarterValue, ...]:
    """最新の四半期から続く四半期の並び（最大 8 つ・古い順。作り直し② A 部 判断 10）。TTM が組めたかには関わらない。

    `spec` のタグのうち、いちばん新しい四半期を持つタグの並びを使う（同じ新しさなら長いほう、
    それも同じなら優先順）。会社がタグを替えると、優先順で上のタグに古い四半期だけが残る。
    優先順だけで選ぶと、実際にある最新の四半期を落とすため。1 つも無い・取得に失敗したら `()`。
    """
    spec = SPECS[name]
    best: tuple[QuarterValue, ...] = ()
    for tag in spec.tag_priority:
        quarters, _, not_acquired = _quarters_for_tag(
            spec, tag, provider, as_of=as_of, fye_month=fye_month
        )
        if not_acquired is not None:
            return ()
        chain = tuple(reversed(recent_quarter_chain(quarters, fye_month=fye_month)))
        if chain and (not best or (chain[-1].end, len(chain)) > (best[-1].end, len(best))):
            best = chain
    return best


def _fy_value(fact: CandidateFact, *, fye_month: int) -> FyValue:
    """採用した FY fact を `FyValue`（由来つき）へ変換する。

    期間の正本は `(end, qtrs, fye_month)`（設計 6-0節・計画 F7）。`start` は
    参考値としてそのまま持つ（方式B の行では `None`）。
    """
    acceptance = fact.acceptance
    if acceptance is None:
        raise ValueError(
            f"FY fact に acceptance がありません: {fact.tag} end={fact.end}"
        )
    return FyValue(
        # 呼び出し側が FY 長（qtrs=4）で絞った fact しか渡さない契約なので通年で固定
        start=fact.start, end=fact.end, qtrs=4, fye_month=fye_month,
        val=fact.val, scale=fact.scale,
        fact=AdoptedFact(
            tag=fact.tag, unit=fact.unit, accn=fact.accn,
            start=fact.start, end=fact.end, acceptance=acceptance,
            qtrs=4,  # 由来の期間も通年。値と由来で期間の表現を揃える
        ),
    )


def select_fy_facts(
    provider: FactsProvider, spec: MetricInputSpec, tag: str, *, as_of: datetime,
    fye_month: int,
) -> list[CandidateFact]:
    """FY 長で point-in-time 選択し、年度末のグリッド点だけを end 昇順で返す。

    `normalize_fy_metric` の `eligible_fy` から切り出した（2026-09-24 pl 3d-3
    Task 1 K1）。`fy_series.py`（3d-3）と共有する（規則を2か所に持たない）。
    """
    # ⚠ taxonomy / tag / unit の絞り込みは `candidates` の契約（上と同じ）。
    # instant 行（qtrs == 0）は _select_periods の is_full_year が落とす
    candidates = list(
        provider.candidates(taxonomy=spec.taxonomy, tag=tag, unit=spec.unit)
    )
    selected, _ = _select_periods(
        candidates, tag=tag, as_of=as_of, qtrs_ok=is_full_year,
    )
    # end <= as_of の絞り込みは _select_periods 側に集約済み（TTM 経路と
    # 同じ条件を2箇所に持たないため。ここでは重ねて絞らない）
    #
    # ⚠ 年度末のグリッド点（grid_index == 4）でない end は落とす
    # （設計 12-7-2 (1)(B)「グリッドに載らない行は寄せずに落とす」）。
    # is_full_year(qtrs) だけで絞ると、決算期を変更した企業の移行期の通年行が
    # FY のグリッド点でない位置（例: fp=Q3）で採られ、9か月重なる2本が
    # prior_fy / latest_fy として静かに並ぶ（rejected にも載らない）。
    # ⚠ 2026-09-21 に T14 の標本1（CIK 1879373）の実測で判明した（計画 F12）。
    # ⚠ qtrs の有無で二本立てにしない。end がグリッド上の FY 点かは qtrs に
    # 依らず end と fye_month だけで決まる（grid_index が None の行も落ちる）。
    # ⚠ 四半期・TTM 経路は既に is_consecutive_on_grid でグリッドを見ており、
    # ここはその非対称を埋める変更（_select_periods 本体は四半期経路と共有
    # しているので触らない）。
    on_grid = [
        c for c in selected if grid_index(c.end, fye_month=fye_month) == 4
    ]
    return sorted(on_grid, key=lambda c: c.end)


def normalize_fy_metric(
    name: str, provider: FactsProvider, *, as_of: datetime, fye_month: int,
) -> NormalizedFyMetric:
    """FY 長の採用 fact から `FY.end ≤ as_of の日付` の最新2件を選ぶ
    （4-1-12章「直近の FY は評価時点で選ぶ」）。`end ≤ as_of` は `_select_periods`
    が、提出済み条件（`acceptance ≤ as_of`）は `select_fact` がそれぞれ保証する。

    取得失敗が起きない用途なので、タグ固定は従来どおり `fix_tag` を使う。
    `can_build` は「最新2 FY が同じタグで揃うか」。

    ⚠ `fye_month`（決算期末グリッドの月）は期間経路と同じく必須で受け取り、
    組み立てる `FyValue` の期間 `(end, qtrs, fye_month)` へ供給する（計画 F7。
    既定値は置かない）。⚠ **候補の絞り込みにも使う**（`select_fy_facts` で
    `end` が年度末のグリッド点かを検査する。2026-09-21 監督裁定・計画 F12）。
    """
    spec = SPECS[name]

    def eligible_fy(tag: str) -> list[CandidateFact]:
        return select_fy_facts(provider, spec, tag, as_of=as_of, fye_month=fye_month)

    tag = fix_tag(spec, can_build=lambda t: len(eligible_fy(t)) >= 2)
    if tag is None:
        missing = Missing(MissingKind.DATA_INSUFFICIENT, "no_tag_builds_all_periods")
        return NormalizedFyMetric(
            metric=name, adopted_tag=None, latest_fy=missing, prior_fy=missing,
        )

    prior_fact, latest_fact = eligible_fy(tag)[-2:]
    return NormalizedFyMetric(
        metric=name, adopted_tag=tag,
        latest_fy=Available(_fy_value(latest_fact, fye_month=fye_month)),
        prior_fy=Available(_fy_value(prior_fact, fye_month=fye_month)),
    )


def normalize_balance(
    name: str,
    provider: FactsProvider,
    *,
    ttm_end: date,
    as_of: datetime,
) -> Available[BalanceValue] | Missing | NotAcquired:
    """`SPECS[name]` の第1タグについて候補を集め、
    `select_balance`（Task 13）へ委譲する（4-1-4-1章「残高の取得経路」）。

    ⚠ 取得経路は `financial_facts`（FSDS 由来）の1本だけ（companyconcept へのフォールバックは
    設計の完了条件14で撤去した）。`select_balance` は候補列を選別する
    純粋関数になったので `NotAcquired` を返さない。取得失敗を表現する責務は
    候補を取得するこちら側に残るため、戻り値型からは外していない。

    instant 行だけに絞る判定は `select_balance` 側に集約済み
    （同じ条件を2箇所に持たないため）。ここでは重ねて絞らない。
    ⚠ その判定は `qtrs == 0`（設計 6-0節）。方式B の行は全行 `start` が
    無いので、`start` だけで見ると期間値まで残高として採ってしまう。

    ⚠ taxonomy / tag / unit の絞り込みも `candidates` の契約（Provider が SQL の
    where で絞る。B-2 の計画 D1）なので、ここで重ねない。
    """
    spec = SPECS[name]
    tag = spec.tag_priority[0]
    frames_candidates = list(
        provider.candidates(taxonomy=spec.taxonomy, tag=tag, unit=spec.unit)
    )
    return select_balance(
        ttm_end=ttm_end,
        frames_candidates=frames_candidates,
        as_of=as_of,
    )
