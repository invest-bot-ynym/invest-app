"""銘柄詳細「AI の見立て」節のデータ読み出し（設計 B5）。

その銘柄で回答が1件以上ある最新のプロンプト（`kind="regular"`）だけを使う
（過去は履歴画面が担当。`src/ai/facts.py` の `_previous_text` と同じ取り方）。
"""

from sqlalchemy.orm import Session

from src.storage.analysis_repo import answers_for, latest_answered_prompt
from src.view.ai_opinions import AiOpinionsView, build_ai_opinions


def load_ai_opinions(session: Session, *, instrument_id: int, ticker: str) -> AiOpinionsView:
    """銘柄詳細「AI の見立て」節のデータを読み出して組み立てる。"""
    prompt = latest_answered_prompt(session, instrument_id=instrument_id, kind="regular")
    answers = answers_for(session, prompt.id) if prompt is not None else ()
    return build_ai_opinions(prompt, answers, ticker=ticker)
