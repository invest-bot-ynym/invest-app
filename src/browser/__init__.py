"""ブラウザの中（Web Worker の Pyodide）でアプリを動かすための入口。

ここは alembic・内部の起動口・vault・B2 を読まない。環境変数 `INVESTMENT_DASHBOARD_RUNTIME=browser`
のときだけ `src/app.py` が分岐する（`runtime.py`）。
"""
