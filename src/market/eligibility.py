"""母集団の適格判定（仕様 2-1-2章）。

三値にする。excluded（対象外だと分かっている）と pending（判定に必要な
情報が取れなかった）を混ぜない——後から解消すべきものが違うため。

実測では 13,137 件のうち約 43% が ETF。「財務データが無いから自然に落ちる」
に頼らず、ここで明示的に落として理由を残す（仕様 5-5章）。
"""

import re
from dataclasses import dataclass
from enum import StrEnum

from src.market.nasdaq_symbols import NasdaqSymbol
from src.market.sec_tickers import SecTicker

_PREFERRED_MARK = "$"

# 銘柄名（Security Name）に対する除外語（仕様 2-1-2章: ワラント・ユニット・
# 優先株・ADR）。単語境界（\b）で囲むこと。素朴な部分一致は普通株を巻き込む
# （"Unit" は "United Airlines" に、"Right" は "Bright Horizons" に当たる）。
#
# "Preferred" は単語境界だけでは足りない。証券の種別を表す語であると同時に、
# 会社名の一部でもあるため（実データで確認: PFBC = Preferred Bank、DFP、PSF が
# 誤爆する）。優先株の上場名はほぼ必ず種別語を伴うので、"Preferred Stock" /
# "Preferred Share(s)" / "Preferred Securities" の形に絞る。
_WARRANT_PATTERN = re.compile(r"\bWarrants?\b", re.IGNORECASE)
_UNIT_PATTERN = re.compile(r"\bUnits?\b", re.IGNORECASE)
_RIGHT_PATTERN = re.compile(r"\bRights?\b", re.IGNORECASE)
_PREFERRED_NAME_PATTERN = re.compile(
    r"\b(?:Preferred\s+(?:Stock|Shares?|Securities)|Preference\s+Shares?)\b", re.IGNORECASE
)
_DEPOSITARY_PATTERN = re.compile(r"\bDepositary\b", re.IGNORECASE)
# 上場している社債（"5.25% Subordinated Notes due 2061" など）。発行した会社と同じ CIK なので、外さないと
# 会社の財務のまま株の候補に並ぶ（2026-12-24 に写しの DB で 160 銘柄あまり）。"Bond" だけでは社名と投資信託
# （"Our Bond, Inc."・"Municipal Bond Trust"）に当たるので、社債の種別を表す語に絞る
_DEBT_PATTERN = re.compile(r"\b(?:Notes?|Debentures?|Mortgage\s+Bonds?)\b", re.IGNORECASE)
# 社名に "Note" などが入る会社の普通株は、社債として外さない
_COMMON_STOCK_PATTERN = re.compile(r"\b(?:Common|Ordinary|Capital)\s+(?:Stock|Shares?)\b", re.IGNORECASE)


class Eligibility(StrEnum):
    """母集団に入れるかどうか。値はそのまま DB に保存する。"""

    ELIGIBLE = "eligible"
    EXCLUDED = "excluded"
    PENDING = "pending"


class ExclusionReason(StrEnum):
    """excluded の理由。画面で「なぜ出てこないか」を説明するために持つ。"""

    ETF = "etf"
    TEST_ISSUE = "test_issue"
    PREFERRED = "preferred"
    WARRANT = "warrant"
    UNIT = "unit"
    RIGHT = "right"
    PREFERRED_NAME = "preferred_name"
    DEPOSITARY = "depositary"
    DEBT = "debt"


class PendingReason(StrEnum):
    """pending の理由。解消したら適格になりうる。"""

    NO_SEC_CIK = "no_sec_cik"


@dataclass(frozen=True)
class JudgedSecurity:
    """判定済みの1銘柄。securities テーブルへそのまま保存する。"""

    symbol: str
    name: str
    exchange: str | None
    is_etf: bool
    is_test_issue: bool
    financial_status: str | None
    cik: int | None
    eligibility: Eligibility
    reason: str | None


def _judge(
    symbol: NasdaqSymbol, cik: int | None
) -> tuple[Eligibility, ExclusionReason | PendingReason | None]:
    """上から順に見て、最初に当てはまったものを採る。

    より根本的な区分を先に見る:
    1. テスト銘柄（実在する証券ですらない）
    2. ETF（資産クラスが違う）
    3. 銘柄名から分かる非普通株（ワラント・ユニット・ライツ・優先株・ADR・社債）
    4. ACT Symbol の `$`（otherlisted 側の優先株。銘柄名に "Preferred" と
       書かれていない場合の保険。nasdaqlisted 側は act_symbol が常に
       None なのでここでは発火しない）
    5. CIK の有無（pending）
    """
    if symbol.is_test_issue:
        return Eligibility.EXCLUDED, ExclusionReason.TEST_ISSUE
    if symbol.is_etf:
        return Eligibility.EXCLUDED, ExclusionReason.ETF
    if _WARRANT_PATTERN.search(symbol.name):
        return Eligibility.EXCLUDED, ExclusionReason.WARRANT
    if _UNIT_PATTERN.search(symbol.name):
        return Eligibility.EXCLUDED, ExclusionReason.UNIT
    if _RIGHT_PATTERN.search(symbol.name):
        return Eligibility.EXCLUDED, ExclusionReason.RIGHT
    if _PREFERRED_NAME_PATTERN.search(symbol.name):
        return Eligibility.EXCLUDED, ExclusionReason.PREFERRED_NAME
    if _DEPOSITARY_PATTERN.search(symbol.name):
        return Eligibility.EXCLUDED, ExclusionReason.DEPOSITARY
    if _DEBT_PATTERN.search(symbol.name) and not _COMMON_STOCK_PATTERN.search(symbol.name):
        return Eligibility.EXCLUDED, ExclusionReason.DEBT
    if symbol.act_symbol and _PREFERRED_MARK in symbol.act_symbol:
        return Eligibility.EXCLUDED, ExclusionReason.PREFERRED
    if cik is None:
        return Eligibility.PENDING, PendingReason.NO_SEC_CIK
    return Eligibility.ELIGIBLE, None


def judge_universe(
    symbols: tuple[NasdaqSymbol, ...], sec_tickers: tuple[SecTicker, ...]
) -> tuple[JudgedSecurity, ...]:
    """symbol が重複していたら先に現れたものを採る（入力順を保つ）。"""
    cik_by_ticker = {row.ticker: row.cik for row in sec_tickers}
    judged: dict[str, JudgedSecurity] = {}
    for symbol in symbols:
        if symbol.symbol in judged:
            continue
        cik = cik_by_ticker.get(symbol.symbol)
        eligibility, reason = _judge(symbol, cik)
        judged[symbol.symbol] = JudgedSecurity(
            symbol=symbol.symbol,
            name=symbol.name,
            exchange=symbol.exchange,
            is_etf=symbol.is_etf,
            is_test_issue=symbol.is_test_issue,
            financial_status=symbol.financial_status,
            cik=cik if eligibility is not Eligibility.PENDING else None,
            eligibility=eligibility,
            # StrEnum なので str() でも同じ値になるが、既存コード
            # （instruments_repo の kind.value）に合わせて .value で揃える
            reason=reason.value if reason is not None else None,
        )
    return tuple(judged.values())
