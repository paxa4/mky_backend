from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from auth import create_access_token, create_refresh_token, get_current_user, get_user_from_refresh_token
from fastapi import Depends, HTTPException
from database import Base, get_db
from dom_uchitelya.router import router as public_articles_router
from models import (
    Appointment, Article, ArticleStatus, AuditLog, Category, Tag, User, UserRole,
)
from routers.appointments import router as appointments_router
from routers.articles import router as articles_router


@pytest.fixture()
def client():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    factory = sessionmaker(bind=engine)
    Base.metadata.create_all(engine)
    with factory() as db:
        for user_id, name, permissions, active in (
            (1, "admin", {}, True),
            (2, "user", {}, True),
            (3, "operator", {}, True),
            (4, "reviewer", {"articles": "view", "tpmpk": "view"}, True),
            (5, "methodist", {}, True),
            (6, "domu_editor", {}, True),
            (7, "inactive", {"articles": "edit", "tpmpk": "edit"}, False),
            (8, "revoked", {"articles": "none", "tpmpk": "none"}, True),
        ):
            role = UserRole(id=user_id, role_name=name, permissions=permissions)
            db.add(role)
            db.add(User(
                id=user_id, email=f"{name}@example.test", password_hash="not-used",
                role=role, is_active=active, email_verified=True,
                allowed_methodika_subjects=["astronomiya"] if name == "methodist" else [],
            ))
        db.add_all([
            ArticleStatus(id=1, name="published"),
            ArticleStatus(id=2, name="draft"),
            ArticleStatus(id=3, name="archive"),
            Category(id=1, name="Category", slug="category"),
            Tag(id=1, name="Tag", slug="tag"),
        ])
        for article_id, state, owner, placement in (
            (1, "published", 1, {}),
            # Deliberately stale legacy status_id: the main editor's status wins.
            (2, "draft", 1, {}),
            (3, "archive", 1, {}),
            (4, "published", 1, {"published_at": datetime.now(timezone.utc) + timedelta(days=1)}),
            (5, "draft", 5, {"methodika_subject": "astronomiya"}),
            (6, "draft", 6, {"dom_uchitelya_section": "events"}),
            (7, "draft", 5, {"methodika_subject": "matematika"}),
        ):
            db.add(Article(
                id=article_id, title=f"Article {article_id}", slug=f"article-{article_id}",
                status=state, status_id=1, author_id=owner, **placement,
            ))
        db.add_all([
            Appointment(id=1, user_id=2, full_name="Own appointment", appointment_date="2026-12-10", appointment_time="09:00"),
            Appointment(id=2, user_id=1, full_name="Other appointment", appointment_date="2026-12-10", appointment_time="10:00"),
        ])
        db.commit()
    app = FastAPI()
    for router in (appointments_router, articles_router, public_articles_router):
        app.include_router(router)

    @app.get("/test-auth/me")
    def authenticated_user(user=Depends(get_current_user)):
        return {"id": user.id}

    def override_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        test_client.db_factory = factory
        yield test_client
    engine.dispose()


def headers(role):
    if role is None:
        return {}
    token = create_access_token({"sub": f"{role}@example.test"})
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("role,expected", [(None, 401), ("user", 403), ("reviewer", 403), ("inactive", 403), ("revoked", 403)])
def test_appointment_deletion_is_denied_without_edit_permission(client, role, expected):
    assert client.delete("/appointments/1", headers=headers(role)).status_code == expected
    with client.db_factory() as db:
        assert db.get(Appointment, 1) is not None
        assert db.query(AuditLog).count() == 0


@pytest.mark.parametrize("role,expected", [(None, 401), ("user", 403), ("inactive", 403), ("revoked", 403), ("reviewer", 200), ("operator", 200), ("admin", 200)])
def test_appointment_list_requires_view_permission(client, role, expected):
    response = client.get("/appointments/", headers=headers(role))
    assert response.status_code == expected
    if expected == 200:
        assert {row["id"] for row in response.json()} == {1, 2}


