from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
import zipfile

import openpyxl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import ColumnDefault, create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from auth import create_access_token
from database import Base, get_db
from models import Article, AuditLog, CertificateTemplate, GeneratedCertificate, TemplateTextElement, User, UserRole
from routers import certificates, dashboard

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
YEAR_START = datetime(2026, 8, 31, 16, tzinfo=timezone.utc)  # September 1 in Irkutsk.


@pytest.fixture()
def client(monkeypatch, tmp_path):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)

    monkeypatch.setattr(dashboard, "datetime", Clock)
    # Issuance and dashboard must use the same clock; database CURRENT_TIMESTAMP
    # otherwise overtakes the fixed dashboard time as the test day progresses.
    monkeypatch.setattr(GeneratedCertificate.__table__.c.generated_at, "default", ColumnDefault(lambda: NOW))
    monkeypatch.chdir(tmp_path)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    factory = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    with factory() as db:
        roles = {name: UserRole(role_name=name) for name in ("admin", "methodist", "user")}
        for role in roles.values():
            db.add(role)
        for uid, name, role, active in (
            (1, "admin", "admin", True), (2, "methodist", "methodist", True),
            (3, "other", "methodist", True), (4, "user", "user", True),
            (5, "inactive", "user", False),
        ):
            db.add(User(id=uid, email=f"{name}@example.test", password_hash="unused", role=roles[role], is_active=active, email_verified=True))
        for aid, status, owner, published_at in (
            (1, "published", 1, NOW - timedelta(days=1)), (2, "draft", 1, None),
            (3, "archive", 1, None), (4, "published", 1, NOW + timedelta(days=1)),
            (5, "published", 2, None), (6, "draft", 2, None), (7, "draft", 3, None),
        ):
            db.add(Article(id=aid, title=f"Article {aid}", slug=f"article-{aid}", status=status, author_id=owner, published_at=published_at, updated_at=NOW + timedelta(seconds=aid)))
        db.add(CertificateTemplate(id=1, name="Template", created_by_id=1))
        db.add(TemplateTextElement(template_id=1, text="{ФИО}", x_mm=20, y_mm=20))
        for cid, issued, owner in (
            (1, NOW - timedelta(days=1), 1), (2, YEAR_START - timedelta(seconds=1), 1),
            (3, YEAR_START, 1), (4, NOW - timedelta(days=2), 2), (5, NOW + timedelta(days=2), 1),
        ):
            db.add(GeneratedCertificate(id=cid, template_id=1, recipient_name=f"Recipient {cid}", file_url=f"/static/{cid}.pdf", generated_by_id=owner, generated_at=issued))
        db.add(AuditLog(user_id=1, user_name="Admin", action="Real action", entity_type="article", details={"title": "Article 1"}))
        db.commit()
    app = FastAPI()
    app.include_router(dashboard.router)
    app.include_router(certificates.router)

    def override_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as result:
        result.factory = factory
        yield result
    engine.dispose()


def headers(name="admin"):
    return {"Authorization": "Bearer " + create_access_token({"sub": f"{name}@example.test"})}


def test_dashboard_counts_database_rows_and_academic_year_boundary(client):
    response = client.get("/api/admin/dashboard/", headers=headers())
    assert response.status_code == 200
    data = response.json()
    assert data["metrics"] == {"articles_in_progress": 4, "published_articles": 2, "certificates_this_year": 3, "active_users": 4}
    assert data["academic_year"] == "2026/2027"
    assert [row["id"] for row in data["latest_articles"]] == [7, 6, 5, 4, 3]
    assert data["latest_certificates"][0]["recipient_name"] == "Recipient 5"
    assert data["activity"][0]["action"] == "Real action"


def test_methodist_dashboard_does_not_expose_other_authors_or_user_count(client):
    data = client.get("/api/admin/dashboard/", headers=headers("methodist")).json()
    assert data["metrics"] == {"articles_in_progress": 1, "published_articles": 1, "certificates_this_year": 1, "active_users": None}
    assert {row["id"] for row in data["latest_articles"]} == {5, 6}
    assert {row["id"] for row in data["latest_certificates"]} == {4}
    assert not data["available"]["users"]


@pytest.mark.parametrize("name,expected", [(None, 401), ("user", 403), ("inactive", 403)])
def test_dashboard_access(client, name, expected):
    assert client.get("/api/admin/dashboard/", headers=headers(name) if name else {}).status_code == expected


def test_empty_dashboard_returns_zero_and_no_example_rows(client):
    with client.factory() as db:
        db.query(Article).delete()
        db.query(GeneratedCertificate).delete()
        db.query(AuditLog).delete()
        db.commit()
    data = client.get("/api/admin/dashboard/", headers=headers()).json()
    assert data["metrics"]["articles_in_progress"] == 0
    assert data["metrics"]["published_articles"] == 0
    assert data["metrics"]["certificates_this_year"] == 0
    assert data["latest_articles"] == data["latest_certificates"] == data["activity"] == []


