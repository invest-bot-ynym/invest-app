"""持っている銘柄の枠（core・rotation・multibagger の 3 つの横並び）。

枠の設計（docs/specs/2026-12-14-segment-roles-design.md）。
先頭の import は標準ライブラリだけ（Pyodide でも動く）。
"""

from __future__ import annotations

from enum import StrEnum


class Segment(StrEnum):
    CORE = "core"
    ROTATION = "rotation"
    MULTIBAGGER = "multibagger"
