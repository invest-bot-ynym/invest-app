"""表示ラベルの集約先。view と storage の両方が使うため domain に置く。

**表示に出る日本語はここに集める。** 散らすと改名のたびに拾い漏れが出る
（設計書 6-1）。内部名（enum 値・CSS トークン名）は英語のまま変えない。
"""

from fractions import Fraction

from src.analysis.candidates import (
    MAX_OVER_5_DAYS,
    MAX_OVER_21_DAYS,
    MAX_OVER_SMA,
    MAX_PEAK_5_DAYS,
    MAX_PEAK_21_DAYS,
    MAX_RISE_FROM_LOW,
    MAX_SHARE_INCREASE,
    MIN_DISTANCE_FROM_HIGH,
    MIN_GROSS_PROFIT_TO_ASSETS,
    MIN_STREAK_YEARS,
    MULTIBAGGER_MAX_SHARE_INCREASE,
    MULTIBAGGER_MIN_REVENUE_GROWTH,
    NOT_OVEREXTENDED,
)
from src.analysis.segments import Segment
from src.analysis.signals import SignalKind
from src.domain.types import EntryPriceSource

# 画面に出す枠の名前（2026-12-27 に ynym が、長期保有・乗換戦略・育成戦略からこの 3 語に変えた）。
# 並びはこの定義順（一覧・ホームの組・フォームの選択肢が使う）
SEGMENT_LABEL: dict[Segment, str] = {
    Segment.CORE: "core",
    Segment.ROTATION: "rotation",
    Segment.MULTIBAGGER: "multibagger",
}

# 業種の ETF（`src/analysis/market_figures.py` の `SECTOR_SYMBOLS`）の業種の名前
SECTOR_LABEL: dict[str, str] = {
    "XLE": "エネルギー",
    "XLB": "素材",
    "XLI": "資本財",
    "XLY": "一般消費財",
    "XLP": "生活必需品",
    "XLV": "ヘルスケア",
    "XLF": "金融",
    "XLK": "情報技術",
    "XLC": "通信サービス",
    "XLU": "公益",
    "XLRE": "不動産",
}

# 枠を選ぶ行に添える役割の 1 行
SEGMENT_ROLE: dict[Segment, str] = {
    Segment.CORE: "配当を受け取りながら、長く持つ",
    Segment.ROTATION: "強い 1 銘柄に乗り換えていく",
    Segment.MULTIBAGGER: "大きく伸びる会社を、長い目で持つ",
}

# 候補の一覧と、候補について AI に渡す本文に、必ず添える断り
# （過去のデータで試した結果。根拠は docs/research/2026-12-31-analysis-review.md の 3 節）
SEGMENT_CAUTION: dict[Segment, str] = {
    Segment.CORE: (
        "過去 2 年の決算の試しでは、結果が分かった延べ 212 社は翌年に減配していません。この先も続くとは言えません"
    ),
    Segment.ROTATION: "過去のデータで試しましたが、この条件の銘柄が指数に勝つとは確かめられていません",
    Segment.MULTIBAGGER: "これは 10 倍になった銘柄に共通していた特徴で、事前に当てる力は確かめられていません",
}

# 持っていない銘柄の画面のボタンで候補に登録して移った先（決算の資料・仮説・AI 解説）に出す知らせ
REGISTERED_TEXT = "候補に登録しました"

# 買値の出どころの表示名。約定以外は「参考」の印を付け、実際に買った値段と見分けられるようにする
ENTRY_PRICE_SOURCE_LABEL: dict[EntryPriceSource, str] = {
    EntryPriceSource.FILL: "約定",
    EntryPriceSource.LEGACY_AVERAGE: "旧平均単価（参考）",
    EntryPriceSource.CLOSE_REFERENCE: "終値（参考）",
    EntryPriceSource.UNKNOWN: "不明（参考）",
}

# 登録・編集の画面の見出し
INSTRUMENT_FORM_TITLE: dict[str, str] = {
    "new_holding": "銘柄の登録",
    "new_candidate": "候補の登録",
    "edit_holding": "銘柄の編集",
    "edit_candidate": "候補の編集",
}


def compare_title(held: str, other: str) -> str:
    """2 銘柄の比べの画面の見出し。"""
    return f"{held} と {other}"


# 保有銘柄の操作の画面の見出し
POSITION_TITLE: dict[str, str] = {
    "sold": "売却の記録",
    "segment": "枠の変更",
    "hold": "購入の記録",
    "undo_sold": "売却の取り消し",
    "undo_segment": "枠の変更の取り消し",
}

