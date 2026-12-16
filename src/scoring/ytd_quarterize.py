"""累計でしか報告されない項目の四半期化(設計 4-1-13章 手順1〜7)。

対象は quarterization_method = ytd_difference_only の項目
(営業CF・CapEx)だけ。加算項目の Q4 はここでは作らない
(「二重に導出する経路を作らない」)。

⚠ 総当たりで引かない。「1つ前」は同じ決算期末グリッドの1つ前の位置だけ
(tools/validation_10_18 の試作にある総当たりの割り切りは移植しない)。

⚠ 判定は決算期末グリッドと `qtrs` だけで行う
(設計 2026-09-19-fsds-import-design.md 12-7-3章 (5))。
**B-2 で `CandidateFact.qtrs` を必須へ上げたので、`start` を判別子にする
旧経路(`_quarterize_legacy`)と、その振り分けは削除した**(計画 T8)。
⚠ 公開の入口は `quarterize`(時点値を外してから `quarterize_on_grid` へ渡す)。
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from fractions import Fraction
from typing import Literal

from src.scoring.periods import (
    derive_fy_fp,
    grid_index,
    is_quarter,
)
from src.scoring.point_in_time import (
    CandidateFact,
    SelectionStatus,
    select_fact,
)
from src.scoring.provenance import AdoptedFact, QuarterValue, SourceKind
from src.scoring.rescale import (
    RescaleOverflow,
    check_int64_result,
    common_scale,
    rescale_val,
)

# decimals の表現: 整数(XBRL の decimals 属性)/ "INF"(正確値)/
# None(取得不能。式を適用せず完全一致を要求する)
Decimals = int | Literal["INF"] | None


@dataclass(frozen=True)
class QuarterizeResult:
    quarters: tuple[QuarterValue, ...]
    # 規則違反・一意化不能で採用しなかった候補の記録(4-1-3章 手順6)。
    # ⚠ 「候補がそもそも無かった」(評価時点後の提出しか無い等)は含めない
    rejected: tuple[str, ...]


def tolerance(
    decimals: tuple[Decimals, Decimals, Decimals],
) -> Fraction | None:
    """整合許容差(設計 4-1-13章 手順5・正本はあちら)。

    S = 10^(−decimals) を3件それぞれに取り、(S1+S2+S3)/2。
    - "INF"(正確値)はその1件だけ S=0(1件でも INF なら完全一致、としない。
      完全一致を要求するのは3件すべてが S=0 のときだけ)
    - 1件でも取得不能(None)なら None を返し、呼び出し側は完全一致を要求する
    """
    steps: list[Fraction] = []
    for d in decimals:
        if d is None:
            return None
        if d == "INF":
            steps.append(Fraction(0))
        else:
            steps.append(Fraction(10) ** (-d))
    return sum(steps, Fraction(0)) / 2


def _adopted(fact: CandidateFact) -> AdoptedFact:
    # select_fact を通過した候補だけが来るので acceptance は必ずある。
    # 契約検査は raise で行う(`python -O` で消える assert は使わない。
    # 2026-09-01 pl)
    if fact.acceptance is None:
        raise ValueError("select_fact 通過済みの候補には acceptance が必須です")
    return AdoptedFact(
        tag=fact.tag, unit=fact.unit, accn=fact.accn,
        start=fact.start, end=fact.end, acceptance=fact.acceptance,
        # ⚠ 採用した行の `qtrs` をそのまま引き継ぐ（`balances.py` と同じ理由）。
        # ⚠ **渡さないと既定値の `None` になる。**B-2 で `CandidateFact.qtrs` を
        # 必須へ上げたので期間は常に分かっており、落とす理由が無くなった。
        # ⚠ **B-2 で由来を `score_adoptions` へ保存するようになったため、
        # ここで落とすと「累計の差分に使った材料が何期ぶんだったか」が
        # DB に NULL として残り、後から復元できない**（設計 4-1-5-1章 b）。
        qtrs=fact.qtrs,
    )


@dataclass(frozen=True)
class _ScaledDiff:
    """共通 `scale`（最小公倍数）へ揃えて取った差分（設計 7-4節。計画 T12）。

    ⚠ 材料2件の `scale` が違っても棄却しない。揃えてから引き、揃えた表現の
    ままで後段へ流す（実額は `val / scale`）。
    """

    val: int
    scale: int


def _diff_at_common_scale(cur: CandidateFact, prev: CandidateFact) -> _ScaledDiff:
    """累計2件の差を共通 `scale` で取る（設計 7-4節）。

    ⚠ 揃えた結果が 64bit を超えたら `RescaleOverflow`。呼び出し側はその差分
    だけを棄却して理由を記録する（行は捨てない）。
    ⚠ **引き算の結果も検査する**（計画 T12 の裁定3）。`rescale_val` は項ごとの
    再スケールしか見ず、共通 `scale` へ揃えると各項が大きくなるので、
    **各項は 64bit に収まるのに差が収まらない**組が作れてしまう。
    判定と境界の定数は `rescale.py` に置く（ここに数値を直書きしない）。
    """
    scale = common_scale((cur.scale, prev.scale))
    val = rescale_val(cur.val, from_scale=cur.scale, to_scale=scale) - rescale_val(
        prev.val, from_scale=prev.scale, to_scale=scale
    )
    check_int64_result(val, what="共通 scale へ揃えて取った差分")
    return _ScaledDiff(val=val, scale=scale)


def _same_amount(left: _ScaledDiff, right: _ScaledDiff) -> bool:
    """2つの差分が同じ実額かをたすき掛けで比べる（`metrics_growth.py:105` と同じ手口）。

    ⚠ `scale` が違っても実額が同じなら同じ候補として扱う（設計 7-4節）。
    Python の int は多倍長なので、たすき掛けでは桁あふれしない。
    """
    return left.val * right.scale == right.val * left.scale


def _gap_from_direct(direct: CandidateFact, diff: _ScaledDiff) -> Fraction:
    """直接報告と差分の食い違いを**実額で**測る（手順5の照合）。

    ⚠ `tolerance` が返す許容差は実額の単位（`10^(−decimals)` の和 ÷ 2）なので、
    食い違いも実額へ直してから比べる。`scale=1` のときは従来と同じ値になる
    （方式A の frames 由来は `scale=1` に揃っていた）。
    ⚠ 揃えられない組は `RescaleOverflow`（呼び出し側がその照合だけを棄却する）。
    """
    scale = common_scale((direct.scale, diff.scale))
    gap = abs(
        rescale_val(direct.val, from_scale=direct.scale, to_scale=scale)
        - rescale_val(diff.val, from_scale=diff.scale, to_scale=scale)
    )
    return Fraction(gap, scale)


# 候補キー: (tag, unit, end)。作る四半期は必ず qtrs=1 なので、
# 期間の識別は end だけで足りる(方式B の行に start は無い)
_GridKey = tuple[str, str, date]


@dataclass(frozen=True)
class _GridRow:
    """グリッド上の位置と導出した会計年度まで決まった行(内部表現)。"""

    fact: CandidateFact
    qtrs: int
    fye_month: int
    # 決算期末グリッドの位置(年度末=4 / −3か月=3 / −6か月=2 / −9か月=1)
    index: int
    # ⚠ 行自身の期間から導いた会計年度(設計 12-7-5章)。
    # `CandidateFact.fy`(提出由来)は使わない
    fy: int


def _collapse_on_grid(
    rows: Sequence[CandidateFact], *, as_of: datetime, rejected: list[str]
) -> list[tuple[CandidateFact, int]]:
    """手順1〜2: 評価時点で絞り、同じ期間の重複を最新有効提出へ畳む。

    ⚠ グループのキーは `(tag, unit, end, qtrs)`。`start` は使わない
    (方式B の行は常に `None`)。⚠ `CandidateFact.fy`(提出由来)も使わない
    ——同じ期間の行が複数の提出に現れるのは正常で、それを結合キーにすると
    前年の比較値が当年の系列へ混ざる(設計 6-1節)。

    ⚠ `qtrs` が `None` の行は契約違反として `ValueError`。
    `CandidateFact.qtrs` は B-2 で `int` 必須になったが、注釈は実行時には
    強制されない(DB の NULL などが素通りしうる)ので、境界のこの検査は残す。
    黙って無視すると `derive_fy_fp` の手前まで進んで実態とずれた理由で落ちる。
    """
    groups: dict[tuple[str, str, date, int], list[CandidateFact]] = {}
    for row in rows:
        qtrs = row.qtrs
        if qtrs is None:
            raise ValueError(
                f"qtrs の無い行は quarterize_on_grid では扱えません: "
                f"{row.tag} end={row.end} accn={row.accn}"
            )
        if row.end > as_of.date():
            # 「まだ終わっていない期間」は採用しない(`_select_periods` と同じ絞り込み)。
            # 「候補がそもそも無かった」と同じ扱いで rejected には載せない
            continue
        groups.setdefault((row.tag, row.unit, row.end, qtrs), []).append(row)
    collapsed: list[tuple[CandidateFact, int]] = []
    for key, group in groups.items():
        selection = select_fact(group, as_of=as_of)
        if selection.status is SelectionStatus.SELECTED and selection.fact is not None:
            collapsed.append((selection.fact, key[3]))
        elif selection.status is not SelectionStatus.NO_CANDIDATE:
            rejected.append(f"期間の一意化不能({selection.status.value}): {key}")
    return collapsed


def _grid_rows(
    collapsed: Sequence[tuple[CandidateFact, int]],
    *,
    fye_month_of: Callable[[CandidateFact], int | None],
    rejected: list[str],
) -> list[_GridRow]:
    """行ごとにグリッドの月・位置・会計年度を決める(設計 12-7-2・12-7-5)。

    ⚠ 月を推測しない。`fye_month` が決まらない行と、そのグリッドに載らない行は
    候補にしない(推測で寄せない。同 12-7-2 (1)(B))。
    """
    grid: list[_GridRow] = []
    for fact, qtrs in collapsed:
        fye_month = fye_month_of(fact)
        if fye_month is None:
            rejected.append(
                f"fye_month が決まらない: {fact.tag} end={fact.end} accn={fact.accn}"
            )
            continue
        index = grid_index(fact.end, fye_month=fye_month)
        derived = derive_fy_fp(fact.end, qtrs=qtrs, fye_month=fye_month)
        if index is None or derived is None:
            rejected.append(
                f"グリッドに載らない: {fact.tag} end={fact.end} "
                f"qtrs={qtrs} fye_month={fye_month}"
            )
            continue
        grid.append(
            _GridRow(
                fact=fact, qtrs=qtrs, fye_month=fye_month,
                index=index, fy=derived[0],
            )
        )
    return grid


def quarterize_on_grid(
    rows: Sequence[CandidateFact],
    *,
    as_of: datetime,
    decimals_of: Callable[[CandidateFact], Decimals],
    fye_month_of: Callable[[CandidateFact], int | None],
) -> QuarterizeResult:
    """`qtrs` を持つ行から四半期を導く(設計 12-7-3章 (5))。

    ⚠ `qtrs` が `None` の行は受け取らない(`_collapse_on_grid` が契約違反で落とす)。
    ⚠ `qtrs == 0`(時点残高)を外すのは入口の `quarterize` の仕事。
    ⚠ 日数で期間長を測らない。グリッド位置と `qtrs` の対応だけで判定する
    (`duration_days` / `is_quarter_length` / `FY_DURATION_DAYS` は使わない。
    同 12-7-6章で廃止した判定)。

    規則: グリッド点 `Qn` の四半期単独の値は
    「`Qn` の `qtrs=n` − `Q(n−1)` の `qtrs=n−1`」(`n` は 2・3・4)。
    ⚠ `n == 1` は差分では導けない(`Q1` の `qtrs=1` が直接あるときだけ成立)。

    ⚠ `decimals_of` と `fye_month_of` はどちらもキーワード必須で既定値を置かない
    (「決まらない」を既定値にすると、渡し忘れが機能の消失として現れ、
    型検査でも lint でも見えない。2026-09-21 に `src/market/cli.py` で実際に起きた)。
    """
    rejected: list[str] = []
    collapsed = _collapse_on_grid(rows, as_of=as_of, rejected=rejected)
    grid = _grid_rows(collapsed, fye_month_of=fye_month_of, rejected=rejected)

    # 直接報告の候補: `qtrs == 1` の行そのもの。
    # _collapse_on_grid が (tag, unit, end, qtrs) で畳んでいるので、
    # 同じ end に `qtrs=1` の行は1件しか残らない
    direct: dict[_GridKey, _GridRow] = {}
    for row in grid:
        if is_quarter(row.qtrs):
            direct[(row.fact.tag, row.fact.unit, row.fact.end)] = row

    # 差分の候補: 同一 (tag, unit, fye_month, 導出fy) の中で、位置 n かつ
    # `qtrs == n` の行から、位置 n−1 かつ `qtrs == n−1` の行を引く。
    # ⚠ キーに fye_month を含める＝決算期の変更をまたいだ差分を構造の上で塞ぐ
    # (設計 12-7-2 (1)(B))。⚠ `accn` は条件にしない(差分は提出をまたぐ。6-1節)
    by_fy: dict[tuple[str, str, int, int], dict[int, _GridRow]] = {}
    for row in grid:
        if row.qtrs != row.index:
            # ⚠ 位置と `qtrs` が対応しない行は材料にしない
            # (`qtrs=3` − `qtrs=1` のような組み合わせを作らない)
            continue
        by_fy.setdefault(
            (row.fact.tag, row.fact.unit, row.fye_month, row.fy), {}
        )[row.index] = row

    diffs: dict[_GridKey, tuple[_GridRow, _GridRow]] = {}
    # 差分候補の値(共通 scale へ揃えて取ったもの。設計 7-4節)
    diff_vals: dict[_GridKey, _ScaledDiff] = {}
    ambiguous: set[_GridKey] = set()
    for positions in by_fy.values():
        for n in (2, 3, 4):
            cur = positions.get(n)
            prev = positions.get(n - 1)
            if cur is None or prev is None:
                continue
            key = (cur.fact.tag, cur.fact.unit, cur.fact.end)
            try:
                # ⚠ scale が違っても棄却しない。共通 scale(LCM)へ揃えて引く
                # (設計 7-4節。計画 T12)
                diff = _diff_at_common_scale(cur.fact, prev.fact)
            except RescaleOverflow as exc:
                # 揃えると 64bit を超える組。この差分だけを棄却する(行は捨てない)
                rejected.append(
                    f"差分の材料を共通 scale へ揃えられない: {key} "
                    f"{prev.fact.scale}/{cur.fact.scale}: {exc}"
                )
                continue
            existing = diffs.get(key)
            if existing is None:
                diffs[key] = (cur, prev)
                diff_vals[key] = diff
                continue
            # ⚠ 同じ四半期の差分候補が別のグリッドから出た。値を見ずに
            # ambiguous にはせず、差が一致するなら畳む(直接報告側と同じ扱い)。
            # ⚠ 比べるのは実額(たすき掛け)。scale の違いだけでは畳めなくしない
            e_cur, _e_prev = existing
            same = e_cur.fye_month == cur.fye_month and _same_amount(
                diff_vals[key], diff
            )
            if not same:
                ambiguous.add(key)
                rejected.append(f"差分の候補が一意でない: {key}")

    for key in ambiguous:
        direct.pop(key, None)
        diffs.pop(key, None)

    # 手順5〜6: 照合して1つ選ぶ
    quarters: list[QuarterValue] = []
    for key in sorted(set(direct) | set(diffs), key=lambda k: k[2]):
        direct_row = direct.get(key)
        diff_pair = diffs.get(key)
        if direct_row is not None and diff_pair is not None:
            cur, prev = diff_pair
            if direct_row.fye_month != cur.fye_month:
                # 同じ四半期へ別のグリッドの候補が並んだ。どちらで後段へ流すか
                # 決まらないので採らない
                rejected.append(
                    f"候補の fye_month 不一致: {key} "
                    f"{direct_row.fye_month}/{cur.fye_month}"
                )
                continue
            allowed = tolerance(
                (
                    decimals_of(cur.fact),
                    decimals_of(prev.fact),
                    decimals_of(direct_row.fact),
                )
            )
            try:
                # ⚠ 直接報告と差分の scale が違っても棄却しない。共通 scale へ
                # 揃えて実額で照合する(設計 7-4節。計画 T12)
                gap = _gap_from_direct(direct_row.fact, diff_vals[key])
            except RescaleOverflow as exc:
                # 揃えると 64bit を超える組。この照合だけを棄却する
                rejected.append(f"直接報告と差分を共通 scale へ揃えられない: {key}: {exc}")
                continue
            if (allowed is None and gap != 0) or (
                allowed is not None and gap > allowed
            ):
                # 丸めで説明できない食い違い。どちらも採らない(手順5・6-4)
                rejected.append(f"直接報告と差分が不整合: {key} 差={gap}")
                continue
            chosen = direct_row  # 手順6-1: 整合したら直接報告を採る
        elif direct_row is not None:
            chosen = direct_row
        else:
            if diff_pair is None:
                # key は set(direct) | set(diffs) の要素なので、direct に無ければ
                # diffs にあるはず(ループ不変)。崩れていたら握り潰さず落とす
                raise ValueError(
                    f"direct にも diffs にも候補がありません"
                    f"(あり得ないはずの状態): {key}"
                )
            cur, prev = diff_pair
            # 差分で作る四半期も四半期単独(qtrs=1)。
            # グリッドは材料の行から引き継ぐ(材料2件で一致済み)。
            # ⚠ 値は共通 scale(LCM)へ揃えて取った差分(設計 7-4節。計画 T12)
            diff = diff_vals[key]
            quarters.append(
                QuarterValue(
                    end=key[2], qtrs=1, fye_month=cur.fye_month,
                    val=diff.val, scale=diff.scale,
                    source_kind=SourceKind.YTD_DIFFERENCE,
                    inputs=(_adopted(cur.fact), _adopted(prev.fact)),
                )
            )
            continue
        quarters.append(
            QuarterValue(
                end=chosen.fact.end, qtrs=1, fye_month=chosen.fye_month,
                val=chosen.fact.val, scale=chosen.fact.scale,
                source_kind=SourceKind.REPORTED_3M,
                inputs=(_adopted(chosen.fact),),
            )
        )

    quarters.sort(key=lambda q: q.end)
    return QuarterizeResult(quarters=tuple(quarters), rejected=tuple(rejected))


def quarterize(
    rows: Sequence[CandidateFact],
    *,
    as_of: datetime,
    decimals_of: Callable[[CandidateFact], Decimals] = lambda fact: None,
    fye_month_of: Callable[[CandidateFact], int | None],
) -> QuarterizeResult:
    """公開の入口。時点値(`qtrs == 0`)を外して `quarterize_on_grid` へ渡す。

    ⚠ B-1 の移行期にあった「`qtrs` の有無で新旧の経路へ振り分ける」処理は、
    B-2 で `CandidateFact.qtrs` を必須にしたので削除した(計画 T8)。
    全行が決算期末グリッドの規則(設計 12-7-3章 (5))で処理される。

    ⚠ `decimals_of` にだけ既定値を残す(キーワード必須にしない)。理由は
    `fye_month_of` と危険の向きが逆だから: decimals が取れない既定は
    「完全一致を要求する」(`tolerance` が `None`)で、採れるはずの四半期を
    採らない安全側に倒れる。一方 `fye_month_of` の既定は「グリッドが
    決まらない」＝全行を黙って捨てるので置かない(2026-09-21 に
    `src/market/cli.py` で実際に起きた。`quarterize_on_grid` の docstring)。
    ⚠ decimals を供給する経路は現状どこにも無く、呼び出し側は全て省略している。
    供給経路ができたらキーワード必須へ上げる。
    """
    rejected: list[str] = []
    on_grid: list[CandidateFact] = []
    for row in rows:
        if row.qtrs == 0:
            # 時点値(残高)は期間項目ではないので四半期化の対象にならない。
            # ⚠ そのままグリッドへ渡すと `derive_fy_fp` が None を返し
            # 「グリッドに載らない」と記録されて、落ちた理由が実態とずれる
            rejected.append(
                f"時点値は四半期化の対象でない(qtrs=0): {row.tag} "
                f"end={row.end} accn={row.accn}"
            )
        else:
            on_grid.append(row)

    result = quarterize_on_grid(
        on_grid, as_of=as_of, decimals_of=decimals_of, fye_month_of=fye_month_of
    )
    rejected.extend(result.rejected)
    # ⚠ 四半期は end 昇順で返す(既存の契約)。`quarterize_on_grid` が並べ替え済み
    return QuarterizeResult(quarters=result.quarters, rejected=tuple(rejected))
