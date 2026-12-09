"""Доступ к диалогам с ассистентом (п. 5 аудита безопасности).

Раньше любой вошедший пользователь читал вопросы и email других людей
через /assistant/quality и мог ставить оценки чужим ответам.
"""

import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import routers.assistant as assistant
from auth import get_current_user
from database import Base, get_db
from models import AssistantChatMessage, AssistantChatSession, User, UserRole

ALICE_QUESTION = "Как записать ребёнка на ТПМПК? Мой телефон 8-900-000-00-00"


@pytest.fixture()
def env():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    db = SessionLocal()
    users = {}
    for role_name, email in [
        ("admin", "admin@example.test"),
        ("methodist", "methodist@example.test"),
        ("user", "alice@example.test"),
        ("user", "bob@example.test"),
        ("operator", "operator@example.test"),
    ]:
        role = db.query(UserRole).filter_by(role_name=role_name).first() or UserRole(role_name=role_name, permissions={})
        db.add(role)
        db.flush()
        user = User(email=email, password_hash="x", role_id=role.id, is_active=True)
        db.add(user)
        db.flush()
        users[email.split("@")[0]] = user.id

    alice_session = AssistantChatSession(
        session_key="alice-key", session_id="alice-session", access_scope="public",
        user_role="user", user_id=users["alice"], user_email="alice@example.test",
    )
    db.add(alice_session)
    db.flush()
    db.add(AssistantChatMessage(assistant_session_id=alice_session.id, turn_id="t1", role="user", content=ALICE_QUESTION))
    answer = AssistantChatMessage(assistant_session_id=alice_session.id, turn_id="t1", role="assistant", content="Ответ", message_metadata={})
    db.add(answer)
    db.commit()
    answer_id = answer.id
    db.close()

    app = FastAPI()
    app.include_router(assistant.router)

    def override_get_db():
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()

    current = {"user": None}

    # Как настоящий get_current_user: пользователь из сессии БД текущего запроса
    def override_current_user(db=Depends(get_db)):
        if current["user"] is None:
            raise HTTPException(status_code=401, detail="Not authenticated")
        return db.get(User, users[current["user"]])

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = override_current_user

    client = TestClient(app)

    def as_user(name):
        current["user"] = name
        return client

    return as_user, answer_id


def _all_requests(client, answer_id):
    return {
        "list": client.get("/assistant/quality"),
        "get": client.get(f"/assistant/quality/{answer_id}"),
        "rate": client.post(f"/assistant/quality/{answer_id}", json={"score": 1, "comment": "чужая оценка"}),
    }


def test_anonymous_gets_401(env):
    as_user, answer_id = env
    for name, response in _all_requests(as_user(None), answer_id).items():
        assert response.status_code == 401, name


@pytest.mark.parametrize("name", ["bob", "operator"])
def test_other_users_cannot_read_or_rate_someone_elses_dialog(env, name):
    as_user, answer_id = env
    responses = _all_requests(as_user(name), answer_id)
    for key, response in responses.items():
        assert response.status_code == 403, (key, response.text)
        assert ALICE_QUESTION not in response.text
        assert "alice@example.test" not in response.text


@pytest.mark.parametrize("name", ["admin", "methodist"])
def test_staff_can_review_quality(env, name):
    as_user, answer_id = env
    client = as_user(name)
    listing = client.get("/assistant/quality")
    assert listing.status_code == 200
    assert listing.json()["count"] == 1
    assert client.get(f"/assistant/quality/{answer_id}").status_code == 200
    rated = client.post(f"/assistant/quality/{answer_id}", json={"score": 4})
    assert rated.status_code == 200
    assert rated.json()["manual_quality"]["score"] == 4


def test_owner_can_rate_own_answer_but_not_list_everything(env):
    as_user, answer_id = env
    client = as_user("alice")
    assert client.get("/assistant/quality").status_code == 403
    assert client.get(f"/assistant/quality/{answer_id}").status_code == 200
    rated = client.post(f"/assistant/quality/{answer_id}", json={"score": 5, "comment": "спасибо"})
    assert rated.status_code == 200
    assert rated.json()["manual_quality"]["score"] == 5