def test_operator_can_delete_appointment_and_action_is_audited(client):
    assert client.delete("/appointments/1", headers=headers("operator")).status_code == 204
    with client.db_factory() as db:
        assert db.get(Appointment, 1) is None
        event = db.query(AuditLog).one()
        assert event.user_id == 3
        assert event.entity_type == "appointment"
        assert event.entity_id == 1


def test_public_booking_and_private_own_appointments_still_work(client):
    payload = {"full_name": "New booking", "appointment_date": "2026-12-11", "appointment_time": "11:00"}
    assert client.post("/appointments/", json=payload).status_code == 201
    assert client.post("/appointments/", json=payload, headers=headers("user")).status_code == 201
    assert client.get("/appointments/my").status_code == 401
    own = client.get("/appointments/my", headers=headers("user"))
    assert own.status_code == 200
    assert len(own.json()) == 2
    assert all(row["user_id"] == 2 for row in own.json())


ARTICLE_MUTATIONS = [
    ("POST", "/articles/", {"title": "Forbidden", "status": "published"}),
    ("PUT", "/articles/1", {"title": "Forbidden"}),
    ("PATCH", "/articles/1/status", {"status": "archive"}),
    ("DELETE", "/articles/1", None),
    ("POST", "/articles/meta/categories", {"name": "Forbidden"}),
    ("PUT", "/articles/meta/categories/1", {"name": "Forbidden"}),
    ("DELETE", "/articles/meta/categories/1", None),
    ("POST", "/articles/meta/tags", {"name": "Forbidden"}),
    ("PUT", "/articles/meta/tags/1", {"name": "Forbidden"}),
    ("DELETE", "/articles/meta/tags/1", None),
]


@pytest.mark.parametrize("role,expected", [(None, 401), ("user", 403), ("reviewer", 403), ("inactive", 403), ("revoked", 403)])
@pytest.mark.parametrize("method,path,payload", ARTICLE_MUTATIONS)
def test_article_and_metadata_writes_require_edit_permission(client, role, expected, method, path, payload):
    response = client.request(method, path, json=payload, headers=headers(role))
    assert response.status_code == expected
    with client.db_factory() as db:
        assert db.get(Article, 1).title == "Article 1"
        assert db.get(Article, 1).status == "published"
        assert db.query(Article).count() == 7
        assert db.get(Category, 1).name == "Category"
        assert db.get(Tag, 1).name == "Tag"


@pytest.mark.parametrize("role", [None, "user", "revoked"])
def test_public_article_list_and_detail_hide_drafts_archive_and_scheduled_content(client, role):
    response = client.get("/articles/", headers=headers(role))
    assert response.status_code == 200
    assert [row["id"] for row in response.json()] == [1]
    assert response.json()[0]["status"]["name"] == "published"
    for article_id in (2, 3, 4):
        assert client.get(f"/articles/{article_id}", headers=headers(role)).status_code == 404
    assert client.get("/articles/1", headers=headers(role)).status_code == 200


@pytest.mark.parametrize("role,expected", [(None, 401), ("user", 403)])
@pytest.mark.parametrize("state", ["draft", "archive"])
def test_unpublished_filter_cannot_bypass_public_visibility(client, role, expected, state):
    assert client.get(f"/articles/?status={state}", headers=headers(role)).status_code == expected


def test_invalid_status_does_not_return_unfiltered_articles(client):
    assert client.get("/articles/?status=unknown").status_code == 422
    response = client.post("/articles/", headers=headers("admin"), json={"title": "Invalid", "status": "unknown"})
    assert response.status_code == 400


def test_reviewer_can_read_but_not_change_unpublished_articles(client):
    response = client.get("/articles/?status=draft", headers=headers("reviewer"))
    assert response.status_code == 200
    assert {row["id"] for row in response.json()} == {2, 5, 6, 7}
    assert client.get("/articles/2", headers=headers("reviewer")).status_code == 200


