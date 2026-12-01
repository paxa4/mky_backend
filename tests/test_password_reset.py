from datetime import timedelta

from fastapi.testclient import TestClient

import auth
import main
from database import Base, SessionLocal, engine
from email_service import build_password_reset_link
from models import EmailSendThrottle, User


def _client(monkeypatch, cooldown=0):
    Base.metadata.create_all(bind=engine)
    verify_sent, reset_sent = [], []
    monkeypatch.setattr(main, "EMAIL_VERIFICATION_REQUIRED", True)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", cooldown)
    monkeypatch.setattr(main, "send_verification_email", lambda to, token: verify_sent.append((to, token)))
    monkeypatch.setattr(main, "send_password_reset_email", lambda to, token: reset_sent.append((to, token)))
    return TestClient(main.app), verify_sent, reset_sent


def _cleanup(*emails):
    db = SessionLocal()
    try:
        for email in emails:
            db.query(User).filter(User.email == email).delete()
            db.query(EmailSendThrottle).filter(EmailSendThrottle.email == email).delete()
        db.commit()
    finally:
        db.close()


def _register(client, email, password="oldpass123"):
    assert client.post("/auth/register", json={"email": email, "password": password}).status_code == 201


def _login(client, email, password):
    return client.post("/auth/login", data={"username": email, "password": password})


def test_full_password_reset_flow_and_email_becomes_verified(monkeypatch):
    email = "reset-flow@example.com"
    _cleanup(email)
    client, _, reset_sent = _client(monkeypatch)
    _register(client, email)
    assert _login(client, email, "oldpass123").status_code == 403  # почта ещё не подтверждена

    response = client.post("/auth/forgot-password", json={"email": email})
    assert response.status_code == 200
    assert response.json()["throttled"] is False
    assert len(reset_sent) == 1 and reset_sent[0][0] == email
    token = reset_sent[0][1]
    assert "/reset-password?token=" in build_password_reset_link(token)

    response = client.post("/auth/reset-password", json={"token": token, "new_password": "newpass123"})
    assert response.status_code == 200

    # старый пароль больше не подходит, новый — подходит,
    # и почта считается подтверждённой (пользователь доказал доступ к ящику)
    assert _login(client, email, "oldpass123").status_code == 401
    login = _login(client, email, "newpass123")
    assert login.status_code == 200
    assert login.json()["user"]["email_verified"] is True
    _cleanup(email)


def test_reset_link_works_only_once(monkeypatch):
    email = "reset-once@example.com"
    _cleanup(email)
    client, _, reset_sent = _client(monkeypatch)
    _register(client, email)
    client.post("/auth/forgot-password", json={"email": email})
    token = reset_sent[0][1]

    assert client.post("/auth/reset-password", json={"token": token, "new_password": "newpass123"}).status_code == 200
    again = client.post("/auth/reset-password", json={"token": token, "new_password": "hacker1234"})
    assert again.status_code == 400
    assert _login(client, email, "newpass123").status_code == 200
    _cleanup(email)


def test_older_link_stops_working_after_reset_with_newer_one(monkeypatch):
    email = "reset-two-links@example.com"
    _cleanup(email)
    client, _, reset_sent = _client(monkeypatch)
    _register(client, email)
    client.post("/auth/forgot-password", json={"email": email})
    client.post("/auth/forgot-password", json={"email": email})
    first, second = reset_sent[0][1], reset_sent[1][1]

    assert client.post("/auth/reset-password", json={"token": second, "new_password": "newpass123"}).status_code == 200
    assert client.post("/auth/reset-password", json={"token": first, "new_password": "other12345"}).status_code == 400
    _cleanup(email)


def test_forgot_password_does_not_reveal_unknown_email(monkeypatch):
    known, unknown = "reset-known@example.com", "reset-unknown@example.com"
    _cleanup(known, unknown)
    client, _, reset_sent = _client(monkeypatch)
    _register(client, known)

    answer_known = client.post("/auth/forgot-password", json={"email": known})
    answer_unknown = client.post("/auth/forgot-password", json={"email": unknown})
    assert answer_known.status_code == answer_unknown.status_code == 200
    assert answer_known.json() == answer_unknown.json()
    assert [to for to, _ in reset_sent] == [known]
    _cleanup(known, unknown)


