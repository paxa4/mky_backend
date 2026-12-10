"""XSS через HTML в статьях: сервер чистит HTML при сохранении (п. 4 аудита)."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from auth import get_current_user
from database import Base, get_db
from dom_uchitelya.router import router
from models import Article
from utils.html_sanitizer import sanitize_article_body, sanitize_html

XSS_HTML = (
    '<p>Текст</p>'
    '<img src="x" onerror="alert(1)">'
    "<script>alert(2)</script>"
    '<p><a href="javascript:alert(3)">ссылка</a></p>'
    '<iframe src="https://evil.example"></iframe>'
    '<p onclick="alert(4)" style="color:red" class="x">абзац</p>'
)

DANGEROUS_MARKERS = ("onerror", "onclick", "<script", "alert(2)", "javascript:", "<iframe", "style=", "class=")


def _assert_safe(html):
    for marker in DANGEROUS_MARKERS:
        assert marker not in html, f"{marker!r} остался в {html!r}"


def test_sanitize_html_removes_scripts_handlers_and_dangerous_links():
    cleaned = sanitize_html(XSS_HTML)
    _assert_safe(cleaned)
    assert "<p>Текст</p>" in cleaned
    assert "<p>абзац</p>" in cleaned
    assert '<img src="x">' in cleaned


def test_sanitize_html_keeps_editor_formatting():
    html = (
        "<h2>Заголовок</h2><h3>Подзаголовок</h3>"
        "<p><strong>Жирный</strong> <b>b</b> <em>курсив</em> <i>i</i> <u>подчёркнутый</u><br>строка</p>"
        "<ul><li>один</li></ul><ol><li>два</li></ol>"
        "<blockquote>Цитата<cite>Автор</cite></blockquote>"
        '<figure><img src="/static/articles/covers/a.jpg" alt="фото"><figcaption>Подпись</figcaption></figure>'
        "<table><tbody><tr><td>Ячейка</td></tr></tbody></table><hr>"
    )
    assert sanitize_html(html) == html


def test_sanitize_html_keeps_safe_links_and_adds_rel():
    cleaned = sanitize_html(
        '<a href="https://mc.eduirk.ru/" target="_blank">сайт</a>'
        '<a href="/article/news-1">статья</a>'
        '<a href="mailto:info@example.test">почта</a>'
    )
    assert 'href="https://mc.eduirk.ru/"' in cleaned
    assert 'href="/article/news-1"' in cleaned
    assert 'href="mailto:info@example.test"' in cleaned
    assert 'rel="noopener noreferrer"' in cleaned


def test_plain_text_body_is_not_changed():
    assert sanitize_article_body("a < b и c > d") == "a < b и c > d"
    assert sanitize_article_body("# Заголовок\n\nТекст") == "# Заголовок\n\nТекст"


def test_json_blocks_body_is_cleaned_inside_blocks():
    body = json.dumps([
        {"type": "paragraph", "data": {"html": '<b>ok</b><img src=x onerror="alert(1)">'}},
        {"type": "heading", "data": {"text": "Заголовок"}},
    ], ensure_ascii=False)
    blocks = json.loads(sanitize_article_body(body))
    assert blocks[0]["data"]["html"] == '<b>ok</b><img src="x">'
    assert blocks[1] == {"type": "heading", "data": {"text": "Заголовок"}}


def test_article_model_cleans_body_and_blocks_on_any_assignment():
    article = Article(
        title="t", slug="t", body=XSS_HTML,
        blocks=[
            {"type": "paragraph", "data": {"html": '<a href="javascript:alert(1)">x</a>'}},
            {"type": "quote", "data": {"text": "<img src=x onerror=alert(1)>", "author": "<b>не HTML-поле</b>"}},
        ],
    )
    _assert_safe(article.body)
    assert "javascript:" not in article.blocks[0]["data"]["html"]
    assert "onerror" not in article.blocks[1]["data"]["text"]
    assert article.blocks[1]["data"]["author"] == "<b>не HTML-поле</b>"  # выводится как текст, не трогаем

    article.body = '<p onmouseover="alert(1)">новый текст</p>'
    assert article.body == "<p>новый текст</p>"


@pytest.fixture()
def client():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    app = FastAPI()
    app.include_router(router)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=12, email="admin@example.test", role="admin")
    with TestClient(app) as test_client:
        yield test_client


def test_api_create_and_update_store_clean_html_and_public_api_returns_it(client):
    created = client.post(
        "/api/admin/news/",
        json={"title": "XSS", "slug": "xss", "status": "published", "body": XSS_HTML, "publishing_scope": "imcro_only"},
    )
    assert created.status_code == 201, created.text
    _assert_safe(created.json()["body"])

    public = client.get("/api/public/articles/xss")
    assert public.status_code == 200
    _assert_safe(public.json()["body"])
    assert "<p>Текст</p>" in public.json()["body"]

    article_id = created.json()["id"]
    updated = client.patch(
        f"/api/admin/news/{article_id}/",
        json={"body": '<p>ok</p><svg onload="alert(1)"></svg>'},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["body"] == "<p>ok</p>"
