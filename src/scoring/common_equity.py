"""普通株主資本の導出（3b-2 Task 5）。

正本 4-1-4-1章「普通株主資本」（557〜576行）・10-18-1章 `10-4-T2`（3735行）。
Red Flag「普通株主資本が0以下」と PBR で使う。ROE の分母は 2026-09-23 に
株主資本合計へ変更した（計画 docs/plans/2026-09-23-net-income-general-definition.md
N1・N5。平均は `average_equity.py`）。

普通株主資本 = StockholdersEquity − PreferredStockValue（559行）。
`PreferredStockValue` が欠損している企業では、`10-4-T2` の所定条件を
満たすときだけ 0 とみなして控除しない（証明できなければ `? データ不足`）。

⚠ **`NotAcquired` はこのモジュールへ渡さない。** 呼び出し側（Task 9）が
`propagate_not_acquired` で先に伝播させる責務を持つ。ここで受け取る
`stockholders_equity` / `preferred_stock_value` は、その伝播を終えたあとの
`Available` / `Missing` だけを想定する。

平均（`AverageEquityValue`）は 2026-09-23 に `average_equity.py` へ移した
（ROE の分母を株主資本合計へ変更したため。計画 N3）。

このパッケージ（src/scoring/）は純粋ロジックだけを置く。
HTTP・DB・ファイルを import しない。
"""

from dataclasses import dataclass
from datetime import date

from src.scoring.provenance import BalanceValue, check_scale, check_val
from src.scoring.rescale import (
    RescaleOverflow,
    check_int64_result,
    common_scale,
    rescaled_balance,
)
from src.scoring.values import Available, Missing, MissingKind


@dataclass(frozen=True)
class PreferredShareFact:
    """`10-4-T2` の根拠 fact 1件。

    tag は `PreferredStockShares{Issued,Authorized,Outstanding}` のいずれか。
    ⚠ `Outstanding` はゼロの証明には使わない（自己株式がありうる）。
    矛盾の検出（同時点の非ゼロ）にだけ使う。

    taxonomy は `10-4-T2` が要求する「標準 `us-gaap`」の検査に使う。
    ⚠ dimension（非 dimensional）の検査はここに足さない。`AdoptedFact` も
    取得経路（frames / companyconcept）も dimension の情報を持たず、
    2026-09-11 に ynym が「取得経路の保証に依存し、型では保証しない」と
    裁定済み（`src/scoring/point_in_time.py:138-139`）。
    """

    tag: str
    taxonomy: str
    val: int
    accn: str
    end: date
    unit: str

    _ALLOWED_TAGS = (
        "PreferredStockSharesIssued",
        "PreferredStockSharesAuthorized",
        "PreferredStockSharesOutstanding",
    )

    def __post_init__(self) -> None:
        if self.tag not in self._ALLOWED_TAGS:
            raise ValueError(
                f"PreferredShareFact の tag は {self._ALLOWED_TAGS} のいずれかにしてください: "
                f"{self.tag!r}"
            )
        check_val(self.val)


@dataclass(frozen=True)
class PreferredEvidence:
    """`10-4-T2` の根拠 fact 一式。企業ごとに取得できた分だけを積む。

    ⚠ 検査は fact ごとに行う（`derive_common_equity` 側）。ここで
    accn / end を1組に集約しない。集約すると、別提出・別日付の値を
    詰めても通ってしまう（初版の欠陥）。
    """

    facts: tuple[PreferredShareFact, ...]


