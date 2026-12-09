"""Очистка HTML статей от опасного содержимого (защита от XSS).

Оставляем только то, что умеет редактор статей: абзацы, заголовки, жирный,
курсив, подчёркивание, списки, цитаты, ссылки, картинки с подписью, таблицы.
Удаляем скрипты, обработчики событий (onerror, onclick...), ссылки javascript:,
iframe, а также атрибуты style и class.
"""

from __future__ import annotations

import json
import re
from typing import Any

import nh3

ALLOWED_TAGS = {
    "p", "br", "div", "span",
    "h1", "h2", "h3", "h4",
    "strong", "b", "em", "i", "u", "s",
    "ul", "ol", "li",
    "blockquote", "cite",
    "a",
    "figure", "img", "figcaption",
    "table", "thead", "tbody", "tr", "th", "td",
    "hr",
}

ALLOWED_ATTRIBUTES = {
    "a": {"href", "target", "title"},
    "img": {"src", "alt"},
    "td": {"colspan", "rowspan"},
    "th": {"colspan", "rowspan"},
}

# Ссылки на другие протоколы (javascript:, data: и т.п.) удаляются.
# Относительные адреса (/static/..., /article/...) разрешены.
ALLOWED_URL_SCHEMES = {"http", "https", "mailto", "tel"}

# Та же проверка «похоже на HTML», что и во фронтенде (articleEditorContent.js):
# что фронтенд выведет как HTML, то сервер и чистит.
_LIKELY_HTML = re.compile(r"</?[a-z][\s\S]*>", re.IGNORECASE)

# Поля блоков, которые фронтенд выводит как HTML.
_HTML_BLOCK_TYPES = {"paragraph", "quote"}
_HTML_BLOCK_FIELDS = ("html", "text")


def sanitize_html(value: str) -> str:
    return nh3.clean(
        value,
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=ALLOWED_URL_SCHEMES,
        link_rel="noopener noreferrer",
    )


def _sanitize_if_html(value: Any) -> Any:
    if isinstance(value, str) and _LIKELY_HTML.search(value):
        return sanitize_html(value)
    return value


def sanitize_article_blocks(blocks: Any) -> Any:
    if not isinstance(blocks, list):
        return blocks
    cleaned = []
    for block in blocks:
        if isinstance(block, dict) and block.get("type") in _HTML_BLOCK_TYPES and isinstance(block.get("data"), dict):
            data = dict(block["data"])
            for field in _HTML_BLOCK_FIELDS:
                if field in data:
                    data[field] = _sanitize_if_html(data[field])
            block = {**block, "data": data}
        cleaned.append(block)
    return cleaned


def sanitize_article_body(body: Any) -> Any:
    """body бывает HTML, обычным текстом или JSON-списком блоков."""
    if not isinstance(body, str) or not body.strip():
        return body
    try:
        parsed = json.loads(body)
    except ValueError:
        return _sanitize_if_html(body)
    if isinstance(parsed, list):
        return json.dumps(sanitize_article_blocks(parsed), ensure_ascii=False)
    return _sanitize_if_html(body)
