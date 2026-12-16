from collections.abc import Sequence
from dataclasses import dataclass

BENCHMARK_SYMBOL = "SPY"


@dataclass(frozen=True)
class HoldingTarget:
    symbol: str
    security_id: int | None
    out_of_scope: bool


@dataclass(frozen=True)
class CandidateTarget:
    symbol: str
    security_id: int
    radar_score: int


@dataclass(frozen=True)
class SelectionItem:
    symbol: str
    security_id: int | None
    basis: str
    rank: int
    radar_score: int | None
    status: str
    reason: str
    modes: tuple[str, ...]


def select_price_targets(
    holdings: Sequence[HoldingTarget],
    candidates: Sequence[CandidateTarget],
    *,
    benchmark_security_id: int,
    cap: int = 300,
    min_radar: int = 50,
) -> tuple[SelectionItem, ...]:
    """Select price targets from holdings, benchmark, and candidates with cap constraints."""
    items: list[SelectionItem] = []
    rank = 1

    # Process holdings: filter out out_of_scope, sort by symbol
    holding_items: list[SelectionItem] = []
    for holding in holdings:
        if holding.out_of_scope:
            # Drop out_of_scope holdings, don't create a row
            continue

        status = "selected"
        reason = ""
        if holding.security_id is None:
            status = "fetch_failed"
            reason = "securities に無い"

        holding_items.append(
            SelectionItem(
                symbol=holding.symbol,
                security_id=holding.security_id,
                basis="holding",
                rank=rank,
                radar_score=None,
                status=status,
                reason=reason,
                modes=("splits", "all"),
            )
        )
        rank += 1

    # Sort holdings by symbol
    holding_items.sort(key=lambda x: x.symbol)
    items.extend(holding_items)

    # Add benchmark (SPY)
    items.append(
        SelectionItem(
            symbol=BENCHMARK_SYMBOL,
            security_id=benchmark_security_id,
            basis="benchmark",
            rank=rank,
            radar_score=None,
            status="selected",
            reason="",
            modes=("all",),
        )
    )
    rank += 1

    # Count holdings for cap calculation (including fetch_failed)
    holdings_count = len(holding_items)

    # Get symbols that are already in holdings
    holding_symbols = {item.symbol for item in holding_items}

    # Process candidates: filter by min_radar and dedup with holdings
    filtered_candidates: list[CandidateTarget] = []
    for candidate in candidates:
        if candidate.radar_score >= min_radar and candidate.symbol not in holding_symbols:
            filtered_candidates.append(candidate)

    # Sort candidates: radar_score desc, then symbol asc, then security_id asc
    filtered_candidates.sort(
        key=lambda x: (-x.radar_score, x.symbol, x.security_id)
    )

    # Apply cap: cap counts holdings + selected candidates (not SPY)
    cap_remaining = cap - holdings_count
    selected_count = 0

    for candidate in filtered_candidates:
        if selected_count < cap_remaining:
            status = "selected"
            selected_count += 1
        else:
            status = "excluded_by_cap"

        reason = ""

        items.append(
            SelectionItem(
                symbol=candidate.symbol,
                security_id=candidate.security_id,
                basis="candidate",
                rank=rank,
                radar_score=candidate.radar_score,
                status=status,
                reason=reason,
                modes=("splits", "all"),
            )
        )
        rank += 1

    return tuple(items)
