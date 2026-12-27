"""分析の材料の項目（作り直し② A 部 判断 1・2・3）。

`TARGET_ITEMS`（`metric_items.py`）とは別の一覧・別の表（`analysis_facts`）で持つ。`TARGET_ITEMS` を変えると
FSDS の受入の照合と種の突き合わせがずれるため。どれも us-gaap。どのタグを使うかは Task 5 の被覆の数えで決める。

入れる範囲（提出日 = companyfacts の `filed`）:

- 配当の 1 株あたりの 2 タグと、スピンオフの配当（`StockholdersEquityNoteSpinoffTransaction`）:
  `DIVIDEND_HISTORY_FILED_FROM`（2014-01-01）以降。増配の年数が窓の 3 年では数えられないため
- ほかの 10 タグ: `ANALYSIS_FILED_FROM`（2023-07-01。FSDS の窓の始まり）以降
"""

from datetime import date

from src.market.metric_items import PER_SHARE_SCALE, MetricItem

ANALYSIS_FILED_FROM = date(2023, 7, 1)
DIVIDEND_HISTORY_FILED_FROM = date(2014, 1, 1)

ANALYSIS_ITEMS: tuple[MetricItem, ...] = (
    MetricItem("us-gaap", "GrossProfit", "USD", is_instant=False),
    MetricItem("us-gaap", "CostOfRevenue", "USD", is_instant=False),
    MetricItem("us-gaap", "CostOfGoodsAndServicesSold", "USD", is_instant=False),
    MetricItem(
        "us-gaap",
        "CommonStockDividendsPerShareDeclared",
        "USD/shares",
        is_instant=False,
        scale=PER_SHARE_SCALE,
    ),
    MetricItem(
        "us-gaap",
        "CommonStockDividendsPerShareCashPaid",
        "USD/shares",
        is_instant=False,
        scale=PER_SHARE_SCALE,
    ),
    MetricItem("us-gaap", "PaymentsOfDividendsCommonStock", "USD", is_instant=False),
    MetricItem("us-gaap", "PaymentsOfDividends", "USD", is_instant=False),
    # 上の 2 つを使わない会社がある（2026-12-27 に足した。前に埋めた会社の分は `analysis_fill._fill_payments` が補う）
    MetricItem("us-gaap", "PaymentsOfOrdinaryDividends", "USD", is_instant=False),
    MetricItem("us-gaap", "DepreciationDepletionAndAmortization", "USD", is_instant=False),
    MetricItem("us-gaap", "DepreciationAndAmortization", "USD", is_instant=False),
    MetricItem("us-gaap", "LongTermDebt", "USD", is_instant=True),
    # スピンオフに伴う株主資本の変動（配当の年の値から特別の分を見分けるのに使う。1 株あたりではない）。
    # 実物の確かめ（Task 0）で足した 11 個目。範囲は配当の 1 株あたりと同じ
    MetricItem("us-gaap", "StockholdersEquityNoteSpinoffTransaction", "USD", is_instant=False),
    # 期中平均の株式数。同じ提出の中の前年の値は、分割・併合を直して報告されるので、株式数の増減に使う
    # （表紙の株数 `EntityCommonStockSharesOutstanding` は、その日の生の株数で、分割をまたぐと比べられない）
    MetricItem("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic", "shares", is_instant=False),
)

ANALYSIS_TAGS: frozenset[str] = frozenset(item.tag for item in ANALYSIS_ITEMS)

# 1 株あたりの配当の 2 タグ（unit は USD/shares・scale は PER_SHARE_SCALE）
DIVIDEND_PER_SHARE_TAGS: frozenset[str] = frozenset(
    {"CommonStockDividendsPerShareDeclared", "CommonStockDividendsPerShareCashPaid"}
)

# 長い履歴（`DIVIDEND_HISTORY_FILED_FROM` から）を持つタグ。1 株あたりではないスピンオフのタグを含む
DIVIDEND_HISTORY_TAGS: frozenset[str] = DIVIDEND_PER_SHARE_TAGS | {
    "StockholdersEquityNoteSpinoffTransaction"
}


# 配当の支払額のタグ
DIVIDEND_PAYMENT_TAGS: frozenset[str] = frozenset(
    {"PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "PaymentsOfOrdinaryDividends"}
)


def filed_from(tag: str) -> date:
    """そのタグの値を入れる、提出日の下限（この日を含む）。`ANALYSIS_ITEMS` に無いタグは `ValueError`。"""
    if tag not in ANALYSIS_TAGS:
        raise ValueError(f"ANALYSIS_ITEMS に無いタグ: {tag}")
    return DIVIDEND_HISTORY_FILED_FROM if tag in DIVIDEND_HISTORY_TAGS else ANALYSIS_FILED_FROM
