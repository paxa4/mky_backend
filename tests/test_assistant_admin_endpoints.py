"""Служебные эндпоинты переиндексации ассистента (п. 6 аудита безопасности).

Раньше /admin/reindex и /admin/update/* работали без входа: любой мог
очистить индекс ассистента и нагрузить сервер.
"""

import os
import tempfile
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/mky_pytest.db")

import pytest
from fastapi.testclient import TestClient

import main
from auth import get_current_user

ENDPOINTS = [
    ("get", "/admin/update/status"),
    ("post", "/admin/update/run"),
    ("post", "/admin/update/site"),
    ("post", "/admin/update/docs"),
    ("post", "/admin/reindex"),
]


@pytest.fixture
def client(monkeypatch):
    started = []
    # настоящая переиндексация в тестах не нужна — подменяем фоновые задачи
    monkeypatch.setattr(main, "_run_reindex_bg", lambda: started.append("reindex"))
    monkeypatch.setattr(main, "_run_incremental_bg", lambda sources=None: started.append(("incremental", sources)))
    monkeypatch.setitem(main._bg_task_status, "running", False)
    test_client = TestClient(main.app)
    test_client.started = started
    yield test_client
    main.app.dependency_overrides.pop(get_current_user, None)


def _login_as(role):
    main.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, email=f"{role}@example.test", role=role, is_active=True,
    )


@pytest.mark.parametrize("method,path", ENDPOINTS)
def test_requires_login(client, method, path):
    main.app.dependency_overrides.pop(get_current_user, None)
    response = getattr(client, method)(path)
    assert response.status_code == 401, response.text
    assert client.started == []


@pytest.mark.parametrize("role", ["user", "operator", "domu_editor", "practice_expert"])
@pytest.mark.parametrize("method,path", ENDPOINTS)
def test_regular_roles_get_403(client, role, method, path):
    _login_as(role)
    response = getattr(client, method)(path)
    assert response.status_code == 403, response.text
    assert client.started == []


@pytest.mark.parametrize("role", ["admin", "methodist"])
@pytest.mark.parametrize("method,path", ENDPOINTS)
def test_assistant_admins_can_run_updates(client, role, method, path):
    _login_as(role)
    response = getattr(client, method)(path)
    assert response.status_code == 200, response.text
    if method == "post":
        assert len(client.started) == 1
