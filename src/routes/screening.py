"""スクリーニング（`/screening`）。"""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from src.domain.screening import Market, ScreeningPreset, ScreeningStrategy
from src.routes.common import templates
from src.samples.screening_scenarios import (
    SCREENING_DEFAULT_SCENARIO,
    get_screening_scenario,
)
from src.storage.deps import get_db_session
from src.storage.screening_scores_repo import read_published
from src.view.screening import build_screening, build_snapshot_from_scores

router = APIRouter()


@router.get("/screening", response_class=HTMLResponse)
def screening(
    request: Request,
    market: str = Market.US.value,
    preset: str = ScreeningPreset.CORE_DIVIDEND.value,
    strategy: str = ScreeningStrategy.ROTATION.value,
    scenario: str | None = None,
    session: Session = Depends(get_db_session),
) -> HTMLResponse:
    """スクリーニング。既定は DB の実データ。?scenario= 指定時だけダミー表示。

    market / preset / strategy / scenario とも未知の値は 404
    （開発用の切替なので黙って既定へ落とさない。jp でも検証だけはする）。
    ⚠ `strategy` は `preset=satellite` のときだけ効く（F9）。それ以外の
    プリセットは従来どおり Radar を出す。
    """
    try:
        market_value = Market(market)
        preset_value = ScreeningPreset(preset)
        strategy_value = ScreeningStrategy(strategy)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="その表示はありません") from exc

    snapshot = None
    # ⚠ 米国株のときだけ読む。日本株は `build_screening` が案内だけを返すので、
    # 読んでも結果は必ず捨てられる（仕様 3-2「日本株は結果を読まない」）。
    # 読みに行くと、マイグレーション未適用のときに無関係な例外ログまで出る。
    if scenario is None and market_value is Market.US:
        # ⚠ スコアと完了日時は1回の読み取りでまとめて取る。別々に読むと、
        # 途中で公開 run が切り替わったとき別 run の日時を並べてしまう。
        # ⚠ **主データの障害は握り潰さない。**SQLAlchemyError はそのまま
        # `db_not_ready`（`:183`）へ伝播させ、状態と手順を出して終わる。
        # ここで捨てると、接続断・ロック・マイグレーション未適用のどれでも
        # 画面が架空のサンプル銘柄で埋まり、読めなかった事実が誰にも届かない。
        # ⚠ ホーム画面が握り潰しているのは `list_rule_changes`（`:245`）のような
        # 補助情報だけで、主データは常に実物。ここは主データなので別物。
        # ⚠ サテライトのときだけ選んだ戦略のスコアを読む。それ以外は Radar
        # （F9。`strategy` はサテライト以外では無視する）。
        score_kind = (
            strategy_value.value
            if preset_value is ScreeningPreset.SATELLITE
            else "radar"
        )
        published = read_published(session, score_kind=score_kind)
        if published is not None and published.scores:
            # 最終更新は公開 run が完了した時刻（market 5-8章「最後に成功した
            # 日時を出す」）。⚠ 評価の基準日時（as_of）とは別物。
            snapshot = build_snapshot_from_scores(
                published.scores, updated_at=published.finished_at
            )

    if snapshot is None:
        # 公開 run が無ければサンプル表示のまま。0件表示にすると
        # 「条件に合わなかった」と読めてしまうが、実際はまだ計算していないだけ。
        # ⚠ 実データ側からここへ来る理由は2つあるが、扱いは同じでよい。
        #   1. 公開 run が無い（3a〜3b のバッチをまだ流していない）
        #   2. 公開 run はあるがスコアが0件
        # 2 は `_score_and_publish` が `if not prepared` で「1銘柄も計算できな
        # かった」run を公開せず failed で閉じるため、通常は起きない。仮に
        # 起きても「まだ計算していない」と同じ状態なので、1 と同じ扱いでよい。
        # ⚠ **DB を読めなかった場合はここへ来ない**（上で db_not_ready へ伝播）
        try:
            snapshot = get_screening_scenario(
                SCREENING_DEFAULT_SCENARIO if scenario is None else scenario,
                preset_value,
            )
        except KeyError as exc:
            raise HTTPException(
                status_code=404, detail="そのシナリオはありません"
            ) from exc

    return templates.TemplateResponse(
        request=request,
        name="screening.html",
        context={
            "view": build_screening(
                snapshot,
                market=market_value,
                preset=preset_value,
                strategy=strategy_value,
                query=dict(request.query_params),
                current_path="/screening",
            )
        },
    )
