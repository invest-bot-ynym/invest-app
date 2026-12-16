"""別のサイトからの状態を変える送信（CSRF）かどうかの判定（C1 Task 9）。

ブラウザが自動で付ける `Sec-Fetch-Site` / `Origin` だけを見る。トークンをフォームへ
埋め込む方式は全テンプレートを触るので採らない。
"""

from collections.abc import Mapping
from urllib.parse import urlsplit

SAFE_METHODS: frozenset[str] = frozenset({"GET", "HEAD", "OPTIONS"})
CROSS_SITE_TEXT = "別のサイトからの送信は受け付けません"

# Sec-Fetch-Site がこの値なら、利用者自身の操作か同じオリジンからの送信
_TRUSTED_FETCH_SITES = frozenset({"same-origin", "none"})


def is_cross_site_request(method: str, headers: Mapping[str, str], host: str | None) -> bool:
    """別のサイトから来た、状態を変える送信なら True。

    判定の順: 読み取りメソッドは通す → Sec-Fetch-Site → Origin と Host の突き合わせ。
    どちらのヘッダーも無い送信（curl・TestClient など）は、CSRF がブラウザ経由でしか
    起きないので通す。
    """
    if method.upper() in SAFE_METHODS:
        return False
    lowered = {key.lower(): value for key, value in headers.items()}
    fetch_site = lowered.get("sec-fetch-site")
    if fetch_site is not None:
        return fetch_site.strip().lower() not in _TRUSTED_FETCH_SITES
    origin = lowered.get("origin")
    if origin is not None:
        if origin.strip().lower() == "null" or host is None:
            return True
        return urlsplit(origin).netloc.lower() != host.lower()
    return False