@pytest.mark.parametrize("role,visible", [("methodist", [5, 7]), ("domu_editor", [6])])
def test_editor_lists_respect_ownership_and_sections(client, role, visible):
    response = client.get("/articles/", headers=headers(role))
    assert response.status_code == 200
    assert {row["id"] for row in response.json()} == set(visible)
    assert client.get("/articles/2", headers=headers(role)).status_code == 403
    for method, path, payload in ARTICLE_MUTATIONS[:4]:
        if method != "POST":
            assert client.request(method, path, json=payload, headers=headers(role)).status_code == 403
    if role == "methodist":
        assert client.get("/articles/7", headers=headers(role)).status_code == 200


@pytest.mark.parametrize("role,placement", [("methodist", {"methodika_subject": "astronomiya"}), ("domu_editor", {"dom_uchitelya_section": "events"})])
def test_editors_can_create_and_update_articles_in_their_sections(client, role, placement):
    response = client.post("/articles/", headers=headers(role), json={"title": "Own article", **placement})
    assert response.status_code == 201
    article_id = response.json()["id"]
    assert client.put(f"/articles/{article_id}", headers=headers(role), json={"title": "Edited"}).status_code == 200
    assert client.patch(f"/articles/{article_id}/status", headers=headers(role), json={"status": "published"}).status_code == 200


def test_admin_article_lifecycle_is_consistent_with_public_and_admin_api(client):
    auth = headers("admin")
    blocks = [{"type": "paragraph", "data": {"text": "Public content"}}]
    created = client.post("/articles/", headers=auth, json={"title": "New article", "status": "published", "blocks": blocks})
    assert created.status_code == 201
    article_id = created.json()["id"]
    public = client.get(f"/api/public/articles/{article_id}")
    assert public.status_code == 200
    assert public.json()["blocks"] == blocks
    admin_list = client.get("/api/admin/articles/", headers=auth)
    assert admin_list.status_code == 200
    assert article_id in {row["id"] for row in admin_list.json()["items"]}
    archived = client.patch(f"/articles/{article_id}/status", headers=auth, json={"status": "archive"})
    assert archived.status_code == 200
    assert archived.json()["status"]["name"] == "archive"
    assert client.get(f"/articles/{article_id}").status_code == 404
    assert client.get(f"/api/public/articles/{article_id}").status_code == 404
    assert client.get(f"/articles/{article_id}", headers=auth).status_code == 200
    assert client.delete(f"/articles/{article_id}", headers=auth).status_code == 204
    with client.db_factory() as db:
        assert db.get(Article, article_id) is None
        assert db.query(AuditLog).filter(AuditLog.entity_type == "article", AuditLog.entity_id == article_id).count() == 3


def test_legacy_editor_replaces_body_saved_by_the_main_editor(client):
    with client.db_factory() as db:
        db.get(Article, 1).body = "<p>Previous editor content</p>"
        db.commit()
    blocks = [{"type": "paragraph", "data": {"text": "Updated content"}}]
    updated = client.put("/articles/1", headers=headers("admin"), json={"blocks": blocks})
    assert updated.status_code == 200
    public = client.get("/api/public/articles/1")
    assert public.status_code == 200
    assert public.json()["body"] == ""
    assert public.json()["blocks"] == blocks


@pytest.mark.parametrize("role,payload", [
    ("domu_editor", {"dom_uchitelya_section": "events", "noko_section": "gia-9"}),
])
def test_creation_outside_editor_sections_is_rejected_without_writing(client, role, payload):
    response = client.post("/articles/", headers=headers(role), json={"title": "Outside scope", **payload})
    assert response.status_code == 403
    with client.db_factory() as db:
        assert db.query(Article).count() == 7


@pytest.mark.parametrize("payload", [{"publishing_scope": "unknown"}, {"publishing_scope": None}])
def test_invalid_legacy_publication_scope_is_a_client_error(client, payload):
    response = client.post("/articles/", headers=headers("admin"), json={"title": "Invalid scope", **payload})
    assert response.status_code == 422
    with client.db_factory() as db:
        assert db.query(Article).count() == 7


