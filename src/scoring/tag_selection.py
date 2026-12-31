"""指標入力辞書とタグ固定（設計 4-1-4章・4-1-4-1章・4-1-13章）。

- 値を見てタグを選ばない。事前に定義した優先順位で機械的に決める
- 「第2順位 無し」はカバレッジを諦めるという決定である。
  後から「似た値のタグがあった」を理由に足さない（4-1-4-1章）
- 1回の Score run では、比較に使う全期間を同じタグで構築できる
  最上位タグを採用する（固定範囲は「1つの TTM」では足りない）
- quarterization は許可された経路以外で導出しないための宣言
  （4-1-13章「二重に導出する経路を作らない」）

⚠ unit は現行取得の前提（frames は USD / USD/shares / shares 固定）を写している。
USD 以外で報告する企業は候補が集まらず `? データ不足` へ倒れる（安全側）。
通貨対応は正本にも展開されていないため、必要になったら正本の改定から行う。
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum


class Quarterization(Enum):
    """四半期の作り方（設計 4-1-13章末尾の表）。"""

    FY_MINUS_Q1Q2Q3_ALLOWED = "fy_minus_q1q2q3_allowed"  # 加算項目（4-1-12章）
    YTD_DIFFERENCE_ONLY = "ytd_difference_only"          # 営業CF・CapEx（4-1-13章）
    NONE_FY = "none_fy"            # 四半期化しない。FY で評価（Diluted EPS）
    NONE_INSTANT = "none_instant"  # 残高（instant balance）
    NONE_POINT = "none_point"      # 時点値（発行済株式数）


class RankingUnit(Enum):
    """相対評価の順位付け単位（設計 5-2-1章・4-1-4-1章末の表）。

    ⚠ `securities.cik` は複数クラス株で重複する。財務事実だけで決まる入力は
    `cik` ごとに一度順位付けし、同じ `cik` の銘柄へ同じ Percentile を配る。
    株価・出来高を含むものだけが銘柄単位。
    """

    CIK = "cik"
    SECURITY = "security"


@dataclass(frozen=True)
class MetricInputSpec:
    """指標入力1つぶんの辞書項目。

    ⚠ 正本（scoring-design 10-4章）の指標辞書は向き・比較範囲・
    `applicable_profiles` も持つが、**この段では使わない**ので入れない。
    `ranking_unit` は 3b-3 の入口で追加した（値の正本は 4-1-4-1章末の表）。
    追加時に既存フィールドの意味は変えていない（2026-09-01 pl で裁定）。
    """

    name: str
    taxonomy: str
    unit: str
    tag_priority: tuple[str, ...]
    quarterization: Quarterization
    ranking_unit: RankingUnit = RankingUnit.CIK


def _spec(
    name: str,
    tags: tuple[str, ...],
    quarterization: Quarterization,
    *,
    taxonomy: str = "us-gaap",
    unit: str = "USD",
    ranking_unit: RankingUnit = RankingUnit.CIK,
) -> MetricInputSpec:
    return MetricInputSpec(
        name=name, taxonomy=taxonomy, unit=unit,
        tag_priority=tags, quarterization=quarterization,
        ranking_unit=ranking_unit,
    )


# 設計 4-1-4-1章の表そのまま。変更するときは必ず正本を先に直す
SPECS: dict[str, MetricInputSpec] = {
    spec.name: spec
    for spec in (
        _spec("revenue", (
            "Revenues",
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "RevenueFromContractWithCustomerIncludingAssessedTax",
        ), Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED),
        _spec("operating_income", ("OperatingIncomeLoss",),
              Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED),
        # 純利益（親会社株主帰属・優先株主の取り分を含む）。
        # 2026-09-23 に普通株主帰属から一般形へ定義変更（計画 N1）
        _spec("net_income", ("NetIncomeLoss",),
              Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED),
        _spec("eps_diluted",
              ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"),
              Quarterization.NONE_FY, unit="USD/shares"),
        _spec("stockholders_equity", ("StockholdersEquity",),
              Quarterization.NONE_INSTANT),
        _spec("preferred_stock_value", ("PreferredStockValue",),
              Quarterization.NONE_INSTANT),
        # PreferredStockValue が欠損したときのゼロ証明（10-4-T2）に使う内部補助入力。
        # 正本の表の行そのものではない（preferred_stock_value と同じ扱い）
        _spec("preferred_shares_issued", ("PreferredStockSharesIssued",),
              Quarterization.NONE_INSTANT, unit="shares"),
        _spec("preferred_shares_authorized", ("PreferredStockSharesAuthorized",),
              Quarterization.NONE_INSTANT, unit="shares"),
        # ⚠ ゼロの証明には使わない。矛盾の検出（非ゼロなら証明を崩す）にだけ使う
        _spec("preferred_shares_outstanding", ("PreferredStockSharesOutstanding",),
              Quarterization.NONE_INSTANT, unit="shares"),
        _spec("total_assets", ("Assets",), Quarterization.NONE_INSTANT),
        _spec("assets_current", ("AssetsCurrent",), Quarterization.NONE_INSTANT),
        _spec("liabilities_current", ("LiabilitiesCurrent",),
              Quarterization.NONE_INSTANT),
        _spec("operating_cash_flow", (
            "NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
        ), Quarterization.YTD_DIFFERENCE_ONLY),
        # 第2順位候補 PaymentsToAcquireProductiveAssets は 10-4-T3 FAIL で不採用
        _spec("capex", ("PaymentsToAcquirePropertyPlantAndEquipment",),
              Quarterization.YTD_DIFFERENCE_ONLY),
        _spec("shares_outstanding", ("EntityCommonStockSharesOutstanding",),
              Quarterization.NONE_POINT, taxonomy="dei", unit="shares",
              ranking_unit=RankingUnit.SECURITY),
        # 正式採用は保留中（設計 10-8-T1 が「検証不能過多」で止まっている）。
        # 取得を止めると実測できず保留を解除する道が閉じるため、取得だけは続ける。
        # 「発動させない」のはスコアへの反映であって取得ではない
        _spec("long_term_debt", ("LongTermDebtNoncurrent",),
              Quarterization.NONE_INSTANT),
        # --- 作り直し② A 部の足し分（②の設計 4 章が正本。計画 判断 10）---
        # どのタグを使うかは Task 5 の被覆の数えで決まる。ここは候補の優先順だけを持つ
        _spec("gross_profit", ("GrossProfit",),
              Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED),
        _spec("cost_of_revenue", ("CostOfRevenue", "CostOfGoodsAndServicesSold"),
              Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED),
        _spec("dps_declared", ("CommonStockDividendsPerShareDeclared",),
              Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED, unit="USD/shares"),
        _spec("dps_paid", ("CommonStockDividendsPerShareCashPaid",),
              Quarterization.FY_MINUS_Q1Q2Q3_ALLOWED, unit="USD/shares"),
        _spec("dividends_paid",
              ("PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "PaymentsOfOrdinaryDividends"),
              Quarterization.YTD_DIFFERENCE_ONLY),
        _spec("depreciation_amortization",
              ("DepreciationDepletionAndAmortization", "DepreciationAndAmortization"),
              Quarterization.YTD_DIFFERENCE_ONLY),
        _spec("total_debt", ("LongTermDebt",), Quarterization.NONE_INSTANT),
        _spec("liabilities", ("Liabilities",), Quarterization.NONE_INSTANT),
        # スピンオフに伴う株主資本の変動（配当の年の値から特別の分を見分ける材料。
        # 年の値を `select_fy_facts` で読む）。監督の裁定 3
        _spec("spinoff_transaction", ("StockholdersEquityNoteSpinoffTransaction",),
              Quarterization.YTD_DIFFERENCE_ONLY),
        # 期中平均の株式数。平均なので、足し引きで四半期を作れない（提出が載せた期間のまま比べる）
        _spec("average_shares", ("WeightedAverageNumberOfSharesOutstandingBasic",),
              Quarterization.NONE_FY, unit="shares"),
        # --- 稼ぐ力と借金の足し分（②の設計 33 章）。年度の値だけを持つ（`src/market/year_figures.py`）---
        _spec("inventory", ("InventoryNet",), Quarterization.NONE_INSTANT),
        _spec("interest_expense",
              ("InterestExpense", "InterestExpenseNonoperating", "InterestAndDebtExpense",
               "InterestExpenseDebt"),
              Quarterization.NONE_FY),
        _spec("interest_paid", ("InterestPaidNet",), Quarterization.NONE_FY),
    )
}


def fix_tag(
    spec: MetricInputSpec, *, can_build: Callable[[str], bool]
) -> str | None:
    """必要期間をすべて組める最上位タグを返す。

    can_build は「そのタグだけで、比較に使う全期間を構築できるか」。
    上位タグで組めるなら下位を試さない（値を見て選ばないため、
    can_build は値の中身ではなく構築可否だけを返すこと）。
    どの順位でも組めなければ None（呼び出し側で `? データ不足` にする）。
    """
    for tag in spec.tag_priority:
        if can_build(tag):
            return tag
    return None