def test_forgot_password_respects_cooldown(monkeypatch):
    email = "reset-cooldown@example.com"
    _cleanup(email)
    client, _, reset_sent = _client(monkeypatch, cooldown=60)
    _register(client, email)

    first = client.post("/auth/forgot-password", json={"email": email}).json()
    second = client.post("/auth/forgot-password", json={"email": email}).json()
    assert first["throttled"] is False
    assert second["throttled"] is True
    assert 55 <= second["retry_after_seconds"] <= 60
    assert len(reset_sent) == 1
    _cleanup(email)


def test_reset_cooldown_is_separate_from_verification_cooldown(monkeypatch):
    """Письмо подтверждения при регистрации не мешает сразу запросить сброс пароля."""
    email = "reset-separate@example.com"
    _cleanup(email)
    client, verify_sent, reset_sent = _client(monkeypatch, cooldown=60)
    _register(client, email)
    assert len(verify_sent) == 1
    assert client.post("/auth/forgot-password", json={"email": email}).json()["throttled"] is False
    assert len(reset_sent) == 1
    _cleanup(email)


def test_reset_rejects_bad_wrong_type_and_expired_tokens(monkeypatch):
    email = "reset-bad@example.com"
    _cleanup(email)
    client, verify_sent, _ = _client(monkeypatch)
    _register(client, email)

    def attempt(token):
        return client.post("/auth/reset-password", json={"token": token, "new_password": "newpass123"}).status_code

    assert attempt("garbage") == 400
    assert attempt(main.create_access_token({"sub": email})) == 400       # токен входа
    assert attempt(verify_sent[0][1]) == 400                              # ссылка подтверждения почты
    expired = auth._create_token(
        {"sub": email, "ver": 0}, auth.PASSWORD_RESET_TOKEN_TYPE, timedelta(minutes=-1)
    )
    assert attempt(expired) == 400
    assert attempt(auth.create_password_reset_token("nobody-here@example.com", 0)) == 400
    assert _login(client, email, "newpass123").status_code == 401  # пароль не поменялся
    _cleanup(email)


def test_reset_token_is_not_accepted_as_access_token(monkeypatch):
    client, _, _ = _client(monkeypatch)
    token = auth.create_password_reset_token("someone@example.com", 0)
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_reset_rejects_current_password(monkeypatch):
    email = "reset-same@example.com"
    _cleanup(email)
    client, _, reset_sent = _client(monkeypatch)
    _register(client, email, password="oldpass123")
    client.post("/auth/forgot-password", json={"email": email})
    token = reset_sent[0][1]

    same = client.post("/auth/reset-password", json={"token": token, "new_password": "oldpass123"})
    assert same.status_code == 422
    assert "не должен совпадать" in same.json()["detail"]
    # ссылка не израсходована — с другим паролем срабатывает
    assert client.post("/auth/reset-password", json={"token": token, "new_password": "newpass123"}).status_code == 200
    _cleanup(email)


def test_password_rules_for_reset_and_registration(monkeypatch):
    email = "reset-short@example.com"
    _cleanup(email)
    client, _, reset_sent = _client(monkeypatch)
    # регистрация с коротким паролем отклоняется сервером
    assert client.post("/auth/register", json={"email": email, "password": "short1"}).status_code == 422
    _register(client, email)
    client.post("/auth/forgot-password", json={"email": email})
    response = client.post("/auth/reset-password", json={"token": reset_sent[0][1], "new_password": "1234567"})
    assert response.status_code == 422
    # ссылка не израсходована — с нормальным паролем она срабатывает
    assert client.post("/auth/reset-password", json={"token": reset_sent[0][1], "new_password": "12345678"}).status_code == 200
    _cleanup(email)
