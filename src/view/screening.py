"""スクリーニング画面の表示用データを組み立てる。
仕様 docs/specs/2026-07-30-screening-screen-design.md。

数値を文字列にするのはここだけ。テンプレートは描くだけにする。
棒の幅も % の整数まで計算してから渡す（テンプレートに掛け算をさせない）。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

from src.domain.list_state import ListState
from src.domain.screening import (
    Market,
    ScreeningPreset,
    ScreeningResult,
    ScreeningSnapshot,
    ScreeningStrategy,
    resolve_screening_state,
)
from src.storage.screening_scores_repo import StoredScore
from src.view import format as fmt
from src.view.badge import Status, StatusBadge
from src.view.common import ListCommon
from src.view.nav import build_nav
from src.view.sections import ErrorCardView, LinkChipView, NavItem

PATH = "/screening"

MARKET_ORDER: tuple[Market, ...] = (Market.US, Market.JP)
_MARKET_LABEL: dict[Market, str] = {Market.US: "米国株", Market.JP: "日本株"}

PRESET_ORDER: tuple[ScreeningPreset, ...] = (
    ScreeningPreset.CORE_DIVIDEND,
    ScreeningPreset.SATELLITE,
)
# 最終名（2026-08-28 裁定）。暫定名だった `長期候補` / `戦略候補` は廃止した。
# ⚠ アプリの既存の表示用語 `長期保有` / `戦略運用` と揃えるため
# （内部値 core_dividend / satellite は変えない）
_PRESET_LABEL: dict[ScreeningPreset, str] = {
    ScreeningPreset.CORE_DIVIDEND: "長期保有候補",
    ScreeningPreset.SATELLITE: "戦略運用候補",
}

# サテライト（戦略運用候補）でだけ出す戦略スコアの切り替え（F9）。
# コア配当は従来どおり Radar のままで、この切り替えは出さない。
STRATEGY_ORDER: tuple[ScreeningStrategy, ...] = (
    ScreeningStrategy.ROTATION,
    ScreeningStrategy.MULTIBAGGER,
)
_STRATEGY_LABEL: dict[ScreeningStrategy, str] = {
    ScreeningStrategy.ROTATION: "乗換（Rotation）",
    ScreeningStrategy.MULTIBAGGER: "育成（Multibagger）",
}

JP_NOTICE_TEXT = "日本株の評価ルールは設計中です。米国株とは別ルールで作ります。"
SOURCE_NOTE_TEXT = "スコアは財務・株価データからの定量計算です。AIの判断ではありません。"
EMPTY_TEXT = "条件に合う銘柄がありませんでした"
# 結果は在るのに全行がデータ不足へ回ったとき。EMPTY（結果0件）とは理由が違うので
# 文言を分ける——「条件に合わなかった」と「データが揃わなかった」を混同させない
ALL_SHORTAGE_TEXT = "評価軸が揃った銘柄がありません。内訳は下のデータ不足を開いてください"
_MISSING_TEXT = "? データ不足"
# 値が無い理由の3状態（scoring 4-7-3章）。記号は view/badge.py の既存表から採る
# ——`?` データ不足 / `!` 注意 / `－` 該当なし。新しい記号は足さない（仕様 3-5-d）。
# ⚠ 取得失敗を `? データ不足` と同じ文言にしない（scoring 3-2章）。
# 「値が取れていない」と「取りに行けなかった」では運用の対処が違う
_NOT_ACQUIRED_TEXT = "! 取得失敗"
# model_out_of_scope。指標側の `算出対象外`（値はあるが比率が成立しない）とは
# 別状態なので、同じ文言を使わない（scoring 4-7-3章）
_OUT_OF_SCOPE_TEXT = "－ 評価式の対象外"

# 算出できなかった行の見出し。全行が真のデータ不足なら仕様 3-5-b の文言のまま、
# 取得失敗・対象外が混ざる run では「データ不足」と言い切らない見出しに替える
_SHORTAGE_HEAD_MISSING = "データ不足"
_SHORTAGE_HEAD_MIXED = "算出できず"
# 見出しの記号。上の3状態と同じ表（view/badge.py の _SYMBOL）から採る
_SHORTAGE_SYMBOL_MISSING = "?"
_SHORTAGE_SYMBOL_MIXED = "!"
_SHORTAGE_NOTE_MISSING = (
    "データが揃わないため順位を付けていません。揃えば次回から一覧へ戻ります。"
)
_SHORTAGE_NOTE_MIXED = (
    "順位を付けていません。理由は銘柄ごとに違うので、下の内訳を確認してください。"
)

# 5軸は 0〜100、リスク減点だけ 0〜-30 を % に写す（仕様 3-3）
_RISK_FLOOR = 30

_AXES: tuple[tuple[str, str], ...] = (
    ("成長性", "growth"),
    ("収益性", "profitability"),
    ("財務健全性", "financial_health"),
    ("バリュエーション", "valuation"),
    ("テクニカル", "technical"),
)
# 欠損軸の表示に使う逆引き。軸の一覧は _AXES ひとつに保つ（二重管理を作らない）
AXIS_LABEL: dict[str, str] = {attr: label for label, attr in _AXES}


@dataclass(frozen=True)
class BreakdownAxisView:
    """内訳の1軸。棒の幅は % の整数で持つ（テンプレートは埋めるだけ）。"""

    label: str
    value_text: str
    bar_percent: int
    token: str
    is_missing: bool


@dataclass(frozen=True)
class ResultRowView:
    ticker: str
    name: str
    score_text: str
    reason_text: str
    caution_text: str
    change_badge: StatusBadge
    breakdown: tuple[BreakdownAxisView, ...]


@dataclass(frozen=True)
class ShortageRowView:
    """算出できなかった行（仕様 3-5-b）。

    ⚠ 順位・総合スコア・仮の0点を持たせない——算出不能と低評価を混同させないため。
    持つのはティッカー・銘柄名・欠けている軸だけ。

    `axis_lines` は状態ごとに1行（`? データ不足：成長性・収益性` の形）。
    ⚠ **3状態を1行へ混ぜない**（scoring 4-7-3章「画面では区別できる形で出す」）。
    該当が無い状態の行は作らないので、要素数は 0〜3。
    """

    ticker: str
    name: str
    axis_lines: tuple[str, ...]


@dataclass(frozen=True)
class ScreeningView:
    state: ListState
    nav: tuple[NavItem, ...]
    updated_at_text: str | None
    is_sample: bool
    # テンプレートに基本状態の分岐をさせない
    show_skeleton: bool = False
    tabs: tuple[LinkChipView, ...] = ()
    presets: tuple[LinkChipView, ...] = ()
    # サテライトのときだけ出る戦略スコアの切り替え（F9）。それ以外は空のまま
    strategies: tuple[LinkChipView, ...] = ()
    jp_notice_text: str | None = None
    count_text: str | None = None
    source_note_text: str | None = None
    empty_text: str | None = None
    rows: tuple[ResultRowView, ...] = ()
    # 通常ランキングの下に置く「データ不足」の一覧（仕様 3-5-b）。
    # 見出しの件数は算出不能となった銘柄数。0件なら節ごと出さない
    shortage_rows: tuple[ShortageRowView, ...] = ()
    shortage_count_text: str | None = None
    # 見出しの記号と、畳んだままでも読める内訳。取得失敗・対象外が混ざる run でだけ
    # 内訳を出す（全行が真のデータ不足なら見出しがそのまま内訳になっている）
    shortage_symbol: str | None = None
    shortage_breakdown_text: str | None = None
    shortage_note_text: str | None = None
    error: ErrorCardView | None = None


def _normalized(
    query: Mapping[str, str],
    market: Market,
    preset: ScreeningPreset,
    strategy: ScreeningStrategy,
) -> dict[str, str]:
    """チップのリンクに引き継ぐパラメータ。知らないものは落とす（仕様 4章）。"""
    params = {"market": market.value, "preset": preset.value, "strategy": strategy.value}
    scenario = query.get("scenario")
    if scenario:
        params["scenario"] = scenario
    return params


def _chip_href(params: Mapping[str, str], key: str, value: str) -> str:
    return f"{PATH}?{urlencode({**params, key: value})}"


def _tabs(params: Mapping[str, str], market: Market) -> tuple[LinkChipView, ...]:
    return tuple(
        LinkChipView(
            label=_MARKET_LABEL[option],
            href=_chip_href(params, "market", option.value),
            is_current=option is market,
        )
        for option in MARKET_ORDER
    )


def _presets(
    params: Mapping[str, str], preset: ScreeningPreset
) -> tuple[LinkChipView, ...]:
    return tuple(
        LinkChipView(
            label=_PRESET_LABEL[option],
            href=_chip_href(params, "preset", option.value),
            is_current=option is preset,
        )
        for option in PRESET_ORDER
    )


def _strategies(
    params: Mapping[str, str], strategy: ScreeningStrategy
) -> tuple[LinkChipView, ...]:
    return tuple(
        LinkChipView(
            label=_STRATEGY_LABEL[option],
            href=_chip_href(params, "strategy", option.value),
            is_current=option is strategy,
        )
        for option in STRATEGY_ORDER
    )


def _change_badge(result: ScreeningResult) -> StatusBadge:
    """前回比。▲ +3 / － 0 / ▼ -2 / － 初回（仕様 3-3 の表と一字一句）。"""
    if not result.has_previous or result.score_change is None:
        return StatusBadge(status=Status.UNCHANGED, label="初回")
    change = result.score_change
    if change > 0:
        return StatusBadge(status=Status.IMPROVED, label=f"+{change}")
    if change < 0:
        return StatusBadge(status=Status.WORSENED, label=f"-{abs(change)}")
    return StatusBadge(status=Status.UNCHANGED, label="0")


def _axis(label: str, value: int | None) -> BreakdownAxisView:
    # スコアの高さは区分ではないので、区分色（core / satellite）は使わない。
    # 金の塗りも避ける（同じカードに注意バッジが出ると 4.2.2章の配置制約に触れる）
    if value is None:
        return BreakdownAxisView(
            label=label,
            value_text=_MISSING_TEXT,
            bar_percent=0,
            token="text-secondary",
            is_missing=True,
        )
    return BreakdownAxisView(
        label=label,
        value_text=str(value),
        bar_percent=value,
        token="text-secondary",
        is_missing=False,
    )


def _risk_axis(value: int | None) -> BreakdownAxisView:
    if value is None:
        return BreakdownAxisView(
            label="リスク減点",
            value_text=_MISSING_TEXT,
            bar_percent=0,
            token="warning",
            is_missing=True,
        )
    if value == 0:
        # 減点なし。棒は出さず「－ 0」（仕様 3-3）
        return BreakdownAxisView(
            label="リスク減点",
            value_text="－ 0",
            bar_percent=0,
            token="warning",
            is_missing=False,
        )
    return BreakdownAxisView(
        label="リスク減点",
        value_text=f"{fmt.MINUS}{abs(value)}",
        bar_percent=round(abs(value) * 100 / _RISK_FLOOR),
        token="warning",
        is_missing=False,
    )


def _axes_text(axes: Sequence[str]) -> str:
    """軸の属性名を日本語ラベルへ。並びは内訳と同じ `_AXES` の順に揃える
    ——保存側から来る順（アルファベット順）をそのまま画面へ出さないため。
    """
    wanted = set(axes)
    return "・".join(label for attr, label in AXIS_LABEL.items() if attr in wanted)


def _shortage_row(result: ScreeningResult) -> ShortageRowView:
    """データ不足の1行。欠けている軸を日本語ラベルへ写すのはここ（仕様 3-5-b）。

    ⚠ 状態ごとに行を分ける。取得失敗・対象外を `? データ不足` へ畳むと、
    運用者が依存障害に気づけない（scoring 3-2章・4-7-3章）。
    """
    states = (
        (_MISSING_TEXT, result.insufficient_axes),
        (_NOT_ACQUIRED_TEXT, result.not_acquired_axes),
        (_OUT_OF_SCOPE_TEXT, result.out_of_scope_axes),
    )
    return ShortageRowView(
        ticker=result.ticker,
        name=result.name,
        axis_lines=tuple(
            f"{label}：{_axes_text(axes)}" for label, axes in states if axes
        ),
    )


@dataclass(frozen=True)
class _ShortageSummary:
    """算出できなかった行の見出し一式。テンプレートへ渡す形にしてから返す。"""

    symbol: str
    count_text: str
    breakdown_text: str | None
    note_text: str


def _shortage_summary(results: Sequence[ScreeningResult]) -> _ShortageSummary:
    """見出しは run の中身で決める。

    ⚠ **全行が取得失敗でも `データ不足（N銘柄）` と出さない**（scoring 3-2章）。
    畳んだ状態が既定なので、見出しだけを見て依存障害を見逃す。
    ⚠ 銘柄は**いちばん重い理由で1回だけ**数える（対象外 > 取得失敗 > データ不足。
    scoring の status と同じ優先順位）。状態ごとに数えると合計が銘柄数を超え、
    見出しの N と内訳が食い違う。
    """
    out_of_scope = sum(1 for r in results if r.out_of_scope_axes)
    not_acquired = sum(
        1 for r in results if not r.out_of_scope_axes and r.not_acquired_axes
    )
    insufficient = len(results) - out_of_scope - not_acquired

    if not out_of_scope and not not_acquired:
        # 仕様 3-5-b の文言そのまま。混ざっていないので内訳は要らない
        return _ShortageSummary(
            symbol=_SHORTAGE_SYMBOL_MISSING,
            count_text=f"{_SHORTAGE_HEAD_MISSING}（{len(results)}銘柄）",
            breakdown_text=None,
            note_text=_SHORTAGE_NOTE_MISSING,
        )

    parts = (
        (_MISSING_TEXT, insufficient),
        (_NOT_ACQUIRED_TEXT, not_acquired),
        (_OUT_OF_SCOPE_TEXT, out_of_scope),
    )
    return _ShortageSummary(
        symbol=_SHORTAGE_SYMBOL_MIXED,
        count_text=f"{_SHORTAGE_HEAD_MIXED}（{len(results)}銘柄）",
        breakdown_text="内訳：" + "／".join(
            f"{label} {count}銘柄" for label, count in parts if count
        ),
        note_text=_SHORTAGE_NOTE_MIXED,
    )


def _row(result: ScreeningResult, score: int) -> ResultRowView:
    """通常ランキングの1行。score は呼び出し側が取り出したもの。

    ⚠ 総合スコアを引数で受けるのは、ここへ来るのが「5評価軸が揃った行」だけだと
    呼び出し側で確定しているため（仕様 3-5-a）。欠損行は _shortage_row へ回る。
    """
    breakdown = tuple(
        _axis(label, getattr(result, attr)) for label, attr in _AXES
    ) + (_risk_axis(result.risk_deduction),)
    return ResultRowView(
        ticker=result.ticker,
        name=result.name,
        score_text=str(score),
        reason_text=result.reason,
        caution_text=result.caution,
        change_badge=_change_badge(result),
        breakdown=breakdown,
    )


def build_screening(
    snapshot: ScreeningSnapshot,
    *,
    market: Market,
    preset: ScreeningPreset,
    strategy: ScreeningStrategy = ScreeningStrategy.ROTATION,
    query: Mapping[str, str],
    current_path: str = PATH,
) -> ScreeningView:
    params = _normalized(query, market, preset, strategy)
    nav = build_nav(current_path)
    tabs = _tabs(params, market)

    if market is Market.JP:
        # 日本株は状態の外。結果を読みに行かないので、常に案内カードだけ。
        # データを読まない画面に最終更新・サンプルデータ表示は出さない（仕様 3-2）
        return ScreeningView(
            state=ListState.NORMAL,
            nav=nav,
            updated_at_text=None,
            is_sample=False,
            tabs=tabs,
            jp_notice_text=JP_NOTICE_TEXT,
        )

    state = resolve_screening_state(snapshot)
    show_updated_at = state is not ListState.LOADING
    common: ListCommon = {
        "state": state,
        "nav": nav,
        "updated_at_text": (
            fmt.ymd_hm(snapshot.updated_at)
            if show_updated_at and snapshot.updated_at
            else None
        ),
        "is_sample": snapshot.is_sample,
    }

    if state is ListState.LOADING:
        return ScreeningView(**common, show_skeleton=True)

    if state is ListState.ERROR:
        return ScreeningView(
            **common,
            error=ErrorCardView(
                message="データを取得できませんでした。",
                items=snapshot.error_unavailable_items,
                no_previous_note=None,
            ),
        )

    presets = _presets(params, preset)
    # 戦略の切り替えはサテライトでだけ出す（F9）。コア配当は Radar 固定で
    # 切り替えようが無いので、チップ自体を出さない
    strategies = (
        _strategies(params, strategy) if preset is ScreeningPreset.SATELLITE else ()
    )

    if state is ListState.EMPTY:
        # EMPTY でもタブ・チップは出す。切替手段まで消すと行き止まりになる（仕様 2章)
        return ScreeningView(
            **common,
            tabs=tabs,
            presets=presets,
            strategies=strategies,
            empty_text=EMPTY_TEXT,
        )

    # 5評価軸が揃った行だけを通常ランキングへ。1軸でも欠けた行は下の一覧へ回す
    # （仕様 3-5-a / 3-5-b）。総合スコアの有無がそのまま振り分けの基準になる
    # ——「揃っている⇔スコアを持つ」は ScreeningResult が保証しているため。
    # ⚠ 基準は score の有無ひとつに絞り、1回の走査で完全に二分する。
    # 別々の条件で2回走らせると、不変条件が変わったとき行が重複または消失する
    ranked: list[tuple[int, ScreeningResult]] = []
    shortage: list[ScreeningResult] = []
    for result in snapshot.results:
        if result.score is None:
            shortage.append(result)
        else:
            ranked.append((result.score, result))

    ranked.sort(key=lambda pair: -pair[0])
    rows = tuple(_row(result, score) for score, result in ranked)
    shortage_rows = tuple(_shortage_row(r) for r in shortage)
    summary = _shortage_summary(shortage) if shortage else None
    return ScreeningView(
        **common,
        tabs=tabs,
        presets=presets,
        strategies=strategies,
        count_text=f"{len(rows)}銘柄",
        source_note_text=SOURCE_NOTE_TEXT,
        rows=rows,
        # ⚠ 全行がデータ不足へ回っても捜査結果の節を消さない。消すと
        # 「順位が1件も出ていない理由」が画面のどこにも残らない。
        # データ不足の一覧は通常ランキングの「下」に置くもので、代わりではない
        empty_text=ALL_SHORTAGE_TEXT if not rows else None,
        shortage_rows=shortage_rows,
        shortage_count_text=summary.count_text if summary else None,
        shortage_symbol=summary.symbol if summary else None,
        shortage_breakdown_text=summary.breakdown_text if summary else None,
        shortage_note_text=summary.note_text if summary else None,
    )


# 保存側の軸名 → 画面側の属性名。`soundness` だけ呼び名が違う（同じ軸）。
# ⚠ 知らない軸名は KeyError で落とす。黙って捨てると、欠損理由が
# 画面から消えたことに誰も気づけない（軸は Axis の5つで閉じている）
_STORED_AXIS_FIELD: dict[str, str] = {
    "growth": "growth",
    "profitability": "profitability",
    "soundness": "financial_health",
    "valuation": "valuation",
    "technical": "technical",
}


def _view_axes(axes: Sequence[str]) -> tuple[str, ...]:
    """保存行の軸名を `AXIS_FIELDS` の属性名へ写す。"""
    return tuple(_STORED_AXIS_FIELD[name] for name in axes)


def build_snapshot_from_scores(
    scores: Sequence[StoredScore], *, updated_at: datetime | None
) -> ScreeningSnapshot:
    """保存済みスコア行を画面用スナップショットへ変換する（3b-5・3c-5）。

    ⚠ 総合スコアは**5軸がすべて揃った行だけ**保存済みの `final` を出し、1軸でも
    欠けた行は `None`（データ不足）にする。5軸が揃う⇔総合スコアを持つ、の整合は
    `ScreeningResult.__post_init__` が守っている。
    ⚠ 3b の頃は5軸が揃わないので `score=None` に固定していた。3c-5 で価格2軸が
    入り、揃った行が出るようになったので固定をやめた（固定のままだと、揃った行で
    `__post_init__` が例外を投げて画面ごと落ちる。2026-09-24 に本番コピーで発生）。
    ⚠ Radar 行の `final` は財務3軸だけから作る Radar Score（7-1章）。5軸が揃った
    Radar 行はその値を総合スコアの欄に出す。
    ⚠ 銘柄名は `screening_scores.name` から取る（`securities` と結合しない）。
    結合すると社名が変わったとき過去 run の表示まで書き換わる
    ——run は「その時点の記録」なので変わってはいけない。
    ⚠ **欠損の理由を落とさない。** 保存行は3状態を別々のタプルで持っているので、
    取得失敗・対象外をそのまま写す。写さないと全部が `? データ不足` に見え、
    運用者が依存障害を識別できなくなる（scoring 3-2章・4-7-3章）。
    """
    results = tuple(
        ScreeningResult(
            ticker=row.symbol,
            name=row.name,
            score=(
                row.final
                if all(row.axis_scores[axis] is not None for axis in _STORED_AXIS_FIELD)
                else None
            ),
            # 理由・注意は 3b では持たない（AI の文章は Phase 4）。
            # データ不足の行は本文を出さないので空文字で足りる
            reason="",
            caution="",
            growth=row.axis_scores["growth"],
            profitability=row.axis_scores["profitability"],
            # ⚠ 保存側は soundness、画面側は financial_health。名前が違うだけで同じ軸
            financial_health=row.axis_scores["soundness"],
            valuation=row.axis_scores["valuation"],
            technical=row.axis_scores["technical"],
            risk_deduction=row.risk_total,
            not_acquired_axes=_view_axes(row.not_acquired_axes),
            out_of_scope_axes=_view_axes(row.out_of_scope_axes),
        )
        for row in scores
    )
    return ScreeningSnapshot(results=results, updated_at=updated_at, is_sample=False)
