"""Модерация каталога практик (баг 1 из ручной проверки).

Редактор Дома учителя через API видел неопубликованные заявки практик с контактами
кураторов и мог их публиковать/удалять, хотя в интерфейсе админка ему закрыта.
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
    ("get", "/api/admin/practices/", None),
    ("post", "/api/admin/practices/", {}),
    ("patch", "/api/admin/practices/999999", {}),
    ("delete", "/api/admin/practices/999999", None),
]


@pytest.fixture
def client():
    yield TestClient(main.app)
    main.app.dependency_overrides.pop(get_current_user, None)


def _login_as(role):
    main.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=1, email=f"{role}@example.test", role=role, is_active=True,
        last_name=None, first_name=None, middle_name=None,
    )


def _request(client, method, path, body):
    if body is None:
        return getattr(client, method)(path)
    return getattr(client, method)(path, json=body)


@pytest.mark.parametrize("role", ["domu_editor", "user", "operator", "practice_expert"])
@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_practice_moderation_forbidden(client, role, method, path, body):
    _login_as(role)
    response = _request(client, method, path, body)
    assert response.status_code == 403, response.text


@pytest.mark.parametrize("role", ["admin", "methodist"])
@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_practice_moderators_pass_access_check(client, role, method, path, body):
    _login_as(role)
    response = _request(client, method, path, body)
    # доступ есть: дальше обычные ответы (список, ошибка валидации пустого тела, «не найдено»)
    assert response.status_code in (200, 404, 422), response.text
