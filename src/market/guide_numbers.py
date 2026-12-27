"""合図の説明の数字のファイル（置き場③の `guides.json`）の形と検査（作り直し② C 部 Task 5）。

過去のデータでの試しの結果を、整数だけで持つ。許す試し・値の名前・限界の鍵はこのモジュールの表で
決める。毎日の処理（Actions）は前の置き場③の分を検査して写し、端末も同じ検査で読む。
先頭の import は標準ライブラリだけ（Pyodide でも動く）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

GUIDES_FORMAT = 1
MAX_GUIDES_BYTES = 64 * 1024
# 試しの名前 → その試しが持つ値の名前
TRIAL_VALUES: dict[str, frozenset[str]] = {
    "T1": frozenset({"days", "mean_pct", "bad_pct"}),
    "T3": frozenset({"width_pct", "alerts", "recovered", "alerts_per_10_years"}),
    "T6": frozenset({"with_mean_pct", "with_bad_pct", "without_mean_pct", "without_bad_pct"}),
}
# 数字の限界（画面が注記にする）
LIMITS = frozenset({"survivors_only", "industry_data", "bad_bars"})

_BODY_KEYS = frozenset({"format", "rules_version", "trials"})
_TRIAL_KEYS = frozenset({"from", "to", "count", "values", "limits"})
_VERSION_RE = re.compile(r"[a-z0-9-]{1,40}")
_MONTH_RE = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_COUNT_RANGE = (0, 10_000_000)
_VALUE_RANGE = (-9999, 9_999_999)


class GuidesError(ValueError):
    """`guides.json` が、決めた形・範囲に合わない。"""


@dataclass(frozen=True)
class GuideTrial:
    from_month: str  # YYYY-MM
    to_month: str
    count: int
    values: Mapping[str, int]
    limits: tuple[str, ...]


@dataclass(frozen=True)
class Guides:
    rules_version: str
    trials: Mapping[str, GuideTrial]


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise GuidesError("JSON のキーが重複している")
        result[key] = value
    return result


def _reject_constant(name: str) -> object:
    raise GuidesError("JSON に NaN・Infinity は使えない")


def _loads(data: bytes) -> object:
    if not isinstance(data, bytes | bytearray | memoryview):
        raise GuidesError("guides.json がバイト列でない")
    raw = bytes(data)
    if len(raw) > MAX_GUIDES_BYTES:
        raise GuidesError(f"guides.json が {MAX_GUIDES_BYTES} バイトを超える")
    try:
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except GuidesError:
        raise
    except (ValueError, RecursionError):  # UnicodeDecodeError を含む
        raise GuidesError("guides.json が UTF-8 の JSON として読めない") from None


def _checked_int(value: object, bounds: tuple[int, int], name: str) -> int:
    low, high = bounds
    if not isinstance(value, int) or type(value) is not int or not low <= value <= high:
        raise GuidesError(f"{name} が {low}〜{high} の整数でない")
    return value


def _checked_text(value: object, pattern: re.Pattern[str], name: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise GuidesError(f"{name} の形が違う")
    return value


def _checked_trial(name: str, raw: object) -> GuideTrial:
    if not isinstance(raw, dict) or set(raw) != _TRIAL_KEYS:
        raise GuidesError(f"{name} の欄が決めた形と違う")
    from_month = _checked_text(raw["from"], _MONTH_RE, f"{name} の from")
    to_month = _checked_text(raw["to"], _MONTH_RE, f"{name} の to")
    if from_month > to_month:
        raise GuidesError(f"{name} の from が to より後")
    values = raw["values"]
    if not isinstance(values, dict) or set(values) != TRIAL_VALUES[name]:
        raise GuidesError(f"{name} の values の名前が、試しの表と違う")
    limits = raw["limits"]
    if (
        not isinstance(limits, list)
        or not all(isinstance(key, str) and key in LIMITS for key in limits)
        or len(set(limits)) != len(limits)
    ):
        raise GuidesError(f"{name} の limits が、決めた鍵の重複の無い並びでない")
    return GuideTrial(
        from_month=from_month,
        to_month=to_month,
        count=_checked_int(raw["count"], _COUNT_RANGE, f"{name} の count"),
        values={
            key: _checked_int(value, _VALUE_RANGE, f"{name} の {key}")
            for key, value in values.items()
        },
        limits=tuple(limits),
    )


def parse_guides(data: bytes) -> Guides:
    """`guides.json` を検査して読む。外れたら `GuidesError`。"""
    body = _loads(data)
    if not isinstance(body, dict) or set(body) != _BODY_KEYS:
        raise GuidesError("guides.json の欄が決めた形と違う")
    if type(body["format"]) is not int or body["format"] != GUIDES_FORMAT:
        raise GuidesError("guides.json の format が違う")
    rules_version = _checked_text(body["rules_version"], _VERSION_RE, "rules_version")
    trials = body["trials"]
    if not isinstance(trials, dict) or not set(trials) <= set(TRIAL_VALUES):
        raise GuidesError("trials が、決めた試しの表と違う")
    return Guides(
        rules_version=rules_version,
        trials={name: _checked_trial(name, raw) for name, raw in trials.items()},
    )


def guides_bytes(guides: Guides) -> bytes:
    """検査した後の値の、正規の JSON（置き場③へ写す形）。"""
    body = {
        "format": GUIDES_FORMAT,
        "rules_version": guides.rules_version,
        "trials": {
            name: {
                "from": trial.from_month,
                "to": trial.to_month,
                "count": trial.count,
                "values": dict(trial.values),
                "limits": list(trial.limits),
            }
            for name, trial in guides.trials.items()
        },
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
