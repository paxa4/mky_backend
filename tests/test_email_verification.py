from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

import main
from database import Base, SessionLocal, engine
from email_service import build_verification_link
from models import EmailSendThrottle, User


def _client(monkeypatch):
    Base.metadata.create_all(bind=engine)
    sent = []
    monkeypatch.setattr(main, "EMAIL_VERIFICATION_REQUIRED", True)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 0)
    monkeypatch.setattr(main, "send_verification_email", lambda to, token: sent.append((to, token)))
    return TestClient(main.app), sent


def _cleanup(email):
    db = SessionLocal()
    try:
        db.query(User).filter(User.email == email).delete()
        db.commit()
    finally:
        db.close()


def test_registration_requires_email_confirmation(monkeypatch):
    email = "verify-flow@example.com"
    _cleanup(email)
    client, sent = _client(monkeypatch)

    response = client.post("/auth/register", json={"email": email, "password": "secret123"})
    assert response.status_code == 201
    assert response.json()["email_verified"] is False
    assert len(sent) == 1 and sent[0][0] == email
    token = sent[0][1]
    assert "/verify-email?token=" in build_verification_link(token)

    # до подтверждения войти нельзя
    login = client.post("/auth/login", data={"username": email, "password": "secret123"})
    assert login.status_code == 403

    # повторная отправка письма
    resend = client.post("/auth/resend-verification", json={"email": email})
    assert resend.status_code == 200
    assert len(sent) == 2

    # подтверждение
    verify = client.post("/auth/verify-email", json={"token": token})
    assert verify.status_code == 200

    login = client.post("/auth/login", data={"username": email, "password": "secret123"})
    assert login.status_code == 200
    assert login.json()["user"]["email_verified"] is True

    # после подтверждения повторное письмо не отправляется
    client.post("/auth/resend-verification", json={"email": email})
    assert len(sent) == 2
    _cleanup(email)


def test_verify_email_rejects_bad_and_wrong_type_tokens(monkeypatch):
    client, _ = _client(monkeypatch)
    assert client.post("/auth/verify-email", json={"token": "garbage"}).status_code == 400
    access = main.create_access_token({"sub": "someone@example.com"})
    assert client.post("/auth/verify-email", json={"token": access}).status_code == 400


def test_resend_does_not_reveal_unknown_email(monkeypatch):
    client, sent = _client(monkeypatch)
    response = client.post("/auth/resend-verification", json={"email": "nobody@example.com"})
    assert response.status_code == 200
    assert sent == []


def test_resend_respects_cooldown(monkeypatch):
    email = "cooldown@example.com"
    _cleanup(email)
    client, sent = _client(monkeypatch)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 60)

    assert client.post("/auth/register", json={"email": email, "password": "secret123"}).status_code == 201
    assert len(sent) == 1

    # сразу после регистрации повторное письмо не уходит, но ответ тот же
    response = client.post("/auth/resend-verification", json={"email": email})
    assert response.status_code == 200
    assert response.json()["retry_after_seconds"] == 60
    assert len(sent) == 1

    # когда интервал прошёл — письмо уходит
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 0)
    client.post("/auth/resend-verification", json={"email": email})
    assert len(sent) == 2
    _cleanup(email)


def test_concurrent_registration_returns_400_not_500(monkeypatch):
    """
    Имитируем гонку: второй запрос «не видит» первого пользователя при проверке
    (как будто оба запроса прошли проверку одновременно) и упирается в UNIQUE в БД.
    """
    email = "race@example.com"
    _cleanup(email)
    client, sent = _client(monkeypatch)
    assert client.post("/auth/register", json={"email": email, "password": "secret123"}).status_code == 201

    monkeypatch.setattr(main, "_find_user_by_email", lambda db, value: None)
    response = client.post("/auth/register", json={"email": email, "password": "secret123"})
    assert response.status_code == 400
    assert len(sent) == 1  # второе письмо не ушло
    _cleanup(email)


def test_email_is_case_insensitive(monkeypatch):
    email = "case@example.com"
    _cleanup(email)
    client, sent = _client(monkeypatch)
    assert client.post("/auth/register", json={"email": "Case@Example.com", "password": "secret123"}).status_code == 201
    assert client.post("/auth/register", json={"email": "case@example.com", "password": "secret123"}).status_code == 400
    client.post("/auth/verify-email", json={"token": sent[0][1]})
    assert client.post("/auth/login", data={"username": "CASE@example.com", "password": "secret123"}).status_code == 200
    _cleanup(email)


