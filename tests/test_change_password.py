from fastapi.testclient import TestClient

import main
from database import Base, SessionLocal, engine
from models import EmailSendThrottle, User


def _client(monkeypatch):
    Base.metadata.create_all(bind=engine)
    reset_sent = []
    # Почта в этих тестах не важна — сразу пускаем после регистрации
    monkeypatch.setattr(main, "EMAIL_VERIFICATION_REQUIRED", False)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(main, "send_password_reset_email", lambda to, token: reset_sent.append((to, token)))
    return TestClient(main.app), reset_sent


def _cleanup(email):
    db = SessionLocal()
    try:
        db.query(User).filter(User.email == email).delete()
        db.query(EmailSendThrottle).filter(EmailSendThrottle.email == email).delete()
        db.commit()
    finally:
        db.close()


def _register_and_login(client, email, password="oldpass123"):
    assert client.post("/auth/register", json={"email": email, "password": password}).status_code == 201
    login = client.post("/auth/login", data={"username": email, "password": password})
    assert login.status_code == 200
    return login.json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _change(client, access_token, current, new):
    return client.post(
        "/auth/change-password",
        json={"current_password": current, "new_password": new},
        headers=_bearer(access_token),
    )


def test_change_password_success(monkeypatch):
    email = "change-ok@example.com"
    _cleanup(email)
    client, _ = _client(monkeypatch)
    tokens = _register_and_login(client, email)

    response = _change(client, tokens["access_token"], "oldpass123", "newpass123")
    assert response.status_code == 200
    assert response.json()["access_token"] and response.json()["refresh_token"]

    assert client.post("/auth/login", data={"username": email, "password": "oldpass123"}).status_code == 401
    assert client.post("/auth/login", data={"username": email, "password": "newpass123"}).status_code == 200
    _cleanup(email)


def test_change_password_wrong_current_is_400_and_keeps_session(monkeypatch):
    email = "change-wrong@example.com"
    _cleanup(email)
    client, _ = _client(monkeypatch)
    tokens = _register_and_login(client, email)

    response = _change(client, tokens["access_token"], "not-my-password", "newpass123")
    # именно 400, а не 401 — иначе фронтенд посчитает, что сессия истекла
    assert response.status_code == 400
    assert "неверно" in response.json()["detail"]
    # пароль не поменялся, сессия жива
    assert client.get("/auth/me", headers=_bearer(tokens["access_token"])).status_code == 200
    assert client.post("/auth/login", data={"username": email, "password": "oldpass123"}).status_code == 200
    _cleanup(email)


def test_change_password_rejects_same_and_short_password(monkeypatch):
    email = "change-rules@example.com"
    _cleanup(email)
    client, _ = _client(monkeypatch)
    tokens = _register_and_login(client, email)

    same = _change(client, tokens["access_token"], "oldpass123", "oldpass123")
    assert same.status_code == 422
    assert "не должен совпадать" in same.json()["detail"]
    assert _change(client, tokens["access_token"], "oldpass123", "1234567").status_code == 422
    _cleanup(email)


def test_change_password_requires_login(monkeypatch):
    client, _ = _client(monkeypatch)
    response = client.post(
        "/auth/change-password",
        json={"current_password": "oldpass123", "new_password": "newpass123"},
    )
    assert response.status_code == 401


def test_old_tokens_stop_working_after_change(monkeypatch):
    """Сессия на «другом устройстве» (старые токены) завершается, текущая получает новые токены."""
    email = "change-sessions@example.com"
    _cleanup(email)
    client, _ = _client(monkeypatch)
    other_device = _register_and_login(client, email)
    this_device = client.post("/auth/login", data={"username": email, "password": "oldpass123"}).json()

    new_tokens = _change(client, this_device["access_token"], "oldpass123", "newpass123").json()

    for old in (other_device, this_device):
        assert client.get("/auth/me", headers=_bearer(old["access_token"])).status_code == 401
        assert client.post("/auth/refresh", json={"refresh_token": old["refresh_token"]}).status_code == 401

    assert client.get("/auth/me", headers=_bearer(new_tokens["access_token"])).status_code == 200
    refreshed = client.post("/auth/refresh", json={"refresh_token": new_tokens["refresh_token"]})
    assert refreshed.status_code == 200
    assert client.get("/auth/me", headers=_bearer(refreshed.json()["access_token"])).status_code == 200
    _cleanup(email)


def test_old_tokens_stop_working_after_password_reset(monkeypatch):
    email = "reset-sessions@example.com"
    _cleanup(email)
    client, reset_sent = _client(monkeypatch)
    tokens = _register_and_login(client, email)

    client.post("/auth/forgot-password", json={"email": email})
    reset = client.post("/auth/reset-password", json={"token": reset_sent[0][1], "new_password": "newpass123"})
    assert reset.status_code == 200

    assert client.get("/auth/me", headers=_bearer(tokens["access_token"])).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    _cleanup(email)


def test_tokens_without_version_still_work_until_password_change(monkeypatch):
    """Токены, выданные до появления ver, не должны разлогинить всех после обновления."""
    email = "legacy-token@example.com"
    _cleanup(email)
    client, _ = _client(monkeypatch)
    _register_and_login(client, email)
    legacy = main.create_access_token({"sub": email})  # без ver — как старые токены
    assert client.get("/auth/me", headers=_bearer(legacy)).status_code == 200

    fresh = client.post("/auth/login", data={"username": email, "password": "oldpass123"}).json()
    _change(client, fresh["access_token"], "oldpass123", "newpass123")
    assert client.get("/auth/me", headers=_bearer(legacy)).status_code == 401
    _cleanup(email)