@pytest.mark.parametrize("kind", ["categories", "tags"])
def test_admin_can_manage_metadata_and_public_metadata_reads_still_work(client, kind):
    base = f"/articles/meta/{kind}"
    created = client.post(base, headers=headers("admin"), json={"name": "New metadata"})
    assert created.status_code == 201
    item_id = created.json()["id"]
    updated = client.put(f"{base}/{item_id}", headers=headers("admin"), json={"name": "Updated"})
    assert updated.status_code == 200
    public = client.get(base)
    assert public.status_code == 200
    assert any(row["name"] == "Updated" for row in public.json())
    assert client.delete(f"{base}/{item_id}", headers=headers("admin")).status_code == 204


def test_disabling_user_invalidates_existing_access_and_refresh_tokens(client):
    access_headers = headers("user")
    refresh = create_refresh_token({"sub": "user@example.test"})
    assert client.get("/test-auth/me", headers=access_headers).status_code == 200
    with client.db_factory() as db:
        db.get(User, 2).is_active = False
        db.commit()
    assert client.get("/test-auth/me", headers=access_headers).status_code == 403
    with client.db_factory() as db, pytest.raises(HTTPException) as exc:
        get_user_from_refresh_token(refresh, db)
    assert exc.value.status_code == 403


@pytest.mark.parametrize("method,path,payload", [
    ("POST", "/articles/", {"title": 42}),
    ("POST", "/articles/", {"title": "Invalid", "status": []}),
    ("POST", "/articles/", {"title": "Invalid", "blocks": [None]}),
    ("POST", "/articles/", {"title": "Invalid", "blocks": [{"type": "paragraph", "data": None}]}),
    ("POST", "/articles/", {"title": "Invalid", "blocks": [{"type": "paragraph", "data": {"text": 42}}]}),
    ("PUT", "/articles/1", {"title": None}),
    ("PUT", "/articles/1", {"title": "   "}),
    ("PUT", "/articles/1", {"status": []}),
    ("PATCH", "/articles/1/status", {}),
    ("PATCH", "/articles/1/status", {"status": None}),
    ("POST", "/articles/meta/tags", {"name": 42}),
    ("PUT", "/articles/meta/categories/1", {"name": None}),
])
def test_invalid_legacy_write_payload_is_rejected_without_database_changes(client, method, path, payload):
    response = client.request(method, path, headers=headers("admin"), json=payload)
    assert response.status_code in {400, 422}
    with client.db_factory() as db:
        article = db.get(Article, 1)
        assert article.title == "Article 1"
        assert article.status == "published"
        assert db.query(Article).count() == 7
        assert db.query(AuditLog).count() == 0


def test_repeated_legacy_metadata_ids_are_saved_once(client):
    response = client.post("/articles/", headers=headers("admin"), json={
        "title": "Repeated metadata", "categories": [1, 1], "tags": [1, 1],
    })
    assert response.status_code == 201
    assert response.json()["category_ids"] == [1]
    assert response.json()["tag_ids"] == [1]
    updated = client.put(f"/articles/{response.json()['id']}", headers=headers("admin"), json={
        "categories": [1, 1], "tags": [1, 1],
    })
    assert updated.status_code == 200
    assert updated.json()["category_ids"] == [1]
    assert updated.json()["tag_ids"] == [1]


@pytest.mark.parametrize("field", [
    "title", "slug", "status", "body", "blocks", "attachments", "categories", "tags",
    "sections", "publishing_scope", "is_pinned", "duplicate_to_main", "duplicate_to_events",
])
def test_main_editor_rejects_null_for_required_article_columns(client, field):
    response = client.patch("/api/admin/articles/1/", headers=headers("admin"), json={field: None})
    assert response.status_code == 422
    with client.db_factory() as db:
        assert db.get(Article, 1).title == "Article 1"
        assert db.get(Article, 1).status == "published"
        assert db.query(AuditLog).count() == 0


@pytest.mark.parametrize("role,endpoint,keys", [
    ("domu_editor", "/api/admin/dom-uchitelya/news/", ["domu:events", "page:/bezopasnost/"]),
])
def test_editor_cannot_add_an_unauthorized_secondary_section(client, role, endpoint, keys):
    response = client.post(endpoint, headers=headers(role), json={
        "title": "Mixed sections", "slug": "mixed-sections", "status": "published",
        "sections": [{"key": key} for key in keys], "publishing_scope": "both",
    })
    assert response.status_code == 403
    with client.db_factory() as db:
        assert db.query(Article).count() == 7


