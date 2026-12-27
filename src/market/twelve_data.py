"""Twelve Data の time_series 応答の解析とクライアント（Phase 3c-1 Task 2）。

⚠ この層は「1銘柄分の取得」に責任を持つ。レート制限・複数銘柄のループは
呼び出し側（Task 3 以降）が担う。`http.py` の RateLimiter とは別枠
（Twelve Data はエラーを HTTP 200 本文でも返すため、共通の fetch_text は使えない）。
"""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import TYPE_CHECKING

# ⚠ httpx2 は型の注釈でだけ読み込み、使う `build_get_json` の中で読む。ブラウザ（Pyodide）には httpx2 が入らず、
# 応答の解析（`parse_time_series`）だけを使うため、この module の import が httpx2 に頼ると Worker で読めない（P3 Task 9）
if TYPE_CHECKING:
    import httpx2

_AUTH_STATUS = frozenset({401, 403})
_RETRYABLE_5XX = range(500, 600)
_TIME_SERIES_URL = "https://api.twelvedata.com/time_series"
_API_USAGE_URL = "https://api.twelvedata.com/api_usage"
# 1 系列で取る日足の本数の既定。価格 run（`PriceFetchRun.outputsize`）にも同じ値を記録する
DEFAULT_OUTPUTSIZE = 300


@dataclass(frozen=True)
class PriceBarValue:
    bar_date: date
    open_micros: int
    high_micros: int
    low_micros: int
    close_micros: int
    volume: int | None


class TwelveDataError(Exception):
    """銘柄単位の失敗（続行する）。code は API / HTTP のコード（不明なら None）。"""

    def __init__(self, message: str, *, code: int | None) -> None:
        super().__init__(message)
        self.code = code


class TwelveDataAuthError(TwelveDataError):
    """401 / 403。全体を止める。"""


class TwelveDataParseError(TwelveDataError):
    """`status` が ok の応答の `values` が壊れている（無い・形が違う・日付が重複する）。

    通信の失敗（同じく code が None）と見分けるための子クラス。親で捕まえる既存の呼び出しの動きは変わらない
    （作り直し② A 部の裁定 10。試しの日足の取得が、この系列だけを飛ばすために使う）。
    """


GetJson = Callable[[str, Mapping[str, str], Mapping[str, str]], tuple[int, object]]
# (url, params, headers) -> (HTTP ステータス, JSON を解析した値)
# ⚠ URL を引数にしたのは api_usage（Task 6）が time_series と別エンドポイントを
# 叩くため。time_series 固定だった当初の型から一般化した


def to_micros(text: str) -> int:
    """価格文字列を 1e-6 単位の整数へ変換する（D9）。

    配当調整後の値は小数第7位まで返ることがあるため、小数第6位（100万分の1ドル）に
    偶数丸め（ROUND_HALF_EVEN）で揃える。1ドルの100万分の1未満の差は指標に影響しない。

    数でない値・NaN・無限大・桁の大きすぎる値は、どれも ValueError にする（`Decimal` は比べるときや丸めるときにも
    `InvalidOperation` を投げる。漏れると、1 つの系列の壊れた値で、毎日の株価の取得の全体が止まる）。
    """
    try:
        value = Decimal(text)
        if value < 0:
            raise ValueError("負の値は扱えません")
        rounded = value.quantize(Decimal("0.000001"), rounding=ROUND_HALF_EVEN)
    except InvalidOperation as exc:
        raise ValueError(f"数値として解析できません: {text[:40]!r}") from exc
    return int(rounded * 1_000_000)


def _error_code(body: object) -> int | None:
    """本文が `{"status": "error", "code": ...}` なら code を取り出す（無ければ None）。"""
    if isinstance(body, dict) and body.get("status") == "error":
        code = body.get("code")
        return code if isinstance(code, int) else None
    return None