@dataclass(frozen=True)
class CommonEquityValue:
    """普通株主資本1件。`BalanceValue` の不変条件（`fact.tag == adopted_tag` 等）に
    縛られない専用の型（`BalanceValue` を `dataclasses.replace` で加工して
    普通株主資本を表さない。`fact.tag == adopted_tag` の検査に必ず落ちる）。

    `preferred_stock_value` が `None` は「0 を証明して控除なし」を意味し、
    そのときに限り `zero_proved` が `True` になる（両方向の等価）。

    ⚠ 構成値との `scale` 一致は不変条件として残す（設計 7-4節。計画 T12）。
    方式B では行ごとに `scale` が変わるが、緩めるのではなく**組み立てる側が
    共通 `scale`（LCM）へ揃えた構成値を渡す**（`derive_common_equity`）。
    一致の検査は「同じ表現で持っている」ことの検査であり、緩めると別の場所で
    表現の混在を見逃す。
    """

    end: date
    val: int
    scale: int
    stockholders_equity: BalanceValue
    preferred_stock_value: BalanceValue | None
    zero_proved: bool

    def __post_init__(self) -> None:
        check_val(self.val)
        check_scale(self.scale)
        # 任意タグの BalanceValue を受け入れると Assets − PreferredStockValue
        # のような値も「普通株主資本」として生成できてしまう（指摘3）
        if self.stockholders_equity.adopted_tag != "StockholdersEquity":
            raise ValueError(
                "stockholders_equity の adopted_tag は StockholdersEquity にしてください: "
                f"{self.stockholders_equity.adopted_tag!r}"
            )
        if self.stockholders_equity.fact.unit != "USD":
            raise ValueError(
                "stockholders_equity の unit は USD にしてください: "
                f"{self.stockholders_equity.fact.unit!r}"
            )
        if self.end != self.stockholders_equity.end:
            raise ValueError("CommonEquityValue の end が StockholdersEquity と一致しません")
        if self.scale != self.stockholders_equity.scale:
            raise ValueError(
                "CommonEquityValue の scale が StockholdersEquity と一致しません"
            )
        preferred = self.preferred_stock_value
        if preferred is not None:
            if preferred.adopted_tag != "PreferredStockValue":
                raise ValueError(
                    "preferred_stock_value の adopted_tag は PreferredStockValue に"
                    f"してください: {preferred.adopted_tag!r}"
                )
            if preferred.fact.unit != "USD":
                raise ValueError(
                    f"preferred_stock_value の unit は USD にしてください: {preferred.fact.unit!r}"
                )
            if preferred.end != self.stockholders_equity.end:
                raise ValueError(
                    "PreferredStockValue の end が StockholdersEquity と一致しません"
                )
            if preferred.scale != self.stockholders_equity.scale:
                raise ValueError(
                    "PreferredStockValue の scale が StockholdersEquity と一致しません"
                )
        expected_val = self.stockholders_equity.val - (preferred.val if preferred else 0)
        if self.val != expected_val:
            raise ValueError(
                f"val が StockholdersEquity − PreferredStockValue と一致しません: "
                f"val={self.val} 期待値={expected_val}"
            )
        # zero_proved は「preferred_stock_value が None」と両方向で一致する
        if self.zero_proved != (preferred is None):
            raise ValueError(
                "zero_proved は preferred_stock_value が None のときだけ True にしてください"
            )


def _proves_preferred_zero(
    stockholders_equity: BalanceValue, evidence: PreferredEvidence | None
) -> bool:
    """`10-4-T2` の所定条件を判定する（正本 10-18-1章 3735行）。

    次をすべて満たすときだけ 0 を証明する:
    - 根拠 fact の `accn` が StockholdersEquity の採用 fact と一致（同一 submission）
    - 根拠 fact の `end` が StockholdersEquity と一致（同一の貸借対照表日）
    - 根拠 fact の `unit` が `"shares"`
    - 根拠 fact の `taxonomy` が `"us-gaap"`（標準タクソノミ。⚠ dimension の
      有無はここでは検査しない。取得経路が非 dimensional を保証する前提。
      `PreferredShareFact.__doc__` を参照）
    - 上記を満たす fact のうち `PreferredStockSharesIssued = 0` か
      `PreferredStockSharesAuthorized = 0` が1件以上ある
    - 同時点（上記条件を満たす fact のうち）に矛盾する非ゼロ fact が無い
      （`Outstanding` の非ゼロも矛盾根拠に使う）

    ⚠ タグの不在（`evidence` が `None` か、条件を満たす fact が0件）は
    0 の根拠にしない。⚠ 検査は fact ごとに行う（集約した accn / end を
    1組だけ持つ形にしない）。
    """
    if evidence is None:
        return False
    se_fact = stockholders_equity.fact
    matching = tuple(
        f
        for f in evidence.facts
        if f.accn == se_fact.accn
        and f.end == stockholders_equity.end
        and f.unit == "shares"
        and f.taxonomy == "us-gaap"
    )
    if not matching:
        return False
    has_zero_issued = any(
        f.tag == "PreferredStockSharesIssued" and f.val == 0 for f in matching
    )
    has_zero_authorized = any(
        f.tag == "PreferredStockSharesAuthorized" and f.val == 0 for f in matching
    )
    if not (has_zero_issued or has_zero_authorized):
        return False
    # 同時点に矛盾する非ゼロ fact（Outstanding の非ゼロを含む）があれば0としない
    has_contradicting_nonzero = any(f.val != 0 for f in matching)
    return not has_contradicting_nonzero


