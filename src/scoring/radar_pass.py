"""Radar の通過判定（設計 7-1-1章・7-5章）。

⚠ **順位番号で実装しない**（7-5章）。順位の付け方（競技順位 1,1,3 か
密順位 1,1,2 か）で通過数が変わってしまう。しきい値で判定する:

1. 50点未満と算出不能を先に除く
2. 残りを並び順で並べ、`pass_count` 行目の最終スコアを cutoff とする
3. `最終スコア >= cutoff` をすべて通過させる
4. `pass_count` 行に満たなければ全件通過

⚠ 並び順に使う `securities.symbol` / `cik` / `id` は**値として受け取る**。
`src/scoring/` は DB を読まない。
"""

from collections.abc import Sequence
from dataclasses import dataclass

from src.scoring.radar_score import RadarScore
from src.scoring.rounding import round_half_up
from src.scoring.strategy_spec import ScoreStatus

# 7-1-1章。対象=1回のスクリーニング実行、単位=銘柄数、値の性質=既定上位通過数。
DEFAULT_PASS_COUNT = 300
# 7-1-1章。対象=1銘柄・1回のスクリーニング実行、単位=0〜100の無単位 Radar Score、
# 値の性質=通過の下限。⚠ 普段効かないことは不要である証拠にならない（安全弁）。
MINIMUM_PASS_SCORE = 50


@dataclass(frozen=True)
class RadarCandidate:
    """通過判定にかける1銘柄。

    `symbol` / `cik` / `security_id` は `securities` テーブルの実フィールドに対応する
    （7-5章が通称ではなく実フィールド名で並び順を固定している）。
    """

    security_id: int
    symbol: str
    cik: int | None
    score: RadarScore


@dataclass(frozen=True)
class RadarPassResult:
    """通過判定の結果。

    ⚠ `below_minimum`（50点未満）と `unscorable`（算出不能）を分ける。
    「悪いと測れた」と「測れなかった」は別物（3-3章と同じ理由）。
    """

    passed: tuple[RadarCandidate, ...]
    below_minimum: tuple[RadarCandidate, ...]
    unscorable: tuple[RadarCandidate, ...]
    cutoff: int | None


def _sort_key(candidate: RadarCandidate) -> tuple[int, str, int, int, int]:
    """7-5章の並び順。

    最終スコアの降順 → `securities.symbol` 昇順 → `securities.cik` 昇順（NULL は最後）
    → `securities.id` 昇順。
    """
    final = candidate.score.final
    if final is None:  # pragma: no cover - 呼び出し前に除外済み
        raise ValueError("算出不能の銘柄を並べようとしている")
    # cik の NULL を最後にするため、(NULL かどうか, 値) の2段で持つ。
    cik_is_null = 1 if candidate.cik is None else 0
    cik_value = 0 if candidate.cik is None else candidate.cik
    return (-final, candidate.symbol, cik_is_null, cik_value, candidate.security_id)


def select_passers(
    candidates: Sequence[RadarCandidate],
    *,
    pass_count: int = DEFAULT_PASS_COUNT,
    minimum: int = MINIMUM_PASS_SCORE,
) -> RadarPassResult:
    """Radar Score から通過銘柄を選ぶ。"""
    if pass_count < 1:
        raise ValueError(f"通過数は1以上で指定すること（受け取った値: {pass_count}）")
    if not (0 <= minimum <= 100):
        raise ValueError(
            f"最低通過点は0〜100で指定すること（受け取った値: {minimum}）"
        )

    seen_ids = set()
    for candidate in candidates:
        if not candidate.symbol.isascii():
            raise ValueError(
                f"symbol は正規化済み ASCII で渡すこと（7-5章）: {candidate.symbol!r}"
            )
        if candidate.security_id in seen_ids:
            raise ValueError(f"security_id が重複している: {candidate.security_id}")
        seen_ids.add(candidate.security_id)
        # ⚠ final を信用せず、base から導き直して照合する（7-5章）。
        # status と final が食い違っていると、通過判定が黙って狂う。
        base = candidate.score.base
        final = candidate.score.final
        if base.status is ScoreStatus.SCORED:
            if base.value is None:
                raise ValueError(
                    f"{candidate.symbol}: 算出済みなのに Base Score が無い"
                )
            if final != round_half_up(base.value):
                raise ValueError(
                    f"{candidate.symbol}: Radar Score が Base Score と整合しない"
                    f"（base から導かれる値: {round_half_up(base.value)} / "
                    f"受け取った値: {final}）"
                )
        elif final is not None:
            raise ValueError(
                f"{candidate.symbol}: 算出できていないのに Radar Score がある"
                f"（status: {base.status.value} / final: {final}）"
            )

    unscorable = tuple(c for c in candidates if c.score.final is None)
    scored = [c for c in candidates if c.score.final is not None]
    below_minimum = tuple(
        c for c in scored if c.score.final is not None and c.score.final < minimum
    )
    eligible = sorted(
        (c for c in scored if c.score.final is not None and c.score.final >= minimum),
        key=_sort_key,
    )

    if not eligible:
        return RadarPassResult(
            passed=(),
            below_minimum=below_minimum,
            unscorable=unscorable,
            cutoff=None,
        )

    if len(eligible) <= pass_count:
        cutoff = eligible[-1].score.final
    else:
        cutoff = eligible[pass_count - 1].score.final
    if cutoff is None:  # pragma: no cover - eligible は算出済みだけ
        raise ValueError("cutoff を決められなかった")

    passed = tuple(
        c for c in eligible if c.score.final is not None and c.score.final >= cutoff
    )
    return RadarPassResult(
        passed=passed,
        below_minimum=below_minimum,
        unscorable=unscorable,
        cutoff=cutoff,
    )