def test_resend_slot_is_claimed_only_once(monkeypatch):
    email = "slot@example.com"
    _cleanup(email)
    _cleanup_throttle(email)
    _client(monkeypatch)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 60)
    db = SessionLocal()
    try:
        # первый запрос занимает слот, второй (пришедший сразу за ним) — уже нет
        assert main._claim_email_slot(db, email, main.EMAIL_PURPOSE_VERIFY) == 0
        assert main._claim_email_slot(db, email, main.EMAIL_PURPOSE_VERIFY) > 0
    finally:
        db.close()
    _cleanup_throttle(email)


# ── Задача 1: интервал повторной отправки считается по адресу ────────────────

def _cleanup_throttle(email):
    db = SessionLocal()
    try:
        db.query(EmailSendThrottle).filter(EmailSendThrottle.email == email).delete()
        db.commit()
    finally:
        db.close()


def _shift_last_sent(email, seconds_ago):
    """Делает вид, что последнее письмо ушло seconds_ago секунд назад."""
    db = SessionLocal()
    try:
        row = db.get(EmailSendThrottle, (email, main.EMAIL_PURPOSE_VERIFY))
        row.last_sent_at = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
        db.commit()
    finally:
        db.close()


def test_login_403_tells_when_resend_is_possible(monkeypatch):
    email = "login403@example.com"
    _cleanup(email)
    _cleanup_throttle(email)
    client, _ = _client(monkeypatch)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 60)
    client.post("/auth/register", json={"email": email, "password": "secret123"})

    login = client.post("/auth/login", data={"username": email, "password": "secret123"})
    assert login.status_code == 403
    detail = login.json()["detail"]
    assert detail["code"] == "email_not_verified"
    assert "не подтверждена" in detail["message"]
    assert 55 <= detail["retry_after_seconds"] <= 60

    # когда интервал прошёл — 0, кнопку можно нажимать сразу
    _shift_last_sent(email, 61)
    login = client.post("/auth/login", data={"username": email, "password": "secret123"})
    assert login.json()["detail"]["retry_after_seconds"] == 0
    _cleanup(email)
    _cleanup_throttle(email)


def test_resend_during_cooldown_says_how_long_to_wait(monkeypatch):
    """Сценарий бага: письмо при регистрации, сразу запрос со вкладки «Вход»."""
    email = "cooldown-honest@example.com"
    _cleanup(email)
    _cleanup_throttle(email)
    client, sent = _client(monkeypatch)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 60)
    client.post("/auth/register", json={"email": email, "password": "secret123"})
    assert len(sent) == 1

    _shift_last_sent(email, 20)
    data = client.post("/auth/resend-verification", json={"email": email}).json()
    assert data["throttled"] is True
    assert 39 <= data["retry_after_seconds"] <= 40
    assert "через" in data["message"]
    assert len(sent) == 1  # письмо не ушло — и сервер это честно сказал

    _shift_last_sent(email, 61)
    data = client.post("/auth/resend-verification", json={"email": email}).json()
    assert data["throttled"] is False
    assert data["retry_after_seconds"] == 60
    assert len(sent) == 2
    _cleanup(email)
    _cleanup_throttle(email)


def test_resend_answers_do_not_reveal_registration(monkeypatch):
    registered, unknown = "known-addr@example.com", "unknown-addr@example.com"
    for email in (registered, unknown):
        _cleanup(email)
        _cleanup_throttle(email)
    client, sent = _client(monkeypatch)
    monkeypatch.setattr(main, "EMAIL_RESEND_COOLDOWN_SECONDS", 60)
    client.post("/auth/register", json={"email": registered, "password": "secret123"})
    _shift_last_sent(registered, 61)  # письмо при регистрации было давно

    first = [client.post("/auth/resend-verification", json={"email": e}).json() for e in (registered, unknown)]
    second = [client.post("/auth/resend-verification", json={"email": e}).json() for e in (registered, unknown)]
    # первый запрос: одинаковый ответ «отправили»
    assert first[0] == first[1]
    # второй сразу за ним: одинаковое «подождите» (секунды могут отличаться на 1 из-за округления)
    assert second[0]["throttled"] is second[1]["throttled"] is True
    assert abs(second[0]["retry_after_seconds"] - second[1]["retry_after_seconds"]) <= 1
    assert [to for to, _ in sent] == [registered, registered]  # на неизвестный адрес писем нет
    for email in (registered, unknown):
        _cleanup(email)
        _cleanup_throttle(email)
