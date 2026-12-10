"""Лимит анонимной подачи практик (баг 3 из ручной проверки).

Раньше `POST /api/practices/submit/` без входа можно было отправлять без ограничений:
15 заявок подряд — все 201, очередь модерации и журнал засоряются.
"""

import os
import tempfile

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/mky_pytest.db")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from rate_limit import RateLimitMiddleware, find_rate_limit_rule


def test_practice_submission_has_rate_limit_rule():
    rule = find_rate_limit_rule("POST", "/api/practices/submit/")
    assert rule is not None
    assert rule.limit <= 10
    assert find_rate_limit_rule("GET", "/api/practices/") is None


def test_burst_of_anonymous_submissions_is_cut_off():
    app = FastAPI()

    @app.post("/api/practices/submit/")
    def submit():
        return {"ok": True}

    app.add_middleware(RateLimitMiddleware, enabled=True)
    client = TestClient(app)
    codes = [client.post("/api/practices/submit/").status_code for _ in range(15)]
    assert codes.count(200) == find_rate_limit_rule("POST", "/api/practices/submit/").limit
    assert codes[-1] == 429
