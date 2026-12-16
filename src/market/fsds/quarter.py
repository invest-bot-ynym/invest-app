"""FSDS の四半期（計画 B-3 の Task 1）。

⚠ 「今日から直近12四半期」を導く関数はここに置かない（計画 D4）。
公開ラグを仮定することになり、仮定がずれると取り逃すか 404 を誤読する。
取得する四半期は呼び出し側が明示する。
"""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date

_BASE_URL = "https://www.sec.gov/files/dera/data/financial-statement-data-sets"


@dataclass(frozen=True)
class Quarter:
    """FSDS の1四半期（設計 docs/specs/2026-09-19-fsds-import-design.md 3節）。"""

    year: int
    quarter: int

    def __post_init__(self) -> None:
        if not 1 <= self.quarter <= 4:
            raise ValueError(f"四半期は1〜4です: {self.quarter}")

    @classmethod
    def parse(cls, text: str) -> "Quarter":
        """`2025q1` の形だけを受ける。

        ⚠ 大文字（`2025Q1`）は受けない。URL 側が小文字なので、
        受けると同じ四半期に2つの表記ができ、キャッシュのキーがぶれる。
        ⚠ `str.isdigit()` は全角数字も真になるので使わない
        （`src/scoring/periods.py` の `grid_month` と同じ理由）。
        """
        if len(text) != 6 or text[4] != "q":
            raise ValueError(f"四半期の書式が違います: {text!r}")
        digits = text[:4] + text[5]
        if not all(c in "0123456789" for c in digits):
            raise ValueError(f"四半期の書式が違います: {text!r}")
        return cls(year=int(text[:4]), quarter=int(text[5]))

    def __str__(self) -> str:
        return f"{self.year}q{self.quarter}"

    def zip_name(self) -> str:
        return f"{self}.zip"

    def zip_url(self) -> str:
        return f"{_BASE_URL}/{self.zip_name()}"

    def start_date(self) -> date:
        return date(self.year, 3 * (self.quarter - 1) + 1, 1)

    def end_date(self) -> date:
        month = 3 * self.quarter
        return date(self.year, month, monthrange(self.year, month)[1])