def excel_file():
    workbook = openpyxl.Workbook()
    workbook.active.append(["ФИО"])
    workbook.active.append(["Иванов Иван Иванович"])
    workbook.active.append(["Иванов Иван Иванович"])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


@pytest.mark.parametrize("mode", ["zip", "json"])
def test_batch_counts_each_recipient_and_keeps_downloadable_pdfs(client, monkeypatch, mode):
    monkeypatch.setattr(certificates, "generate_certificate_pdf", lambda **kw: BytesIO(b"%PDF-1.4 local test"))
    before = client.get("/api/admin/dashboard/", headers=headers()).json()["metrics"]["certificates_this_year"]
    response = client.post("/certificates/batch", headers=headers(), data={"template_id": "1", "response_mode": mode}, files={"file": ("names.xlsx", excel_file())})
    assert response.status_code == 200, response.text
    if mode == "zip":
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            assert len(archive.namelist()) == 2
    else:
        assert response.json()["count"] == 2
        assert Path(response.json()["file_url"].lstrip("/")).is_file()
    with client.factory() as db:
        rows = db.query(GeneratedCertificate).filter(GeneratedCertificate.id > 5).all()
        assert len(rows) == 2
        assert len({row.file_url for row in rows}) == 2
        assert all(row.recipient_name == "Иванов Иван Иванович" for row in rows)
        assert all(Path(row.file_url.lstrip("/")).read_bytes().startswith(b"%PDF-") for row in rows)
        event = db.query(AuditLog).filter(AuditLog.entity_type == "certificate").one()
        assert event.details["count"] == 2
    after = client.get("/api/admin/dashboard/", headers=headers()).json()["metrics"]["certificates_this_year"]
    assert after == before + 2


def test_failed_batch_history_rolls_back_rows_and_cleans_its_files(client, monkeypatch):
    monkeypatch.setattr(certificates, "generate_certificate_pdf", lambda **kw: BytesIO(b"%PDF-1.4 local test"))

    def fail_commit(self):
        raise RuntimeError("Simulated database failure")

    monkeypatch.setattr(client.factory.class_, "commit", fail_commit)
    response = client.post("/certificates/batch", headers=headers(), data={"template_id": "1", "response_mode": "json"}, files={"file": ("names.xlsx", excel_file())})
    assert response.status_code == 500
    with client.factory() as db:
        assert db.query(GeneratedCertificate).count() == 5
    assert list(Path("static/certificates/generated").iterdir()) == []


@pytest.mark.parametrize("endpoint,payload", [
    ("manual", {"template_id": 1, "fio": "Иванов Иван Иванович", "event_name": "Test event"}),
    ("generate", {"template_id": 1, "variables": {"ФИО": "Иванов Иван Иванович"}}),
])
def test_single_issuance_stores_recipient_and_unique_pdf_per_request(client, monkeypatch, endpoint, payload):
    monkeypatch.setattr(certificates, "generate_certificate_pdf", lambda **kw: BytesIO(b"%PDF-1.4 local test"))
    first = client.post(f"/certificates/{endpoint}", headers=headers(), json=payload)
    second = client.post(f"/certificates/{endpoint}", headers=headers(), json=payload)
    assert first.status_code == second.status_code == 200
    assert first.json()["recipient_name"] == second.json()["recipient_name"] == "Иванов Иван Иванович"
    assert first.json()["file_url"] != second.json()["file_url"]
    with client.factory() as db:
        assert db.query(GeneratedCertificate).filter(GeneratedCertificate.id > 5).count() == 2
        assert db.query(AuditLog).filter(AuditLog.entity_type == "certificate").count() == 2


def test_certificate_history_migration_preserves_existing_data():
    import importlib.util
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = Path(__file__).resolve().parents[1] / "alembic/versions/f4a5b6c7d8e9_add_certificate_recipient_name.py"
    spec = importlib.util.spec_from_file_location("certificate_history_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE generated_certificates (id INTEGER PRIMARY KEY, file_url TEXT)"))
        connection.execute(sa.text("INSERT INTO generated_certificates VALUES (1, '/existing.pdf')"))
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            migration.upgrade()
            assert connection.execute(sa.text("SELECT file_url, recipient_name FROM generated_certificates")).one() == ("/existing.pdf", None)
            migration.downgrade()
            assert connection.execute(sa.text("SELECT file_url FROM generated_certificates")).scalar_one() == "/existing.pdf"
    engine.dispose()
