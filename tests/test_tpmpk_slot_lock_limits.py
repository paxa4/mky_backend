"""Анонимная блокировка слотов ТПМПК (п. 8 аудита безопасности).

Раньше без входа можно было удерживать сколько угодно слотов: одна «сессия»
занимала все свободные слоты дня, и записаться не мог никто.
"""

import importlib
from datetime import time, timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from database import Base, get_db
from models import TPMPKSlotLock, TPMPKWorkingDay

tpmpk_router = importlib.import_module("api.tpmpk.router")


def _tpmpk_client_with_day():
    """Рабочий день 9:00–13:00 по 30 минут: 8 слотов."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    selected_date = tpmpk_router._irkutsk_today() + timedelta(days=2)
    db = SessionLocal()
    try:
        db.add(TPMPKWorkingDay(
            id=1, date=selected_date, is_open=True,
            open_time=time(9, 0), close_time=time(13, 0),
            lunch_start=None, lunch_end=None, slot_minutes=30,
        ))
        db.commit()
    finally:
        db.close()

    app = FastAPI()
    app.include_router(tpmpk_router.router)

    def override_get_db():
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app, raise_server_exceptions=False), SessionLocal, selected_date


SLOTS = ["09:00:00", "09:30:00", "10:00:00", "10:30:00", "11:00:00", "11:30:00", "12:00:00", "12:30:00"]


def _lock(client, selected_date, start_time, session_id):
    return client.post(
        "/api/tpmpk/slot-locks/",
        json={"date": selected_date.isoformat(), "start_time": start_time, "session_id": session_id},
    )


def _free_slots(client, selected_date):
    slots = client.get(f"/api/tpmpk/slots/?date={selected_date.isoformat()}").json()
    return [s["start_time"] for s in slots if s["is_available"]]


def test_one_session_holds_only_one_slot():
    client, SessionLocal, selected_date = _tpmpk_client_with_day()
    free_before = len(_free_slots(client, selected_date))

    for start_time in SLOTS[:4]:
        assert _lock(client, selected_date, start_time, "attacker-session-1").status_code == 201

    db = SessionLocal()
    try:
        locks = db.query(TPMPKSlotLock).all()
        assert [lock.start_time.strftime("%H:%M:%S") for lock in locks] == [SLOTS[3]]
    finally:
        db.close()
    # занят только последний выбранный слот
    assert len(_free_slots(client, selected_date)) == free_before - 1


def test_renewing_own_slot_is_not_limited():
    client, _, selected_date = _tpmpk_client_with_day()
    for _ in range(10):
        assert _lock(client, selected_date, "09:00:00", "normal-user-session").status_code == 201


def test_many_sessions_from_one_ip_are_limited(monkeypatch):
    monkeypatch.setattr(tpmpk_router, "MAX_SLOT_LOCKS_PER_IP", 3)
    client, _, selected_date = _tpmpk_client_with_day()
    free_before = len(_free_slots(client, selected_date))

    codes = [_lock(client, selected_date, start_time, f"attacker-session-{i:03d}").status_code
             for i, start_time in enumerate(SLOTS)]
    assert codes == [201, 201, 201] + [429] * (len(SLOTS) - 3)
    assert len(_free_slots(client, selected_date)) == free_before - 3


def test_ip_limit_frees_up_after_release(monkeypatch):
    monkeypatch.setattr(tpmpk_router, "MAX_SLOT_LOCKS_PER_IP", 1)
    client, _, selected_date = _tpmpk_client_with_day()
    assert _lock(client, selected_date, "09:00:00", "first-session").status_code == 201
    assert _lock(client, selected_date, "09:30:00", "second-session").status_code == 429

    released = client.request(
        "DELETE", "/api/tpmpk/slot-locks/",
        json={"date": selected_date.isoformat(), "start_time": "09:00:00", "session_id": "first-session"},
    )
    assert released.status_code == 200
    assert _lock(client, selected_date, "09:30:00", "second-session").status_code == 201


def test_lock_stores_client_ip():
    client, SessionLocal, selected_date = _tpmpk_client_with_day()
    assert _lock(client, selected_date, "09:00:00", "ip-check-session").status_code == 201
    db = SessionLocal()
    try:
        assert db.query(TPMPKSlotLock).one().locked_by_ip == "testclient"
    finally:
        db.close()
