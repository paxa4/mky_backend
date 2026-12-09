"""
Роутер /articles — CRUD статей + категории + теги.

Конвертация блоков редактора → поле content (хранится в БД):
  paragraph   → текст абзаца как есть
  hero        → /titleAndIntroduction(заголовок, введение)
  quote       → /quote(текст, автор)
  image       → /image(url)
  imagetext   → /imageAndText(url, текст)
  list        → /list(тип, пункт1, пункт2, …)
  divider     → /separator()
Блоки разделяются символом \\n.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from typing import List, Optional, Any, Dict, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from database import get_db
from models import (
    Article, ArticleStatus, ArticleCategory, ArticleTag,
    Category, Tag, User,
)
from auth import get_optional_current_user
from audit import record_audit
from dom_uchitelya.router import (
    _ensure_domu_editor_article_access,
    _ensure_methodist_article_access,
    _query_admin_news,
)
from permissions import has_permission, require_permission, user_role_name

router = APIRouter(prefix="/articles", tags=["articles"])
require_article_editor = require_permission("articles", "edit")
PLACEMENT_FIELDS = (
    "publishing_scope", "methodika_subject", "dom_uchitelya_section",
    "noko_section", "hub_kind", "hub_path",
)


class LegacyArticleBlock(BaseModel):
    model_config = ConfigDict(extra="allow")

    type: str
    data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("data")
    @classmethod
    def validate_data(cls, value):
        for key in ("text", "html", "title", "intro", "author", "url", "caption"):
            if value.get(key) is not None and not isinstance(value[key], str):
                raise ValueError(f"{key} must be a string")
        if "items" in value and value["items"] is not None:
            if not isinstance(value["items"], list) or any(not isinstance(item, str) for item in value["items"]):
                raise ValueError("items must be a list of strings")
        return value


class LegacyArticleUpdate(BaseModel):
    title: str | None = Field(None, max_length=300)
    slug: str | None = Field(None, max_length=160)
    status: str | None = None
    blocks: list[LegacyArticleBlock] | None = None
    categories: list[int] | None = None
    tags: list[int] | None = None

    @field_validator("title", "slug", "status")
    @classmethod
    def require_nonempty_string(cls, value):
        if value is None or not value.strip():
            raise ValueError("Value must be a nonempty string")
        return value.strip()

    @field_validator("blocks", "categories", "tags", mode="before")
    @classmethod
    def normalize_empty_list(cls, value):
        return [] if value is None else value


class LegacyArticleCreate(LegacyArticleUpdate):
    title: str = Field(..., max_length=300)
    status: str = "draft"
    publishing_scope: Literal["imcro_only", "dom_uchitelya_only", "both"] = "both"
    methodika_subject: str | None = Field(None, max_length=120)
    dom_uchitelya_section: str | None = Field(None, max_length=120)
    noko_section: str | None = Field(None, max_length=120)
    hub_kind: str | None = Field(None, max_length=64)
    hub_path: str | None = Field(None, max_length=160)


class LegacyArticleStatusUpdate(BaseModel):
    status: str


class LegacyMetadataUpdate(BaseModel):
    name: str | None = Field(None, max_length=200)
    slug: str | None = Field(None, max_length=200)

    @field_validator("name", "slug")
    @classmethod
    def require_nonempty_string(cls, value):
        if value is None or not value.strip():
            raise ValueError("Value must be a nonempty string")
        return value.strip()


class LegacyMetadataCreate(LegacyMetadataUpdate):
    name: str = Field(..., max_length=200)


# ─── Конвертация блоков → content ────────────────────────────────────────────

def _esc(text: str) -> str:
    """Экранируем запятые внутри аргументов."""
    return str(text or "").replace("\\", "\\\\").replace(",", "\\,")


def blocks_to_content(blocks: List[Dict[str, Any]]) -> str:
    lines = []
    for b in blocks:
        t = b.get("type", "")
        d = b.get("data", {})

        if t == "paragraph":
            v = (d.get("text") or "").strip()
            if v:
                lines.append(v)

        elif t == "hero":
            lines.append(f"/titleAndIntroduction({_esc(d.get('title',''))}, {_esc(d.get('intro',''))})")

        elif t == "quote":
            lines.append(f"/quote({_esc(d.get('text',''))}, {_esc(d.get('author',''))})")

        elif t == "image":
            lines.append(f"/image({_esc(d.get('url',''))})")

        elif t == "imagetext":
            lines.append(f"/imageAndText({_esc(d.get('url',''))}, {_esc(d.get('text',''))})")

        elif t == "list":
            list_type = "ordered" if d.get("ordered") else "unordered"
            items = [_esc(i) for i in (d.get("items") or []) if str(i).strip()]
            if items:
                lines.append(f"/list({', '.join([list_type] + items)})")

        elif t == "divider":
            lines.append("/separator()")

    return "\n".join(lines)


# ─── Вспомогательные функции ─────────────────────────────────────────────────

def _status_id(db: Session, name: str) -> int:
    if name not in {"published", "draft", "archive"}:
        raise HTTPException(400, "Неизвестный статус статьи")
    obj = db.query(ArticleStatus).filter(ArticleStatus.name == name).first()
    if not obj:
        obj = ArticleStatus(name=name)
        db.add(obj); db.flush()
    return obj.id


def _can_view_unpublished(user: User | None) -> bool:
    return (
        user is not None
        and getattr(user, "is_active", True) is not False
        and has_permission(user, "articles", "view")
    )


def _ensure_editor_access(user: User, article: Article | None = None, payload: dict | None = None):
    role_name = user_role_name(user)
    _ensure_methodist_article_access(role_name, user, payload=payload, article=article)
    _ensure_domu_editor_article_access(role_name, user, payload=payload, article=article)


def _public_articles_query(db: Session):
    return db.query(Article).filter(
        Article.status == "published",
        ((Article.published_at == None) | (Article.published_at <= datetime.now(timezone.utc))),  # noqa: E711
    )


def _set_status(article: Article, db: Session, name: str):
    article.status_id = _status_id(db, name)
    article.status = name
    if name == "published" and article.published_at is None:
        article.published_at = datetime.now(timezone.utc)


def _serialize(article: Article, db: Session) -> dict:
    status = db.query(ArticleStatus).filter(ArticleStatus.name == article.status).first()
    cats   = (
        db.query(Category)
          .join(ArticleCategory, Category.id == ArticleCategory.category_id)
          .filter(ArticleCategory.article_id == article.id)
          .all()
    )
    tags   = (
        db.query(Tag)
          .join(ArticleTag, Tag.id == ArticleTag.tag_id)
          .filter(ArticleTag.article_id == article.id)
          .all()
    )
    author = db.query(User).filter(User.id == article.author_id).first()
    return {
        "id":           article.id,
        "title":        article.title,
        "slug":         article.slug,
        "content":      article.content,
        "status_id":    status.id if status else None,
        "author_id":    article.author_id,
        "created_at":   article.created_at.isoformat() if article.created_at else None,
        "updated_at":   article.updated_at.isoformat() if article.updated_at else None,
        "status":       {"id": status.id if status else None, "name": article.status},
        "author":       {"id": author.id, "email": author.email} if author else None,
        "categories":   [{"id": c.id, "name": c.name, "slug": c.slug} for c in cats],
        "tags":         [{"id": t.id, "name": t.name, "slug": t.slug} for t in tags],
        "category_ids": [c.id for c in cats],
        "tag_ids":      [t.id for t in tags],
    }


# ─── Эндпоинты статей ────────────────────────────────────────────────────────

@router.get("/", response_model=List[dict])
def list_articles(
    status: Optional[str] = Query(None, pattern="^(published|draft|archive)$"),
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
):
    """Публично доступны только опубликованные материалы; редакторам — разрешённые статьи."""
    if _can_view_unpublished(current_user):
        items = _query_admin_news(db, role_name=user_role_name(current_user), user=current_user)["items"]
        if status:
            items = [article for article in items if article.status == status]
    else:
        if status and status != "published":
            raise HTTPException(403 if current_user else 401, "Нет доступа к неопубликованным статьям")
        items = _public_articles_query(db).order_by(Article.created_at.desc()).all()
    return [_serialize(article, db) for article in items]


@router.get("/{article_id}", response_model=dict)
def get_article(
    article_id: int,
    db: Session = Depends(get_db),
    current_user: User | None = Depends(get_optional_current_user),
):
    a = _public_articles_query(db).filter(Article.id == article_id).first()
    if a is None and _can_view_unpublished(current_user):
        a = db.get(Article, article_id)
        if a is not None:
            _ensure_editor_access(current_user, article=a)
    if not a:
        raise HTTPException(404, "Статья не найдена")
    return _serialize(a, db)


@router.post("/", response_model=dict, status_code=201)
def create_article(
    payload: LegacyArticleCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_article_editor),
):
    """
    Создать статью.
    Принимает: { title, slug, status, blocks, categories, tags }
    blocks конвертируются в content на сервере.
    """
    payload = payload.model_dump(exclude_unset=True)
    title   = (payload.get("title") or "").strip()
    if not title:
        raise HTTPException(400, "Заголовок обязателен")

    slug    = (payload.get("slug") or title.lower().replace(" ", "-"))[:80]
    content = blocks_to_content(payload.get("blocks") or [])
    placement = {key: payload[key] for key in PLACEMENT_FIELDS if key in payload}
    placement.setdefault("publishing_scope", "both")
    _ensure_editor_access(current_user, payload=placement)

    article = Article(
        title=title, slug=slug, content=content,
        blocks=payload.get("blocks") or [], author_id=current_user.id, **placement,
    )
    _set_status(article, db, payload.get("status", "draft"))
    db.add(article); db.flush()

    for cid in dict.fromkeys(payload.get("categories") or []):
        if db.query(Category).filter(Category.id == cid).first():
            db.add(ArticleCategory(article_id=article.id, category_id=cid))

    for tid in dict.fromkeys(payload.get("tags") or []):
        if db.query(Tag).filter(Tag.id == tid).first():
            db.add(ArticleTag(article_id=article.id, tag_id=tid))

    record_audit(db, current_user, action="Создание статьи", entity_type="article", entity_id=article.id, details={"title": article.title})
    db.commit(); db.refresh(article)
    return _serialize(article, db)


@router.put("/{article_id}", response_model=dict)
def update_article(
    article_id: int,
    payload: LegacyArticleUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_article_editor),
):
    payload = payload.model_dump(exclude_unset=True)
    article = db.query(Article).filter(Article.id == article_id).first()
    if not article:
        raise HTTPException(404, "Статья не найдена")
    _ensure_editor_access(current_user, article=article)

    if "title"  in payload: article.title   = payload["title"]
    if "slug"   in payload: article.slug    = payload["slug"]
    if "blocks" in payload:
        article.blocks = payload["blocks"] or []
        article.content = blocks_to_content(article.blocks)
        # The public page prefers body to blocks; discard the previous editor's
        # body only when this request explicitly replaces the article content.
        article.body = ""
    if "status" in payload: _set_status(article, db, payload["status"])

    if "categories" in payload:
        db.query(ArticleCategory).filter(ArticleCategory.article_id == article_id).delete()
        for cid in dict.fromkeys(payload["categories"]):
            if db.query(Category).filter(Category.id == cid).first():
                db.add(ArticleCategory(article_id=article_id, category_id=cid))

    if "tags" in payload:
        db.query(ArticleTag).filter(ArticleTag.article_id == article_id).delete()
        for tid in dict.fromkeys(payload["tags"]):
            if db.query(Tag).filter(Tag.id == tid).first():
                db.add(ArticleTag(article_id=article_id, tag_id=tid))

    record_audit(db, current_user, action="Изменение статьи", entity_type="article", entity_id=article.id, details={"fields": list(payload)})
    db.commit(); db.refresh(article)
    return _serialize(article, db)


@router.patch("/{article_id}/status", response_model=dict)
def change_status(
    article_id: int,
    payload: LegacyArticleStatusUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_article_editor),
):
    article = db.query(Article).filter(Article.id == article_id).first()
    if not article:
        raise HTTPException(404, "Статья не найдена")
    _ensure_editor_access(current_user, article=article)
    _set_status(article, db, payload.status)
    record_audit(db, current_user, action="Изменение статьи", entity_type="article", entity_id=article.id, details={"fields": ["status"], "status": article.status})
    db.commit(); db.refresh(article)
    return _serialize(article, db)


@router.delete("/{article_id}", status_code=204)
def delete_article(
    article_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_article_editor),
):
    article = db.query(Article).filter(Article.id == article_id).first()
    if not article:
        raise HTTPException(404, "Статья не найдена")
    _ensure_editor_access(current_user, article=article)
    db.query(ArticleCategory).filter(ArticleCategory.article_id == article_id).delete()
    db.query(ArticleTag).filter(ArticleTag.article_id == article_id).delete()
    record_audit(db, current_user, action="Удаление статьи", entity_type="article", entity_id=article.id, details={"title": article.title})
    db.delete(article); db.commit()


# ─── Категории ───────────────────────────────────────────────────────────────

@router.get("/meta/categories", response_model=List[dict])
def list_categories(db: Session = Depends(get_db)):
    return [{"id": c.id, "name": c.name, "slug": c.slug} for c in db.query(Category).all()]


@router.post("/meta/categories", response_model=dict, status_code=201)
def create_category(payload: LegacyMetadataCreate, db: Session = Depends(get_db), _=Depends(require_article_editor)):
    payload = payload.model_dump(exclude_unset=True)
    name = (payload.get("name") or "").strip()
    if not name: raise HTTPException(400, "Имя обязательно")
    c = Category(name=name, slug=payload.get("slug", name.lower().replace(" ", "-")))
    db.add(c); db.commit(); db.refresh(c)
    return {"id": c.id, "name": c.name, "slug": c.slug}


@router.put("/meta/categories/{cid}", response_model=dict)
def update_category(cid: int, payload: LegacyMetadataUpdate, db: Session = Depends(get_db), _=Depends(require_article_editor)):
    payload = payload.model_dump(exclude_unset=True)
    c = db.query(Category).filter(Category.id == cid).first()
    if not c: raise HTTPException(404, "Не найдена")
    if "name" in payload: c.name = payload["name"]
    if "slug" in payload: c.slug = payload["slug"]
    db.commit(); db.refresh(c)
    return {"id": c.id, "name": c.name, "slug": c.slug}


@router.delete("/meta/categories/{cid}", status_code=204)
def delete_category(cid: int, db: Session = Depends(get_db), _=Depends(require_article_editor)):
    c = db.query(Category).filter(Category.id == cid).first()
    if not c: raise HTTPException(404, "Не найдена")
    db.query(ArticleCategory).filter(ArticleCategory.category_id == cid).delete()
    db.delete(c); db.commit()


# ─── Теги ─────────────────────────────────────────────────────────────────────

@router.get("/meta/tags", response_model=List[dict])
def list_tags(db: Session = Depends(get_db)):
    return [{"id": t.id, "name": t.name, "slug": t.slug} for t in db.query(Tag).all()]


@router.post("/meta/tags", response_model=dict, status_code=201)
def create_tag(payload: LegacyMetadataCreate, db: Session = Depends(get_db), _=Depends(require_article_editor)):
    payload = payload.model_dump(exclude_unset=True)
    name = (payload.get("name") or "").strip()
    if not name: raise HTTPException(400, "Имя обязательно")
    t = Tag(name=name, slug=payload.get("slug", name.lower().replace(" ", "-")))
    db.add(t); db.commit(); db.refresh(t)
    return {"id": t.id, "name": t.name, "slug": t.slug}


@router.put("/meta/tags/{tid}", response_model=dict)
def update_tag(tid: int, payload: LegacyMetadataUpdate, db: Session = Depends(get_db), _=Depends(require_article_editor)):
    payload = payload.model_dump(exclude_unset=True)
    t = db.query(Tag).filter(Tag.id == tid).first()
    if not t: raise HTTPException(404, "Не найден")
    if "name" in payload: t.name = payload["name"]
    if "slug" in payload: t.slug = payload["slug"]
    db.commit(); db.refresh(t)
    return {"id": t.id, "name": t.name, "slug": t.slug}


@router.delete("/meta/tags/{tid}", status_code=204)
def delete_tag(tid: int, db: Session = Depends(get_db), _=Depends(require_article_editor)):
    t = db.query(Tag).filter(Tag.id == tid).first()
    if not t: raise HTTPException(404, "Не найден")
    db.query(ArticleTag).filter(ArticleTag.tag_id == tid).delete()
    db.delete(t); db.commit()
