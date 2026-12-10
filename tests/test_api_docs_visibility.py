"""Документация API не видна в продакшене (п. 9 аудита безопасности).

Раньше /docs и /openapi.json показывали всем полный список эндпоинтов.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
DOC_PATHS = ["/docs", "/redoc", "/openapi.json"]

PROBE = """
import json
from fastapi.testclient import TestClient
import main
client = TestClient(main.app)
print(json.dumps({path: client.get(path).status_code for path in %r}))
""" % (DOC_PATHS,)


def _status_codes(app_env):
    env = {
        **os.environ,
        "APP_ENV": app_env,
        "SECRET_KEY": "x" * 48,
        "PD_ENCRYPTION_KEY": "y" * 48,
        "DATABASE_URL": f"sqlite:///{tempfile.gettempdir()}/mky_docs_{app_env}.db",
        "RATE_LIMIT_ENABLED": "false",
    }
    result = subprocess.run(
        [sys.executable, "-c", PROBE], cwd=BACKEND_DIR, env=env,
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_docs_are_hidden_in_production():
    assert _status_codes("production") == {path: 404 for path in DOC_PATHS}


def test_docs_still_available_in_development():
    codes = _status_codes("development")
    assert codes == {path: 200 for path in DOC_PATHS}
