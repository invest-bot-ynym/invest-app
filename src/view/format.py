"""表示用の書式。数値を文字列にするのはここだけにする。

DESIGN_TOKENS.md「数値の書き方」と HOME_SCREEN.md 11章「数値の書式」が正。
マイナスは U+2212 を使い、ハイフンと区別する。
"""

from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from src.domain.clock import JST

MINUS = "−"

_CENT = Decimal("0.01")
_TENTH = Decimal("0.1")

# DBはUTC保存（datetime.now(UTC) 由来。SQLite往復後はnaiveで読み出される）だが、
# 表示は常にJSTへ変換する。JST の定義は src/domain/clock.py が正本
# （storage が view を import するのを避けるため、domain 側に置いてある。3d-2 Task 1）


def _to_cents(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _to_tenth(value: Decimal) -> Decimal:
    return value.quantize(_TENTH, rounding=ROUND_HALF_UP)


def money(value: Decimal) -> str:
    """$28,401.00 / −$204.00。符号は負のときだけ付ける。"""
    amount = _to_cents(value)
    sign = MINUS if amount < 0 else ""
    return f"{sign}${abs(amount):,.2f}"


_UNIT_PRICE_MAX = Decimal("0.0001")


def unit_price(value: Decimal) -> str:
    """1 株の値段。$270.00 / $270.1234。ふつうは小数 2 桁、細かい値は 4 桁まで（末尾の 0 は落とす）。

    SBI の米国株の約定は小数 4 桁まで出る。2 桁に丸めると、SBI と同じ値を入れたのに違う値に見える
    （999999.9999 が「$1,000,000.00」になる）。編集の欄のプリフィル（`instruments_form._format_entry_price`）と同じ桁。
    """
    amount = value.quantize(_UNIT_PRICE_MAX, rounding=ROUND_HALF_UP)
    sign = MINUS if amount < 0 else ""
    amount = abs(amount)
    if amount == amount.quantize(_CENT):
        return f"{sign}${amount:,.2f}"
    return f"{sign}${amount.normalize():,f}"


def signed_money(value: Decimal) -> str:
    """+$1,983.00 / −$204.00。符号を必ず付ける。"""
    amount = _to_cents(value)
    sign = MINUS if amount < 0 else "+"
    return f"{sign}${abs(amount):,.2f}"


def percent(value: Decimal) -> str:
    """36.5% / −5.0%。小数第1位まで。符号は負のときだけ付ける（U+2212）。

    これまでの呼び出し元はすべて正の値（配当利回り等）だったため符号の扱いが
    無かったが、負の値を返す指標（営業利益率など。3d-3）で初めて負が渡るため
    ここで揃える。既存の正の値の見え方は変わらない。
    """
    amount = _to_tenth(value)
    sign = MINUS if amount < 0 else ""
    return f"{sign}{abs(amount)}%"


def signed_percent(value: Decimal) -> str:
    """+7.5% / −6.0%。符号を必ず付ける（丸めて 0 になる値だけは、向きが無いので 0.0%）。"""
    ratio = _to_tenth(value)
    if ratio == 0:
        return "0.0%"
    sign = MINUS if ratio < 0 else "+"
    return f"{sign}{abs(ratio)}%"


def yen(value: Decimal) -> str:
    """¥12,345 / −¥1,234。円未満は ROUND_HALF_UP で四捨五入し、符号は負のときだけ付ける。

    例: yen(Decimal("1234.5")) == "¥1,235" / yen(Decimal("-1234")) == "−¥1,234"
    """
    amount = value.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    sign = MINUS if amount < 0 else ""
    return f"{sign}¥{abs(amount):,.0f}"


def shares(value: Decimal) -> str:
    """120 株。"""
    return f"{value:,.0f} 株"


def ymd(value: date) -> str:
    """2026-09-05。"""
    return value.isoformat()


def month_day(value: date) -> str:
    """7月1日。"""
    return f"{value.month}月{value.day}日"


def slash_day(value: date) -> str:
    """7/1。合図の文の中の短い日付。"""
    return f"{value.month}/{value.day}"


def ymd_hm(value: datetime) -> str:
    """2026-07-27 16:10（JST）。naive な値は UTC とみなしてから変換する。

    naive 判定は tzinfo の有無でなく utcoffset() で行う（tzinfo があっても
    utcoffset() が None なら Python の仕様上 naive）。
    """
    aware = value if value.utcoffset() is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(JST).strftime("%Y-%m-%d %H:%M")


def ymd_from_utc(value: datetime) -> str:
    """2026-09-05。UTC の datetime を JST の暦日へ直してから返す。

    naive な値は UTC とみなす。naive 判定は tzinfo の有無でなく utcoffset()
    で行う（ymd_hm と同じ方式。tzinfo があっても utcoffset() が None なら
    Python の仕様上 naive）。
    """
    aware = value if value.utcoffset() is not None else value.replace(tzinfo=UTC)
    return ymd(aware.astimezone(JST).date())


def money_reading(value: Decimal) -> str:
    """読み上げ用。「プラス1,983ドル」。記号は読み上げても意味が伝わらないため、
    状態を語で言い直す（HOME_SCREEN.md 644-659行）。"""
    amount = _to_cents(value)
    sign = "マイナス" if amount < 0 else "プラス"
    body = f"{abs(amount):,.2f}"
    # ちょうど .00 のときだけ小数を省く。末尾のゼロを無条件に削ると
    # 1,233.50 が「1,233.5」になり、桁が1つ失われる
    if body.endswith(".00"):
        body = body[:-3]
    return f"{sign}{body}ドル"


def percent_reading(value: Decimal) -> str:
    """読み上げ用。「プラス10.2パーセント」。"""
    ratio = _to_tenth(value)
    sign = "マイナス" if ratio < 0 else "プラス"
    return f"{sign}{abs(ratio)}パーセント"


def usd_oku(value: Decimal) -> str:
    """ドルを億単位の短い表記にする（小数1桁で四捨五入し、末尾の 0 は落とす）。

    例: 12_345_000_000 → "123.5億"、100_000_000_000 → "1,000億"、0 → "0億"。
    負は "−" を前に付ける。業績推移のグラフ目盛りで使う（3d-3）。
    ⚠ 単位の「ドル」は付けない。目盛りの欄は幅が約44pxしかなく、
    「1000.0億ドル」では右端からはみ出した（2026-09-24 の実行確認）。
    米ドルであることは節の説明文（`financial_trends.py` の `_LEAD`）に書く。
    """
    oku = _to_tenth(value / Decimal("100000000"))
    sign = MINUS if oku < 0 else ""
    digits = f"{abs(oku):,.1f}".removesuffix(".0")
    return f"{sign}{digits}億"


def fiscal_period(end: date) -> str:
    """"2025年12月期" の形（年度末の年と月）。"""
    return f"{end.year}年{end.month}月期"