SIGNAL_KIND_LABEL: dict[SignalKind, str] = {
    SignalKind.STOP: "損切り線",
    SignalKind.TRAIL: "利益保護線",
    SignalKind.TIMEOUT: "時間切れ",
    SignalKind.DRAWDOWN: "急落",
    SignalKind.GROWTH_WORSE: "育ち方の悪化",
    SignalKind.VTI_LAG: "VTI との比較",
    SignalKind.THESIS_BROKEN: "仮説の崩れ",
    SignalKind.THESIS_STALLED: "仮説の停滞",
    SignalKind.DIVIDEND_CUT: "減配",
}


def _percent(value: Fraction) -> str:
    """条件の決まりの文の %（閾値は整数の % だけ）。"""
    sign = "−" if value < 0 else ""
    return f"{sign}{abs(int(value * 100))}%"


# 候補の条件の名前と決まりの文（鍵は `src/analysis/candidates.py` の条件の鍵）。並びは画面に出す順
CONDITION_LABEL: dict[str, str] = {
    "quality": "業績の質",
    "growth": "業績の伸び",
    "strength": "強さ",
    NOT_OVEREXTENDED: "上がりすぎていない",
    "price": "株価",
    "fcf": "FCF",
    "shares": "株式数",
    "gap": "資産の増え方",
    "revenue": "売上の伸び",
    "streak": "増配",
    "no_loss": "損失でない",
    "covered": "配当を賄えている",
}

CONDITION_RULE: dict[str, str] = {
    "quality": (
        f"総資産に対する粗利益が {_percent(MIN_GROSS_PROFIT_TO_ASSETS)} 以上で、"
        f"株式数の増加が 1 年で {_percent(MAX_SHARE_INCREASE)} 以下"
    ),
    "growth": "売上と粗利益が、前の年の同じ四半期より増えている",
    "strength": (
        f"終値が 1 年の高値から {_percent(MIN_DISTANCE_FROM_HIGH)} 以内で、"
        "S&P 500 と比べた上昇率と、同じ業種の上昇率がプラス"
    ),
    NOT_OVEREXTENDED: (
        f"終値が 50 日平均の +{_percent(MAX_OVER_SMA)} 以内で、"
        f"上昇が直近 21 取引日で +{_percent(MAX_OVER_21_DAYS)} 以内、"
        f"直近 5 取引日で +{_percent(MAX_OVER_5_DAYS)} 以内。過去半年にも、"
        f"21 取引日で +{_percent(MAX_PEAK_21_DAYS)}・5 取引日で +{_percent(MAX_PEAK_5_DAYS)} を超える上昇が無い。"
        f"1 年の安値からの上昇が +{_percent(MAX_RISE_FROM_LOW)} 以内。"
        "この線は目安で、手前でも、上がるほど急に下げやすい"
    ),
    "price": "最新の株価を確かめられる",
    "fcf": "本業で残る現金（FCF）がプラス",
    "shares": f"株式数の増加が 1 年で {_percent(MULTIBAGGER_MAX_SHARE_INCREASE)} 以下",
    "gap": "総資産の伸びが、利益の伸びより小さい",
    "revenue": f"売上が、前の年の同じ四半期より {_percent(MULTIBAGGER_MIN_REVENUE_GROWTH)} 以上増えている",
    "streak": f"増配が {MIN_STREAK_YEARS} 年以上続いている",
    "no_loss": "直近 4 四半期の純利益が赤字でない",
    "covered": "本業で残る現金（FCF）が、配当の支払い以上ある（銀行と保険には当てはまらないことがあります）",
}

# 枠ごとに使う条件
SEGMENT_CONDITIONS: dict[Segment, tuple[str, ...]] = {
    Segment.CORE: ("streak", "no_loss", "covered"),
    Segment.ROTATION: ("quality", "growth", "strength", NOT_OVEREXTENDED, "price"),
    Segment.MULTIBAGGER: ("fcf", "shares", "gap", "revenue", "price"),
}

# 配当の値は 2014 年からの提出だけを持つ（`analysis_items.DIVIDEND_HISTORY_FILED_FROM`）。2025 年度までで比べられるのは
# 13 年ぶんなので、この年数に届いた増配は、もっと前から続いていることがある
_STREAK_KNOWN_YEARS = 13


def streak_text(years: int) -> str:
    """増配の年数の文。データの始まりに届いているときは「以上」を付ける。"""
    return f"{years} 年以上" if years >= _STREAK_KNOWN_YEARS else f"{years} 年"


def second_rotation_notice(count: int) -> str | None:
    """`count` は今ある rotation の保有の数。1 以上で文を返す（拒まない）。

    出す条件は呼ぶ側が決める。登録・付け替え・持ち始めの画面は、自分を除いて 1 つ以上あるとき。
    ホームと一覧は 2 つ以上のとき。
    """
    if count < 1:
        return None
    return f"{SEGMENT_LABEL[Segment.ROTATION]} の決まりは 1 銘柄です（今 {count} 銘柄）"