def derive_common_equity(
    stockholders_equity: Available[BalanceValue],
    preferred_stock_value: Available[BalanceValue] | Missing,
    evidence: PreferredEvidence | None,
) -> Available[CommonEquityValue] | Missing:
    """普通株主資本を導出する（正本 4-1-4-1章「普通株主資本」）。

    `普通株主資本 = StockholdersEquity − PreferredStockValue`。
    控除できるのは `end` が完全一致するときだけ。一致しなければ
    `Missing(DATA_INSUFFICIENT)`（別四半期の優先株を引かない）。

    ⚠ `scale` の違いでは棄却しない（設計 7-4節。計画 T12）。方式B では
    行ごとに `scale` が変わるので、**共通 `scale`（最小公倍数）へ揃えてから引く**。
    揃えた構成値をそのまま `CommonEquityValue` へ渡すので、`scale` 一致の
    不変条件は緩めずに済む。⚠ 揃えると 64bit を超える組だけは、この演算を
    棄却して `Missing(DATA_INSUFFICIENT)` にする（行を捨てるのではなく、
    この指標が `? データ不足` になる）。

    `preferred_stock_value` が `Missing`（未報告）のときは `10-4-T2`
    （`_proves_preferred_zero`）で 0 を証明できたときだけ控除なしで進める。
    証明できなければ `Missing(DATA_INSUFFICIENT)`。

    ⚠ **`NotAcquired` はここへ渡さない。** 呼び出し側（Task 9）が
    `propagate_not_acquired` で先に伝播させる責務を持つ
    （この関数は `Available` / `Missing` の分岐だけを扱う）。
    """
    se = stockholders_equity.value

    if isinstance(preferred_stock_value, Available):
        preferred = preferred_stock_value.value
        if preferred.end != se.end:
            return Missing(
                MissingKind.DATA_INSUFFICIENT,
                "PreferredStockValueとStockholdersEquityのendが一致しない",
                needs_review=True,
            )
        try:
            scale = common_scale((se.scale, preferred.scale))
            se_common = rescaled_balance(se, to_scale=scale)
            preferred_common = rescaled_balance(preferred, to_scale=scale)
            # ⚠ 項ごとの再スケールが収まっても、差そのものが 64bit を超えうる
            # （計画 D17。2026-09-21 の Full Review で未適用が判明）。
            common_val = se_common.val - preferred_common.val
            check_int64_result(common_val, what="共通scaleへ揃えて取った優先株の控除")
        except RescaleOverflow as exc:
            # 共通 scale へ揃えると 64bit を超える組。この控除だけを棄却する
            # （設計 7-4節。材料の行は捨てない）
            return Missing(
                MissingKind.DATA_INSUFFICIENT,
                f"StockholdersEquityとPreferredStockValueを共通scaleへ揃えられない: {exc}",
                needs_review=True,
            )
        return Available(
            CommonEquityValue(
                end=se.end,
                val=common_val,
                scale=scale,
                stockholders_equity=se_common,
                preferred_stock_value=preferred_common,
                zero_proved=False,
            )
        )

    # preferred_stock_value は Missing（PreferredStockValue が未報告）
    if _proves_preferred_zero(se, evidence):
        return Available(
            CommonEquityValue(
                end=se.end,
                val=se.val,
                scale=se.scale,
                stockholders_equity=se,
                preferred_stock_value=None,
                zero_proved=True,
            )
        )
    return Missing(
        MissingKind.DATA_INSUFFICIENT,
        "PreferredStockValueが欠損し、優先株0を証明できない",
    )
