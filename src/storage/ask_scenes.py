"""ホームの「AI 解説」に出す場面と、合図について聞いたかの判定（作り直し③ 設計 13 章・C 部の計画の判断 1・2・16）。

新しい記録は持たない。合図の行は最新の日の判定し直しで消えて作り直され、id が変わるので、
「聞いたか」は、保存済みの本文に入っている合図の事実と、回答の有無から決める。
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from src.ai.facts import is_etf, reports_signal
from src.ai.prompt import facts_from_json
from src.analysis.segments import Segment
from src.analysis.signals import SignalKind
from src.domain.signal_board import (
    ASKABLE_KINDS,
    THESIS_KINDS,
    ActionRank,
    OpenEvent,
    actions_for,
)
from src.domain.types import Holding
from src.storage.analysis_repo import StoredPrompt, answered_holdings
from src.storage.instruments_repo import list_instruments
from src.storage.models import CompanyMaterials
from src.storage.securities_repo import cik_for_symbol
from src.storage.settings_repo import load_settings
from src.storage.theses_repo import current_thesis, thesis_position


class AskReason(StrEnum):
    """場面の種類。定義の順に、先に済ませたいもの。"""

    SIGNAL = "signal"  # 公開の財務で決まる見直しの合図について、まだ聞いていない
    THESIS = "thesis"  # multibagger なのに仮説が未設定
    REPORT = "report"  # 今の決算について、まだ聞いていない


@dataclass(frozen=True)
class AskScene:
    """1 銘柄の場面。`kinds` は、まだ聞いていない合図（`SIGNAL` だけ）。"""

    ticker: str
    reason: AskReason
    kinds: tuple[SignalKind, ...] = ()


def asked_events(prompts: Sequence[StoredPrompt], events: Iterable[OpenEvent]) -> frozenset[int]:
    """もう聞いた合図の id。`prompts` は今の保有の、回答が 1 件以上ある本文。

    合図の発生日以後の本文に、その合図が「合図あり」と載っていれば聞いたとみなす（どこから開いた本文でもよい）。
    """
    facts = [(prompt.basis_date, facts_from_json(prompt.facts_json)) for prompt in prompts]
    return frozenset(
        event.event_id
        for event in events
        if any(
            basis_date >= event.occurred_on and reports_signal(found, event.kind)
            for basis_date, found in facts
        )
    )


def _unasked_kinds(
    holding: Holding, prompts: Sequence[StoredPrompt], *, thesis_enabled: bool
) -> tuple[SignalKind, ...]:
    events = [
        action.event
        for action in actions_for(holding)
        if action.rank is ActionRank.REVIEW
        and action.event.kind in ASKABLE_KINDS
        # 仮説の合図を止めている間は、本文にも載らない（聞いても消えない）
        and (thesis_enabled or action.event.kind not in THESIS_KINDS)
    ]
    asked = asked_events(prompts, events)
    return tuple(event.kind for event in events if event.event_id not in asked)


def load_ask_scenes(session: Session, holdings: Sequence[Holding]) -> tuple[AskScene, ...]:
    """持っている個別株の場面。1 銘柄に 1 つだけ、先に済ませたいものを出す。並びも同じ順（同じ種類は ticker の順）。"""
    thesis_enabled = load_settings(session).thesis_signals_enabled
    stored = {instrument.id: instrument for instrument in list_instruments(session)}
    scenes = []
    for holding in sorted(holdings, key=lambda h: h.ticker):
        instrument = None if holding.instrument_id is None else stored.get(holding.instrument_id)
        if instrument is None or is_etf(session, instrument):
            continue
        prompts = answered_holdings(
            session, instrument_id=instrument.id, position_no=instrument.position_no
        )
        kinds = _unasked_kinds(holding, prompts, thesis_enabled=thesis_enabled)
        if kinds:
            scenes.append(AskScene(holding.ticker, AskReason.SIGNAL, kinds))
            continue
        if (
            thesis_enabled
            and instrument.segment is Segment.MULTIBAGGER
            and current_thesis(session, instrument.id, thesis_position(instrument)) is None
        ):
            scenes.append(AskScene(holding.ticker, AskReason.THESIS))
            continue
        cik = cik_for_symbol(session, holding.ticker)
        materials = None if cik is None else session.get(CompanyMaterials, cik)
        period_end = None if materials is None else materials.basis_period_end
        if period_end is not None and all(p.basis_period_end != period_end for p in prompts):
            scenes.append(AskScene(holding.ticker, AskReason.REPORT))
    order = list(AskReason)
    return tuple(sorted(scenes, key=lambda scene: order.index(scene.reason)))
