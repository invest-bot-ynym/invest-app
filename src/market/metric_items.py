"""指標辞書の正本。B-5（2026-09-23）で `facts_import.py` から移した。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class MetricItem:
    """取りに行く項目1つ。is_instant なら frame の末尾に I が付く。"""

    taxonomy: str
    tag: str
    unit: str
    is_instant: bool
    # 小数で返る項目の倍率（実際の値 = val / scale）。金額と株数は整数なので 1
    scale: int = 1


# 1株当たりの値の倍率。EPS は小数第2位までの報告が大半だが、4桁分の余裕を持つ
# （SQLite に float を置かない規約。金額をセント整数で持つのと同じ考え方）
PER_SHARE_SCALE = 10_000

TARGET_ITEMS: tuple[MetricItem, ...] = (
    MetricItem("us-gaap", "Revenues", "USD", is_instant=False),
    MetricItem(
        "us-gaap",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "USD",
        is_instant=False,
    ),
    # Revenue の最終フォールバック（売上税込み。設計 4-1-4-1章の第3順位）。
    # 企業間比較性が下がるため最後に置くが、取得対象に無いと
    # タグ固定（fix_tag）の試行そのものができない
    MetricItem(
        "us-gaap",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
        "USD",
        is_instant=False,
    ),
    MetricItem("us-gaap", "OperatingIncomeLoss", "USD", is_instant=False),
    MetricItem("us-gaap", "NetIncomeLoss", "USD", is_instant=False),
    MetricItem(
        "us-gaap",
        "NetCashProvidedByUsedInOperatingActivities",
        "USD",
        is_instant=False,
    ),
    MetricItem(
        "us-gaap",
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "USD",
        is_instant=False,
    ),
    MetricItem("us-gaap", "Assets", "USD", is_instant=True),
    MetricItem("us-gaap", "Liabilities", "USD", is_instant=True),
    MetricItem("us-gaap", "StockholdersEquity", "USD", is_instant=True),
    MetricItem("us-gaap", "LongTermDebtNoncurrent", "USD", is_instant=True),
    MetricItem("dei", "EntityCommonStockSharesOutstanding", "shares", is_instant=True),
    # ↓ ここから 2026-08-24 追加。3s の設計（docs/specs/2026-08-24-scoring-design.md
    # 8章）が要求する入力のうち、上の11項目では足りなかったもの。
    #
    # ⚠ EPS の unit は "USD" ではなく "USD/shares"。1株当たりの金額なので
    # 他の金額項目と別の単位になる。間違えると frames が 404 を返して全部空振りする
    MetricItem(
        "us-gaap",
        "EarningsPerShareDiluted",
        "USD/shares",
        is_instant=False,
        scale=PER_SHARE_SCALE,
    ),
    # 基本と希薄化後が同値だと企業が宣言した場合のタグ。EarningsPerShareDiluted が
    # 無いときの次順位で、Basic への「フォールバック」ではない（設計 4-5-2章）
    MetricItem(
        "us-gaap",
        "EarningsPerShareBasicAndDiluted",
        "USD/shares",
        is_instant=False,
        scale=PER_SHARE_SCALE,
    ),
    # Current Ratio（設計 4-4章）と、そこから発動する財務 Red Flag（同 6-3章）に要る。
    # ⚠ 銀行・保険は非分類貸借対照表で報告するので、そもそも出さない企業がある
    # （同 10-6章の金融業の論点と直結する）
    MetricItem("us-gaap", "AssetsCurrent", "USD", is_instant=True),
    MetricItem("us-gaap", "LiabilitiesCurrent", "USD", is_instant=True),
    # 普通株主に帰属する純利益。
    # ⚠ スコアでは使っていない。2026-09-23 に純利益率・ROE・Red Flag「黒字→赤字」の
    # 純利益を NetIncomeLoss へ変えた（設計 4-3章・6-3章、
    # docs/plans/2026-09-23-net-income-general-definition.md N1・N2・N6）。
    # それでも取り込み辞書から外さないのは、この辞書を変えると FSDS の再取り込みを
    # 判定する基準がずれるため（下の PreferredStockDividendsAndOtherAdjustments も同じ）
    MetricItem(
        "us-gaap",
        "NetIncomeLossAvailableToCommonStockholdersBasic",
        "USD",
        is_instant=False,
    ),
    # 元は上のタグが無い企業のために NetIncomeLoss から引いて導出する予定だった
    # （導出は 2026-08-30 の実測で不採用。設計 10-18-3章）。
    # ⚠ スコアでは使っていない。残している理由は上と同じ（再取り込みの判定基準）
    MetricItem(
        "us-gaap", "PreferredStockDividendsAndOtherAdjustments", "USD", is_instant=False
    ),
    # ⚠ US-GAAP に「普通株主資本」という要素は存在しない。
    # 普通株主資本 = StockholdersEquity − PreferredStockValue で導出するしかない。
    # 導出規則そのものは、実データのカバレッジを見てから確定させる（設計 10-4章）
    MetricItem("us-gaap", "PreferredStockValue", "USD", is_instant=True),
    # ↓ ここから 2026-09-11 追加（3b-2 Task 5）。PreferredStockValue が欠損した
    # ときのゼロ証明（10-4-T2）に使う株数系タグ。3件とも貸借対照表日の残高
    # （is_instant=True）で、dei:EntityCommonStockSharesOutstanding の
    # NONE_POINT（提出日時点の時点値）とは用途が違う
    MetricItem("us-gaap", "PreferredStockSharesIssued", "shares", is_instant=True),
    MetricItem("us-gaap", "PreferredStockSharesAuthorized", "shares", is_instant=True),
    # ⚠ Outstanding はゼロの証明には使わない（自己株式がありうる）。
    # 同時点の矛盾検出（非ゼロなら証明を崩す）にだけ使う
    MetricItem("us-gaap", "PreferredStockSharesOutstanding", "shares", is_instant=True),
)