def test_authorized_multi_section_and_nullable_description_updates_still_work(client):
    keys = ["domu:events", "domu:master-klassy"]
    response = client.post("/api/admin/dom-uchitelya/news/", headers=headers("domu_editor"), json={
        "title": "Allowed sections", "slug": "allowed-sections",
        "sections": [{"key": key} for key in keys], "publishing_scope": "both",
    })
    assert response.status_code == 201
    article_id = response.json()["id"]
    response = client.patch(f"/api/admin/articles/{article_id}/", headers=headers("admin"), json={
        "lead": None, "excerpt": None, "cover_image_url": None, "image": None, "published_at": None,
        "blocks": [], "attachments": [],
    })
    assert response.status_code == 200


@pytest.mark.parametrize("key,feed", [
    ("home", "/api/news/"),
    ("domu:events", "/api/dom-uchitelya/news/"),
    ("methodika_subject:matematika", "/api/hub/news/?hub=methodika&subject=matematika"),
    ("methodika_section:rekomendacii", "/api/hub/news/?hub=methodika&section=rekomendacii"),
    ("noko:gia-9", "/api/hub/news/?hub=noko&section=gia-9"),
    ("konkursy:students", "/api/hub/news/?hub=konkursy&section=students"),
    ("deyatelnost:muzey", "/api/hub/news/?hub=deyatelnost&section=muzey"),
    ("archiv:root", "/api/hub/news/?hub=archiv"),
    ("page:/bezopasnost/", "/api/profile/news/?path=/bezopasnost/"),
    ("page:/metodicheskoe-prostranstvo/metodicheskie-materialy/novosti-sobytiya/", "/api/profile/news/?path=/metodicheskoe-prostranstvo/metodicheskie-materialy/novosti-sobytiya/"),
])
def test_methodist_can_publish_and_edit_in_any_site_section(client, key, feed):
    auth = headers("methodist")
    created = client.post("/api/admin/articles/", headers=auth, json={
        "title": "Publication in any section", "slug": "any-section", "status": "published",
        "body": "Article text", "sections": [{"key": key}], "publishing_scope": "both",
    })
    assert created.status_code == 201, created.text
    article_id = created.json()["id"]
    assert article_id in {row["id"] for row in client.get(feed).json()["items"]}
    assert article_id in {row["id"] for row in client.get("/api/admin/articles/", headers=auth).json()["items"]}
    updated = client.patch(f"/api/admin/articles/{article_id}/", headers=auth, json={"title": "Edited in any section"})
    assert updated.status_code == 200, updated.text
    assert client.get(f"/api/public/articles/{article_id}").json()["title"] == "Edited in any section"


def test_methodist_can_publish_in_multiple_subjects_and_profile_sections(client):
    created = client.post("/api/admin/articles/", headers=headers("methodist"), json={
        "title": "Mixed publication", "slug": "mixed-publication", "status": "published",
        "sections": [{"key": key} for key in [
            "methodika_subject:astronomiya", "methodika_subject:matematika", "page:/bezopasnost/",
        ]],
    })
    assert created.status_code == 201, created.text
    article_id = created.json()["id"]
    for feed in [
        "/api/hub/news/?hub=methodika&subject=astronomiya",
        "/api/hub/news/?hub=methodika&subject=matematika",
        "/api/profile/news/?path=/bezopasnost/",
    ]:
        assert article_id in {row["id"] for row in client.get(feed).json()["items"]}
    legacy = client.post("/articles/", headers=headers("methodist"), json={
        "title": "Legacy subject publication", "status": "published", "methodika_subject": "matematika",
    })
    assert legacy.status_code == 201


def test_methodist_still_needs_article_edit_permission(client):
    with client.db_factory() as db:
        db.get(UserRole, 5).permissions = {"articles": "view"}
        db.commit()
    response = client.post("/api/admin/articles/", headers=headers("methodist"), json={
        "title": "Read only", "slug": "read-only", "sections": [{"key": "home"}],
    })
    assert response.status_code == 403
