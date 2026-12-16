"""配当 CSV の取り込み（`/settings/imports/...`）。"""

from datetime import UTC, datetime
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from src.importer.config import imports_dir
from src.importer.service import ImportRunResult, run_import
from src.importer.upload import (
    EMPTY_NAME_TEXT,
    UNNAMED_LABEL,
    safe_name,
    unique_target,
    upload_error,
)
from src.storage.deps import get_db_session

router = APIRouter()


def _import_redirect(
    result: ImportRunResult, rejected: tuple[tuple[str, str], ...] = ()
) -> RedirectResponse:
    """取込結果（と受け付けなかったファイル）をクエリにして /settings へ渡す。

    1件も無ければ `imported=none`（案内を出す）。`ok=` / `failed=` の形式は
    `parse_import_result_params` が読む既存のもの。
    """
    params: list[tuple[str, str]] = []
    for outcome in result.outcomes:
        if outcome.error is not None:
            params.append(("failed", f"{outcome.file_name}:{outcome.error}"))
        else:
            params.append(
                (
                    "ok",
                    f"{outcome.file_name}:{outcome.new_count}:{outcome.skipped_count}",
                )
            )
    for name, error in rejected:
        params.append(("failed", f"{name}:{error}"))
    if not params:
        return RedirectResponse(url="/settings?imported=none#imports", status_code=303)
    # 末尾の #imports で「データ取り込み」の節へ直接戻す（スマホで結果の行が画面外にならない）
    return RedirectResponse(
        url=f"/settings?{urlencode([('imported', '1'), *params])}#imports",
        status_code=303,
    )


@router.post("/settings/imports/run")
def imports_run(session: Session = Depends(get_db_session)) -> RedirectResponse:
    """data/imports/ の配当CSVを取り込み、結果をクエリで /settings へ渡す。"""
    return _import_redirect(run_import(session, imports_dir()))


@router.post("/settings/imports/upload")
async def imports_upload(
    request: Request, session: Session = Depends(get_db_session)
) -> RedirectResponse:
    """スマホから配当CSVを送って取り込む（クラウド配置 設計 5章）。

    受け付けたファイルを取込フォルダへ保存してから、既存の `run_import` でフォルダ全体を
    取り込む（フォルダに残っていた別のファイルも一緒に取り込まれる＝従来のボタンと同じ）。
    受け付けなかったファイルは `failed=<名前>:<理由>` で既存の結果表示に流す。
    multipart は `request.form()` で読む（Starlette 1.3 が自前で解析する。python-multipart は不要）。
    """
    form = await request.form()
    directory = imports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    rejected: list[tuple[str, str]] = []
    saved = 0
    for item in form.getlist("files"):
        if not isinstance(item, UploadFile):
            continue
        content = await item.read()
        error = upload_error(item.filename, len(content))
        name = safe_name(item.filename)
        if error is not None or name is None:
            rejected.append((name or UNNAMED_LABEL, error or EMPTY_NAME_TEXT))
            continue
        unique_target(directory, name, now).write_bytes(content)
        saved += 1
    result = run_import(session, directory) if saved else ImportRunResult(outcomes=())
    return _import_redirect(result, tuple(rejected))
