"""Загрузка картинок в «Грамотах»: принимаем только настоящие JPEG/PNG/WebP.

Раньше сервер верил заголовку Content-Type от клиента и сохранял файл
с исходным расширением: HTML-страница со скриптом отдавалась с домена сайта (XSS).
"""

import os
import re
import tempfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/mky_pytest.db")

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from auth import get_current_user
from main import app

ENDPOINTS = {
    "/certificates/upload-background": ("background_url", "static/certificates/backgrounds"),
    "/certificates/upload-facsimile": ("facsimile_url", "static/certificates/facsimiles"),
    "/certificates/upload-image": ("image_url", "static/certificates/images"),
}

HTML_PAYLOAD = b"<html><body><script>alert(localStorage.getItem('access_token'))</script></body></html>"
SVG_PAYLOAD = (
    b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)">'
    b"<script>alert(document.domain)</script></svg>"
)


def _image_bytes(fmt: str) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(buffer, format=fmt)
    return buffer.getvalue()


@pytest.fixture
def client():
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id=10, email="methodist@example.test", role="methodist", is_active=True,
    )
    before = {directory: set(os.listdir(directory)) if os.path.isdir(directory) else set()
              for _, directory in ENDPOINTS.values()}
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        # убираем всё, что тест успел сохранить
        for directory, old_names in before.items():
            if os.path.isdir(directory):
                for name in set(os.listdir(directory)) - old_names:
                    Path(directory, name).unlink(missing_ok=True)


def _upload(client, endpoint, filename, content, content_type):
    return client.post(endpoint, files={"file": (filename, content, content_type)})


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize(
    "filename,content,content_type",
    [
        ("poc.html", HTML_PAYLOAD, "image/png"),          # HTML под видом картинки
        ("poc.htm", HTML_PAYLOAD, "image/jpeg"),
        ("logo.svg", SVG_PAYLOAD, "image/svg+xml"),       # SVG может содержать скрипт
        ("logo.svg", SVG_PAYLOAD, "image/png"),
        ("fake.png", HTML_PAYLOAD, "image/png"),          # правильное расширение, но не картинка
        ("photo.gif", _image_bytes("GIF"), "image/gif"),  # формат не из списка
        ("noext", _image_bytes("PNG"), "image/png"),
    ],
    ids=["html-as-png", "htm-as-jpeg", "svg", "svg-as-png", "html-named-png", "gif", "no-extension"],
)
def test_upload_rejects_non_images_and_forbidden_formats(client, endpoint, filename, content, content_type):
    response = _upload(client, endpoint, filename, content, content_type)
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize(
    "filename,fmt,expected_ext",
    [
        ("Фон грамоты.jpg", "JPEG", ".jpg"),
        ("bg.JPEG", "JPEG", ".jpg"),
        ("signature.png", "PNG", ".png"),
        ("stamp.webp", "WEBP", ".webp"),
        ("mislabeled.jpg", "PNG", ".png"),  # расширение берём по настоящему формату
    ],
    ids=["jpg-cyrillic-name", "jpeg-uppercase", "png", "webp", "png-named-jpg"],
)
def test_upload_accepts_real_images_with_generated_name(client, endpoint, filename, fmt, expected_ext):
    url_key, directory = ENDPOINTS[endpoint]
    response = _upload(client, endpoint, filename, _image_bytes(fmt), "image/png")
    assert response.status_code == 200, response.text

    url = response.json()[url_key]
    name = url.rsplit("/", 1)[1]
    assert url == f"/{directory}/{name}"
    assert re.fullmatch(r"[0-9a-f]{32}" + re.escape(expected_ext), name), name

    saved = Path(directory, name)
    assert saved.is_file()
    with Image.open(saved) as image:
        assert image.format == fmt


def test_uploaded_html_is_never_served_from_site_domain(client):
    """Сценарий из аудита: после загрузки poc.html по ссылке не должна открываться страница."""
    response = _upload(client, "/certificates/upload-background", "poc.html", HTML_PAYLOAD, "image/png")
    if response.status_code == 200:
        served = client.get(response.json()["background_url"])
        assert "text/html" not in served.headers.get("content-type", "")
    else:
        assert response.status_code == 400