def parse_time_series(body: object) -> tuple[PriceBarValue, ...]:
    """`{"status": "ok", "values": [...]}` を日付昇順の `PriceBarValue` へ変換する。

    終値が 0（丸めて 0 を含む）の行は、足の無い日として捨てる。応答ごと拒むと、その 1 行が窓から消えるまで
    銘柄の全部の足が古いまま残るため。どの行も 0 なら、応答がおかしいので拒む。
    """
    if not isinstance(body, dict):
        raise TwelveDataError("応答がJSONオブジェクトではありません", code=None)

    if body.get("status") == "error":
        code = _error_code(body)
        message = "Twelve Data がエラーを返しました"
        if code in _AUTH_STATUS:
            raise TwelveDataAuthError(message, code=code)
        raise TwelveDataError(message, code=code)

    values = body.get("values")
    if not isinstance(values, list) or not values:
        raise TwelveDataParseError("values がありません", code=None)

    bars: dict[date, PriceBarValue] = {}
    for row in values:
        if not isinstance(row, dict):
            raise TwelveDataParseError("valuesの要素がJSONオブジェクトではありません", code=None)
        try:
            bar_date = date.fromisoformat(str(row["datetime"]))
            open_micros = to_micros(str(row["open"]))
            high_micros = to_micros(str(row["high"]))
            low_micros = to_micros(str(row["low"]))
            close_micros = to_micros(str(row["close"]))
            volume_text = str(row["volume"])
            volume = int(volume_text) if volume_text != "" else None
        except (KeyError, ValueError) as exc:
            raise TwelveDataParseError("valuesの値を解析できません", code=None) from exc
        if bar_date in bars:
            raise TwelveDataParseError(f"日付が重複しています: {bar_date.isoformat()}", code=None)
        bars[bar_date] = PriceBarValue(
            bar_date, open_micros, high_micros, low_micros, close_micros, volume
        )

    priced = tuple(bars[d] for d in sorted(bars) if bars[d].close_micros > 0)
    if not priced:
        raise TwelveDataParseError("終値がどれも 0 です", code=None)
    return priced


def _retry_wait(status: int, body: object) -> float | None:
    """再試行が要るなら待ち秒数を返す。不要なら None。"""
    if status == 429 or _error_code(body) == 429:
        return 60.0
    if status in _RETRYABLE_5XX:
        return 5.0
    return None


class TwelveDataClient:
    def __init__(
        self,
        api_key: str,
        *,
        get_json: GetJson,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._get_json = get_json
        self._sleep = sleep

    def time_series(
        self, symbol: str, *, adjust: str, outputsize: int = DEFAULT_OUTPUTSIZE
    ) -> tuple[PriceBarValue, ...]:
        params = {
            "symbol": symbol,
            "interval": "1day",
            "outputsize": str(outputsize),
            "adjust": adjust,
        }
        headers = {"Authorization": f"apikey {self._api_key}"}

        status, body = self._get_json(_TIME_SERIES_URL, params, headers)
        if status in _AUTH_STATUS:
            raise TwelveDataAuthError("認証に失敗しました", code=status)

        wait = _retry_wait(status, body)
        if wait is not None:
            self._sleep(wait)
            # ⚠ 再試行は1回だけ。この後は結果をそのまま扱い、もう一度は待たない。
            status, body = self._get_json(_TIME_SERIES_URL, params, headers)
            if status in _AUTH_STATUS:
                raise TwelveDataAuthError("認証に失敗しました", code=status)

        if status >= 400:
            raise TwelveDataError(f"取得できませんでした（HTTP {status}）", code=status)
        return parse_time_series(body)

    def api_usage(self) -> int:
        """本日の使用量（`daily_usage`）を取得する。

        ⚠ この呼び出し自体が1クレジット消費する（2026-09-23 実測）。
        呼び出し側で毎回呼ばない・必要な場面だけで使うこと。
        """
        headers = {"Authorization": f"apikey {self._api_key}"}
        status, body = self._get_json(_API_USAGE_URL, {}, headers)
        if status in _AUTH_STATUS:
            raise TwelveDataAuthError("認証に失敗しました", code=status)
        if status >= 400:
            raise TwelveDataError(f"使用量を取得できませんでした（HTTP {status}）", code=status)
        daily_usage = body.get("daily_usage") if isinstance(body, dict) else None
        if not isinstance(daily_usage, int):
            raise TwelveDataError("daily_usage を解析できません", code=None)
        return daily_usage


def build_get_json(client: "httpx2.Client", *, timeout: float = 60.0) -> GetJson:
    """`TwelveDataClient` へ渡す `get_json` を組み立てる（薄いI/O層）。"""
    from httpx2 import HTTPError

    def _get_json(
        url: str, params: Mapping[str, str], headers: Mapping[str, str]
    ) -> tuple[int, object]:
        try:
            response = client.get(
                url,
                params=params,
                headers=headers,
                timeout=timeout,
            )
        except HTTPError:
            # ⚠ 元の例外をつなげない（`from None`）。httpx の例外の文は要求の URL を含むことがあり、
            # traceback や記録に出ると URL（と、クエリに付けた値）が漏れる（P3 M6）
            raise TwelveDataError("取得できませんでした（通信エラー）", code=None) from None
        try:
            body: object = response.json()
        except ValueError:
            body = None
        return response.status_code, body

    return _get_json
