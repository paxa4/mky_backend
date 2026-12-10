from fastapi import FastAPI, Depends, HTTPException, BackgroundTasks, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from difflib import SequenceMatcher
import asyncio
import contextlib
import logging
import math
import os
import re
from typing import Any

from security_config import is_production, validate_production_settings

# Первым делом: в продакшене не запускаемся с ключами-заглушками.
validate_production_settings()

from database import engine, Base, SessionLocal, format_database_connection_error, get_db
from dev_seed import ensure_dev_test_users
from assistant_settings import (
    get_assistant_settings,
    load_assistant_settings,
    register_settings_listener,
)
from models import Article, EmailSendThrottle, Practice, User, UserRole
from permissions import user_permissions
from rate_limit import RateLimitMiddleware
from auth import (
    hash_password, verify_password, create_access_token, create_refresh_token,
    get_current_user, get_user_from_refresh_token,
    ACCESS_TOKEN_EXPIRE_MINUTES, REFRESH_TOKEN_EXPIRE_DAYS,
    create_email_verification_token, decode_email_verification_token,
    create_password_reset_token, decode_password_reset_token,
)
from email_service import send_password_reset_email, send_verification_email
from schemas import (
    ChangePasswordRequest, EmailVerifyRequest, ForgotPasswordRequest, RefreshTokenRequest, ResendVerificationRequest,
    ResetPasswordRequest, UserCreate, UserProfileUpdate, UserResponse, Token,
)
from api import tpmpk_router
from dom_uchitelya import router as dom_uchitelya_router

from routers.assistant import (
    router as assistant_router,
    init_rag,
    warmup_embeddings,
    get_vectorstore,
    reload_all_sessions,
    mark_assistant_warmup_started,
    mark_assistant_warmup_completed,
    set_assistant_last_error,
    assistant_startup_error_message,
    require_assistant_admin,
    EMBEDDINGS,
)
from routers.certificates import router as certificates_router
from routers.users import router as users_router
from routers.appointments import router as appointments_router
from routers.articles import router as articles_router
from routers.audit import router as audit_router
from routers.portal_settings import router as portal_settings_router
from routers.contact_info import router as contact_info_router
from routers.practices import router as practices_router
from routers.dashboard import router as dashboard_router
from utils.schema_patch import (
    ensure_certificate_layout_columns,
    ensure_article_editor_columns,
    ensure_postgresql_extensions,
    ensure_tpmpk_bot_question_columns,
    ensure_tpmpk_duplicate_guard,
    ensure_tpmpk_slot_minutes_range,
    ensure_user_name_columns,
    ensure_user_registration_date_column,
    ensure_user_role_permission_columns,
    ensure_appointment_user_columns,
    remove_username_columns,
)
from utils.local_docs import local_openapi_docs_html

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("main")

SITE_SEARCH_INDEX = [
    {"title": "Главная", "url": "/", "description": "Новости, мероприятия и основные разделы сайта."},
    {"title": "Новости", "url": "/novosti/", "description": "Новости и публикации МКУ развития образования города Иркутска."},
    {"title": "Безопасность", "url": "/bezopasnost/", "description": "Материалы по информационной и образовательной безопасности."},
    {"title": "Каталог образовательных практик", "url": "/praktiki/", "description": "Практики образовательных организаций региона."},
    {"title": "Сведения об образовательной организации", "url": "/sveden/", "description": "Основные сведения, документы, образование и руководство учреждения."},
    {"title": "Документы организации", "url": "/sveden/document/", "description": "Устав, локальные нормативные акты и официальные документы."},
    {"title": "Образование", "url": "/sveden/education/", "description": "Информация об образовательной деятельности учреждения."},
    {"title": "Руководство", "url": "/sveden/employees/", "description": "Руководители и сотрудники организации."},
    {"title": "ТПМПК", "url": "/tpmpk/", "description": "Раздел территориальной психолого-медико-педагогической комиссии."},
    {"title": "Запись на обследование ПМПК", "url": "/tpmpk/zapis", "description": "Онлайн-заявка на обследование ребенка."},
    {"title": "Документы ТПМПК", "url": "/tpmpk/dokumenty/", "description": "Перечень документов для прохождения комиссии."},
    {"title": "Бланки и формы ТПМПК", "url": "/tpmpk/blanki/", "description": "Заявления, согласия и формы для родителей."},
    {"title": "График работы комиссии", "url": "/tpmpk/grafik/", "description": "Расписание приема и режим работы комиссии."},
    {"title": "Состав комиссии", "url": "/tpmpk/sostav/", "description": "Специалисты и направления работы комиссии."},
    {"title": "Нормативные акты", "url": "/tpmpk/npa/", "description": "Правовая база и положения ТПМПК."},
    {"title": "Часто задаваемые вопросы", "url": "/tpmpk/faq/", "description": "Ответы на частые вопросы о прохождении комиссии."},
    {"title": "Для родителей", "url": "/tpmpk/dlya-roditeley/", "description": "Памятки и рекомендации для семей."},
    {"title": "Для педагогов", "url": "/tpmpk/dlya-pedagogov/", "description": "Материалы для образовательных организаций."},
    {"title": "Контакты ТПМПК", "url": "/tpmpk/kontakty/", "description": "Телефон, адрес и порядок обращения."},
    {"title": "Дом учителя", "url": "/dom-uchitelya/", "description": "Городские образовательные мероприятия и методическая поддержка."},
    {"title": "Новости Дома учителя", "url": "/dom-uchitelya/novosti/", "description": "Собственная лента новостей Дома учителя."},
    {"title": "Программа Дома учителя", "url": "/dom-uchitelya/programma/", "description": "Программа мероприятий Дома учителя."},
    {"title": "Конкурсы и олимпиады", "url": "/konkursy/", "description": "Конкурсы, олимпиады и конференции для обучающихся и педагогов."},
    {"title": "Образовательные события", "url": "/obrazovatelnye-sobytiya/", "description": "Календарь образовательных событий, конференций и семинаров."},
    {"title": "Деятельность", "url": "/deyatelnost/", "description": "Направления и проекты организации."},
    {"title": "Архив", "url": "/archiv/", "description": "Архив образовательных проектов и материалов."},
    {"title": "Методическое пространство", "url": "/metodicheskoe-prostranstvo/", "description": "Материалы, проекты и события для педагогов."},
]

legacy_redirect_map = {
    "/pmpk/": "/tpmpk/",
    "/pmk/": "/tpmpk/",
    "/tpmpk/docs/": "/tpmpk/dokumenty/",
    "/tpmpk/documents/": "/tpmpk/dokumenty/",
    "/tpmpk/forms/": "/tpmpk/blanki/",
    "/tpmpk/schedule/": "/tpmpk/grafik/",
    "/tpmpk/contacts/": "/tpmpk/kontakty/",
    "/tpmpk/parents/": "/tpmpk/dlya-roditeley/",
    "/tpmpk/teachers/": "/tpmpk/dlya-pedagogov/",
}


def _normalize_search_text(value: str) -> str:
    return " ".join(str(value or "").lower().replace("_", " ").replace("-", " ").strip("/").split())


def _score_page(query: str, page: dict) -> float:
    haystack = _normalize_search_text(
        f"{page['title']} {page['url']} {page.get('description', '')}"
    )
    needle = _normalize_search_text(query)
    if not needle:
        return 0
    if needle in haystack:
        return 1.0
    return SequenceMatcher(None, needle, haystack).ratio()


def _flatten_search_value(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(_flatten_search_value(item) for item in value.values())
    if isinstance(value, (list, tuple, set)):
        return " ".join(_flatten_search_value(item) for item in value)
    if value is None:
        return ""
    return str(value)


def _score_search_fields(query: str, fields: list[tuple[str, float]]) -> float:
    needle = _normalize_search_text(query).replace("ё", "е")
    if not needle:
        return 0
    tokens = needle.split()
    best = 0.0
    for value, weight in fields:
        haystack = _normalize_search_text(value).replace("ё", "е")
        if not haystack:
            continue
        if needle in haystack:
            best = max(best, weight * (1.0 if haystack == needle else 0.94))
            continue
        matched = sum(token in haystack for token in tokens)
        if matched:
            coverage = matched / len(tokens)
            best = max(best, weight * (0.48 + 0.42 * coverage))
    return best


def _search_article_records(query: str, db: Session) -> list[dict]:
    now = datetime.now(timezone.utc)
    articles = (
        db.query(Article)
        .filter(
            Article.status == "published",
            ((Article.published_at == None) | (Article.published_at <= now)),  # noqa: E711
        )
        .all()
    )
    results = []
    for article in articles:
        section_labels = " ".join(
            str(section.get("label") or section.get("path") or section.get("key") or "")
            if isinstance(section, dict) else str(section)
            for section in (article.sections or [])
        )
        body_text = re.sub(r"<[^>]*>", " ", " ".join((article.body or "", article.content or "")))
        block_text = _flatten_search_value(article.blocks or [])
        fields = [
            (article.title or "", 1.0),
            (" ".join((article.lead or "", article.excerpt or "")), 0.82),
            (" ".join((body_text, block_text, _flatten_search_value(article.tags or []))), 0.68),
            (" ".join((section_labels, article.methodika_subject or "", article.hub_path or "")), 0.62),
        ]
        score = _score_search_fields(query, fields)
        if score <= 0:
            continue
        snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", article.lead or article.excerpt or body_text or block_text)).strip()
        description = " ".join((snippet[:300], section_labels)).strip()
        results.append({
            "type": "article",
            "title": article.title,
            "url": f"/article/{article.slug or article.id}",
            "description": description[:360] or "Опубликованный материал сайта.",
            "section": section_labels,
            "score": score,
            "published_at": article.published_at.isoformat() if article.published_at else None,
        })
    return results


def _search_practice_records(query: str, db: Session) -> list[dict]:
    practices = db.query(Practice).filter(Practice.status == "published").all()
    results = []
    for practice in practices:
        fields = [
            (practice.title or "", 1.0),
            (" ".join((practice.summary or "", practice.topic or "")), 0.86),
            (" ".join((practice.description or "", practice.results or "")), 0.68),
            (" ".join((practice.organization or "", practice.municipality or "", practice.author_name or "", practice.target_audience or "")), 0.62),
        ]
        score = _score_search_fields(query, fields)
        if score <= 0:
            continue
        results.append({
            "type": "practice",
            "title": practice.title,
            "url": f"/praktiki/{practice.slug}/",
            "description": " · ".join(value for value in (practice.summary, practice.topic, practice.organization) if value)[:360],
            "section": "Каталог образовательных практик",
            "score": score,
            "published_at": practice.published_at.isoformat() if practice.published_at else None,
        })
    return results


def _pg_trgm_suggestions(query: str, db: Session | None = None, limit: int = 3) -> list[dict]:
    if db is None or engine.dialect.name != "postgresql":
        return []

    titles = [page["title"] for page in SITE_SEARCH_INDEX]
    urls = [page["url"] for page in SITE_SEARCH_INDEX]
    descriptions = [page["description"] for page in SITE_SEARCH_INDEX]
    try:
        rows = db.execute(
            text(
                """
                select title, url, description,
                       greatest(similarity(title, :query), similarity(url, :query), similarity(description, :query)) as score
                from unnest(:titles, :urls, :descriptions) as pages(title, url, description)
                order by score desc
                limit :limit
                """
            ),
            {"query": query, "titles": titles, "urls": urls, "descriptions": descriptions, "limit": limit},
        ).mappings().all()
        return [
            {"title": row["title"], "url": row["url"], "description": row["description"]}
            for row in rows
            if row["score"] and row["score"] > 0.05
        ]
    except Exception:
        db.rollback()
        return []


def smart_404_suggestions(request_url: str, db: Session | None = None, limit: int = 3) -> list[dict]:
    path = str(request_url or "/").split("?", 1)[0]
    if path in legacy_redirect_map:
        target = legacy_redirect_map[path]
        return [page for page in SITE_SEARCH_INDEX if page["url"] == target][:limit]

    trgm = _pg_trgm_suggestions(path, db=db, limit=limit)
    if trgm:
        return trgm[:limit]

    ranked = sorted(
        SITE_SEARCH_INDEX,
        key=lambda page: _score_page(path, page),
        reverse=True,
    )
    return ranked[:limit]


def _cors_origins_from_env() -> list[str]:
    raw_origins = os.getenv(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000",
    )
    return [origin.strip().rstrip("/") for origin in raw_origins.split(",") if origin.strip()]

# ── Планировщик (глобальный, чтобы была ссылка) ───────────────────────────────
_scheduler: Any | None = None
_rag_startup_task: asyncio.Task | None = None


def _apply_scheduler_settings(_previous, current) -> None:
    if _scheduler is not None:
        _scheduler.set_interval_hours(current.update_interval_hours)


register_settings_listener(_apply_scheduler_settings)


def _prepare_rag_startup() -> tuple[type, Any]:
    from updater import RAGScheduler

    init_rag()
    warmup_embeddings()
    return RAGScheduler, get_vectorstore()


async def _init_rag_and_scheduler_bg() -> None:
    global _scheduler

    mark_assistant_warmup_started()
    try:
        logger.info("[main] Initializing assistant RAG in background")
        scheduler_cls, vectorstore = await asyncio.to_thread(_prepare_rag_startup)

        update_interval_hours = get_assistant_settings().update_interval_hours
        _scheduler = scheduler_cls(
            vectorstore=vectorstore,
            embeddings=EMBEDDINGS,
            interval_hours=update_interval_hours,
            on_update_done=reload_all_sessions,
            run_on_start=False,
        )
        _scheduler.start()
        mark_assistant_warmup_completed()
        logger.info(f"[main] Scheduler started (every {update_interval_hours} h.)")
    except asyncio.CancelledError:
        logger.info("[main] Assistant RAG startup task cancelled")
        raise
    except Exception as e:
        set_assistant_last_error(assistant_startup_error_message(e))
        logger.error(f"[main] Assistant RAG startup failed: {e}", exc_info=True)


# ── Lifespan ──────────────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global _scheduler, _rag_startup_task

    # Start assistant warmup without blocking the API.
    _rag_startup_task = asyncio.create_task(_init_rag_and_scheduler_bg())

    yield

    # Остановка
    if _rag_startup_task and not _rag_startup_task.done():
        _rag_startup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await _rag_startup_task
    if _scheduler:
        _scheduler.stop()
    logger.info("[main] Сервер остановлен")


# ── FastAPI ───────────────────────────────────────────────────────────────────

# В продакшене документация API (/docs, /redoc, /openapi.json) не отдаётся:
# полный список эндпоинтов помогает искать уязвимости.
_API_DOCS_ENABLED = not is_production()

app = FastAPI(
    lifespan=lifespan,
    title="ИМЦРО API",
    docs_url=None,
    redoc_url="/redoc" if _API_DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _API_DOCS_ENABLED else None,
)

app.add_middleware(RateLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins_from_env(),
    allow_origin_regex=os.getenv("CORS_ALLOW_ORIGIN_REGEX", r"https?://(localhost|127\.0\.0\.1)(:\d+)?"),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")


if _API_DOCS_ENABLED:
    @app.get("/docs", include_in_schema=False)
    def local_docs():
        return HTMLResponse(local_openapi_docs_html())


@app.get("/health", include_in_schema=False)
def health_check():
    return {"status": "ok"}


def initialize_database() -> None:
    try:
        ensure_postgresql_extensions(engine)
        Base.metadata.create_all(bind=engine)
        remove_username_columns(engine)
        ensure_user_name_columns(engine)
        ensure_user_registration_date_column(engine)
        ensure_certificate_layout_columns(engine)
        ensure_article_editor_columns(engine)
        ensure_tpmpk_bot_question_columns(engine)
        ensure_tpmpk_slot_minutes_range(engine)
        ensure_tpmpk_duplicate_guard(engine)
        ensure_user_role_permission_columns(engine)
        ensure_appointment_user_columns(engine)
        with SessionLocal() as db:
            load_assistant_settings(db)
            ensure_dev_test_users(db)
    except (UnicodeDecodeError, SQLAlchemyError) as exc:
        raise RuntimeError(format_database_connection_error(exc)) from None


initialize_database()

app.include_router(assistant_router)
app.include_router(certificates_router)
app.include_router(users_router)
app.include_router(appointments_router)
app.include_router(articles_router)
app.include_router(audit_router)
app.include_router(portal_settings_router)
app.include_router(contact_info_router)
app.include_router(practices_router)
app.include_router(dashboard_router)
app.include_router(tpmpk_router)
app.include_router(dom_uchitelya_router)


# ── Состояние фоновых задач ───────────────────────────────────────────────────

@app.get("/api/search/")
def site_search(
    q: str = Query("", max_length=120),
    kind: str = Query("all", alias="type", pattern="^(all|page|article|practice)$"),
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    query = q.strip()
    if not query:
        return {"query": query, "type": kind, "total": 0, "results": []}

    results = []
    if kind in {"all", "page"}:
        for page in SITE_SEARCH_INDEX:
            score = _score_search_fields(query, [
                (page["title"], 1.0),
                (page.get("description", ""), 0.72),
                (page["url"], 0.55),
            ])
            if score <= 0:
                score = _score_page(query, page) * 0.55
            if score >= 0.12:
                results.append({**page, "type": "page", "section": "Разделы сайта", "score": score})
    if kind in {"all", "article"}:
        results.extend(_search_article_records(query, db))
    if kind in {"all", "practice"}:
        results.extend(_search_practice_records(query, db))

    results.sort(key=lambda item: (-item["score"], item["title"].casefold()))
    total = len(results)
    return {
        "query": query,
        "type": kind,
        "total": total,
        "results": results[offset:offset + limit],
    }


@app.exception_handler(StarletteHTTPException)
async def smart_404_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code != 404:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    db = SessionLocal()
    try:
        suggestions = smart_404_suggestions(str(request.url.path), db=db)
    finally:
        db.close()

    return JSONResponse(
        status_code=404,
        content={
            "detail": exc.detail or "Not Found",
            "message": "Страница не найдена",
            "suggestions": suggestions,
        },
    )


_bg_task_status: dict = {
    "running":    False,
    "mode":       None,       # "incremental" | "incremental_site" | "incremental_docs" | "reindex"
    "started_at": None,
    "progress":   None,       # {"stage", "current", "total", "detail"}
    "result":     None,
    "error":      None,
}


def _make_progress_cb():
    """Возвращает callback, пишущий прогресс в _bg_task_status['progress']."""
    def cb(stage: str, current: int, total: int, detail: str = ""):
        _bg_task_status["progress"] = {
            "stage":   stage,
            "current": current,
            "total":   total,
            "detail":  detail,
        }
    return cb


def _run_incremental_bg(sources: list[str] | None = None):
    """Фоновая функция инкрементального обновления."""
    from updater import incremental_update
    from update_state import UpdateState

    _bg_task_status.update({"running": True, "result": None, "error": None, "progress": None})
    try:
        state = UpdateState()
        stats = incremental_update(
            vectorstore=get_vectorstore(),
            embeddings=EMBEDDINGS,
            state=state,
            on_update_done=reload_all_sessions,
            sources=sources,
            progress_cb=_make_progress_cb(),
        )
        _bg_task_status["result"] = {"mode": "incremental", "stats": stats}
        logger.info("[update] Фоновое обновление завершено")
    except Exception as e:
        _bg_task_status["error"] = str(e)
        logger.error(f"[update] Фоновое обновление упало: {e}", exc_info=True)
    finally:
        _bg_task_status["running"]  = False
        _bg_task_status["progress"] = None


def _run_reindex_bg():
    """Фоновая функция полной переиндексации."""
    from updater import incremental_update
    from update_state import UpdateState
    import routers.assistant as _assistant_module
    from routers.assistant import cfg as _cfg, EMBEDDINGS as _EMBEDDINGS, reload_all_sessions as _reload

    _bg_task_status.update({"running": True, "result": None, "error": None, "progress": None})
    progress_cb = _make_progress_cb()
    try:
        logger.info(f"[reindex] ══ Начинаю полную переиндексацию (коллекция: {_cfg.collection_name}) ══")
        progress_cb("reindex_clear", 0, 0, "Очищаю коллекцию…")

        # Получаем существующий vectorstore
        vs = _assistant_module.get_vectorstore()

        # Удаляем все документы из коллекции (не трогаем саму коллекцию)
        # Это безопаснее чем delete_collection — не рвёт внутренние ссылки
        try:
            existing_ids = vs._collection.get(include=[])["ids"]
            if existing_ids:
                vs._collection.delete(ids=existing_ids)
                logger.info(f"[reindex] Удалено {len(existing_ids)} документов")
            else:
                logger.info("[reindex] Коллекция уже пустая")
            logger.info(f"[reindex] Векторов после очистки: {vs._collection.count()}")
        except Exception as e:
            logger.warning(f"[reindex] Ошибка очистки коллекции: {e}")

        # Сбрасываем state — удаляем файл чтобы всё считалось новым
        import os as _os
        try:
            _os.remove("update_state.json")
            logger.info("[reindex] update_state.json удалён")
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning(f"[reindex] Не удалось удалить update_state.json: {e}")
        state = UpdateState()   # создаём пустой (файла нет — загружает пустой)
        state.clear()           # гарантируем полный reindex даже если файл состояния остался

        # Полная индексация
        stats = incremental_update(
            vectorstore=vs,
            embeddings=_EMBEDDINGS,
            state=state,
            on_update_done=_reload,
            use_site_cache=True,
            progress_cb=progress_cb,
        )

        total = vs._collection.count()
        logger.info(f"[reindex] ══ Готово. Векторов в базе: {total} ══")
        _bg_task_status["result"] = {
            "mode": "full_reindex", "vectors": total, "stats": stats
        }
    except Exception as e:
        _bg_task_status["error"] = str(e)
        logger.error(f"[reindex] Ошибка: {e}", exc_info=True)
    finally:
        _bg_task_status["running"]  = False
        _bg_task_status["progress"] = None


# ── Служебные эндпоинты обновления ───────────────────────────────────────────
# Только для admin и methodist (require_assistant_admin): без проверки любой мог
# очистить индекс ассистента (/admin/reindex) и нагрузить сервер.

@app.get("/admin/update/status")
def update_status(_: User = Depends(require_assistant_admin)):
    """Статус планировщика + текущей фоновой задачи."""
    scheduler_info = _scheduler.status() if _scheduler else {"error": "Планировщик не запущен"}
    return {
        "scheduler":   scheduler_info,
        "background":  _bg_task_status,
    }


def _start_incremental(
    background_tasks: BackgroundTasks,
    sources:          list[str],
    mode_label:       str,
):
    if _bg_task_status["running"]:
        raise HTTPException(
            status_code=409,
            detail=f"Уже выполняется задача: {_bg_task_status['mode']}. Дождитесь завершения."
        )

    _bg_task_status.update({
        "mode":       mode_label,
        "started_at": datetime.now().isoformat(),
        "result":     None,
        "error":      None,
    })
    background_tasks.add_task(_run_incremental_bg, sources)
    return {
        "status":  "started",
        "mode":    mode_label,
        "sources": sources,
        "message": "Обновление запущено в фоне. Статус: GET /admin/update/status",
    }


@app.post("/admin/update/run")
def update_run_now(background_tasks: BackgroundTasks, _: User = Depends(require_assistant_admin)):
    """Инкрементальное обновление обоих источников (сайт + S3)."""
    return _start_incremental(background_tasks, ["site", "s3"], "incremental")


@app.post("/admin/update/site")
def update_site_only(background_tasks: BackgroundTasks, _: User = Depends(require_assistant_admin)):
    """Инкрементальное обновление только страниц сайта."""
    return _start_incremental(background_tasks, ["site"], "incremental_site")


@app.post("/admin/update/docs")
def update_docs_only(background_tasks: BackgroundTasks, _: User = Depends(require_assistant_admin)):
    """Инкрементальное обновление только документов из Yandex S3."""
    return _start_incremental(background_tasks, ["s3"], "incremental_docs")


@app.post("/admin/reindex")
def full_reindex(background_tasks: BackgroundTasks, _: User = Depends(require_assistant_admin)):
    """
    Полная переиндексация в фоне — очищает индекс и строит заново.
    Возвращает ответ сразу, переиндексация идёт в фоне (несколько минут).
    Статус: GET /admin/update/status
    """
    if _bg_task_status["running"]:
        raise HTTPException(
            status_code=409,
            detail=f"Уже выполняется задача: {_bg_task_status['mode']}. Дождитесь завершения."
        )

    _bg_task_status.update({
        "mode":       "reindex",
        "started_at": datetime.now().isoformat(),
        "result":     None,
        "error":      None,
    })
    background_tasks.add_task(_run_reindex_bg)
    return {
        "status":  "started",
        "mode":    "full_reindex",
        "message": "Переиндексация запущена в фоне. Статус: GET /admin/update/status",
    }




# ── Аутентификация ────────────────────────────────────────────────────────────

def _user_role(db: Session, user: User) -> UserRole | None:
    if user.role_id is None:
        return None
    return db.query(UserRole).filter(UserRole.id == user.role_id).first()


def _user_role_name(db: Session, user: User) -> str | None:
    role = _user_role(db, user)
    return role.role_name if role else None


def _user_response(db: Session, user: User) -> UserResponse:
    role = _user_role(db, user)
    return UserResponse(
        id=user.id,
        email=user.email,
        last_name=getattr(user, "last_name", None),
        first_name=getattr(user, "first_name", None),
        middle_name=getattr(user, "middle_name", None),
        created_at=getattr(user, "created_at", None),
        is_active=user.is_active,
        email_verified=bool(getattr(user, "email_verified", True)),
        role=role.role_name if role else None,
        can_access_internal_docs=bool(
            getattr(role, "can_access_internal_docs", False)
        ),
        permissions=user_permissions(user),
        allowed_methodika_subjects=getattr(user, "allowed_methodika_subjects", None) or [],
    )


def _token_response(db: Session, user: User) -> Token:
    role_name = _user_role_name(db, user)
    return Token(
        # ver: после смены пароля token_version растёт, и эти токены перестанут действовать
        access_token=create_access_token(
            data={"sub": user.email, "role": role_name, "ver": int(user.token_version or 0)},
            expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
        ),
        refresh_token=create_refresh_token(
            data={"sub": user.email, "ver": int(user.token_version or 0)},
            expires_delta=timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS),
        ),
        role=role_name,
        user=_user_response(db, user),
    )


def _password_matches_or_upgrade(db: Session, user: User, plain_password: str) -> bool:
    password_hash = getattr(user, "password_hash", None)
    if verify_password(plain_password, password_hash):
        return True

    if isinstance(password_hash, str) and password_hash == plain_password:
        user.password_hash = hash_password(plain_password)
        db.commit()
        db.refresh(user)
        logger.warning("Upgraded legacy plaintext password hash for user id=%s", user.id)
        return True

    return False


# Если EMAIL_VERIFICATION_REQUIRED=false — регистрация работает как раньше (без письма)
EMAIL_VERIFICATION_REQUIRED = os.getenv("EMAIL_VERIFICATION_REQUIRED", "true").strip().lower() in {
    "1", "true", "yes", "on",
}


# Минимальный интервал между письмами одному пользователю
EMAIL_RESEND_COOLDOWN_SECONDS = int(os.getenv("EMAIL_RESEND_COOLDOWN_SECONDS", "60"))


def _normalize_email(email: str) -> str:
    # User@Mail.ru и user@mail.ru — один и тот же ящик
    return str(email or "").strip().lower()


def _find_user_by_email(db: Session, email: str) -> User | None:
    # Сравнение без учёта регистра, чтобы находились и старые аккаунты,
    # созданные до нормализации email
    return db.query(User).filter(func.lower(User.email) == _normalize_email(email)).first()


# Назначения писем для таблицы email_send_throttle
EMAIL_PURPOSE_VERIFY = "verify"
EMAIL_PURPOSE_RESET = "reset"


def _as_utc(value: datetime) -> datetime:
    # SQLite (в тестах) возвращает время без часового пояса — считаем его UTC
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _email_slot_wait(db: Session, email: str, purpose: str) -> int:
    """Сколько секунд осталось до момента, когда на адрес снова можно отправить письмо (0 — уже можно)."""
    row = db.get(EmailSendThrottle, (_normalize_email(email), purpose))
    if row is None:
        return 0
    elapsed = (datetime.now(timezone.utc) - _as_utc(row.last_sent_at)).total_seconds()
    return max(0, math.ceil(EMAIL_RESEND_COOLDOWN_SECONDS - elapsed))


def _claim_email_slot(db: Session, email: str, purpose: str) -> int:
    """
    Атомарно «занимает» право отправить письмо на адрес. Возвращает 0, если право получено,
    иначе — сколько секунд ещё ждать.

    Работает по адресу, а не по пользователю: для незарегистрированного адреса слот
    занимается точно так же, поэтому ответы сервера не выдают, есть ли такой пользователь.

    1) UPDATE ... SET last_sent_at = now WHERE email = ... AND last_sent_at <= now - 60 сек
       — из нескольких одновременных запросов строку обновит только один;
    2) если строки ещё нет — INSERT; при гонке второй INSERT упадёт на PRIMARY KEY.
    """
    email = _normalize_email(email)
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=EMAIL_RESEND_COOLDOWN_SECONDS)
    updated = (
        db.query(EmailSendThrottle)
        .filter(
            EmailSendThrottle.email == email,
            EmailSendThrottle.purpose == purpose,
            EmailSendThrottle.last_sent_at <= cutoff,
        )
        .update({EmailSendThrottle.last_sent_at: now}, synchronize_session=False)
    )
    if updated == 1:
        db.commit()
        return 0
    db.rollback()

    db.add(EmailSendThrottle(email=email, purpose=purpose, last_sent_at=now))
    try:
        db.commit()
    except IntegrityError:
        # Строка уже есть, и интервал ещё не прошёл
        db.rollback()
        return max(1, _email_slot_wait(db, email, purpose))
    _forget_old_email_slots(db, now)
    return 0


def _mark_email_sent(db: Session, email: str, purpose: str) -> None:
    """Запоминает, что письмо отправлено прямо сейчас (без проверки интервала) — для регистрации."""
    email = _normalize_email(email)
    now = datetime.now(timezone.utc)
    updated = (
        db.query(EmailSendThrottle)
        .filter(EmailSendThrottle.email == email, EmailSendThrottle.purpose == purpose)
        .update({EmailSendThrottle.last_sent_at: now}, synchronize_session=False)
    )
    if updated == 0:
        db.add(EmailSendThrottle(email=email, purpose=purpose, last_sent_at=now))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # параллельный запрос уже записал время — этого достаточно


def _forget_old_email_slots(db: Session, now: datetime) -> None:
    # Строки старше суток больше ни на что не влияют — чистим, чтобы таблица не росла
    db.query(EmailSendThrottle).filter(
        EmailSendThrottle.last_sent_at < now - timedelta(days=1)
    ).delete(synchronize_session=False)
    db.commit()


def _schedule_verification_email(
    user: User,
    background_tasks: BackgroundTasks | None,
) -> None:
    token = create_email_verification_token(user.email)
    if background_tasks is not None:
        # Письмо уходит после того, как ответ уже отправлен клиенту,
        # поэтому медленный SMTP-сервер не тормозит регистрацию
        background_tasks.add_task(send_verification_email, user.email, token)
    else:
        send_verification_email(user.email, token)


@app.post("/auth/register", response_model=UserResponse, status_code=201)
def register(
    user_data: UserCreate,
    db: Session = Depends(get_db),
    background_tasks: BackgroundTasks = None,
):
    email = _normalize_email(user_data.email)
    if _find_user_by_email(db, email):
        raise HTTPException(status_code=400, detail="Email уже зарегистрирован")
    user = User(
        email=email,
        last_name=user_data.last_name,
        first_name=user_data.first_name,
        middle_name=user_data.middle_name,
        password_hash=hash_password(user_data.password),
        email_verified=not EMAIL_VERIFICATION_REQUIRED,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # Два одновременных запроса с одним email: оба прошли проверку выше,
        # но UNIQUE-ограничение в БД пропустило только первый INSERT
        db.rollback()
        raise HTTPException(status_code=400, detail="Email уже зарегистрирован")
    db.refresh(user)
    if EMAIL_VERIFICATION_REQUIRED:
        # письмо уходит сейчас — следующее можно будет запросить не раньше чем через 60 с
        _mark_email_sent(db, email, EMAIL_PURPOSE_VERIFY)
        _schedule_verification_email(user, background_tasks)
    return _user_response(db, user)


@app.post("/auth/verify-email")
def verify_email(payload: EmailVerifyRequest, db: Session = Depends(get_db)):
    email = decode_email_verification_token(payload.token)
    user = _find_user_by_email(db, email)
    if user is None:
        raise HTTPException(status_code=400, detail="Ссылка подтверждения недействительна или устарела")
    if not user.email_verified:
        user.email_verified = True
        db.commit()
    return {"message": "Почта подтверждена. Теперь можно войти.", "email": user.email}


@app.post("/auth/resend-verification")
def resend_verification(
    payload: ResendVerificationRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    wait = _claim_email_slot(db, payload.email, EMAIL_PURPOSE_VERIFY)
    # Ответы зависят только от того, как давно запрашивали письмо на этот адрес,
    # и одинаковы для зарегистрированных и незарегистрированных адресов.
    if wait > 0:
        return {
            "message": f"Письмо недавно уже запрашивали. Повторить запрос можно через {wait} с.",
            "retry_after_seconds": wait,
            "throttled": True,
        }
    user = _find_user_by_email(db, payload.email)
    if user is not None and not user.email_verified:
        _schedule_verification_email(user, background_tasks)
    return {
        "message": "Если адрес зарегистрирован и ещё не подтверждён, мы отправили письмо повторно.",
        "retry_after_seconds": EMAIL_RESEND_COOLDOWN_SECONDS,
        "throttled": False,
    }


# ── Восстановление пароля ─────────────────────────────────────────────────────

@app.post("/auth/forgot-password")
def forgot_password(
    payload: ForgotPasswordRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    wait = _claim_email_slot(db, payload.email, EMAIL_PURPOSE_RESET)
    # Как и в /auth/resend-verification: ответ одинаковый для любых адресов,
    # отличается только тем, как давно на этот адрес запрашивали письмо
    if wait > 0:
        return {
            "message": f"Письмо недавно уже запрашивали. Повторить запрос можно через {wait} с.",
            "retry_after_seconds": wait,
            "throttled": True,
        }
    user = _find_user_by_email(db, payload.email)
    if user is not None and user.is_active:
        token = create_password_reset_token(user.email, user.token_version or 0)
        background_tasks.add_task(send_password_reset_email, user.email, token)
    return {
        "message": "Если адрес зарегистрирован, мы отправили на него письмо со ссылкой для смены пароля. Ссылка действует 1 час.",
        "retry_after_seconds": EMAIL_RESEND_COOLDOWN_SECONDS,
        "throttled": False,
    }


def _set_new_password(db: Session, user: User, new_password: str, expected_version: int) -> bool:
    """
    Меняет пароль и увеличивает token_version одним UPDATE с условием
    «token_version всё ещё равен expected_version». Если два запроса пришли
    с одной ссылкой одновременно, условие выполнится только для первого.
    """
    values = {
        User.password_hash: hash_password(new_password),
        User.token_version: User.token_version + 1,
    }
    updated = (
        db.query(User)
        .filter(User.id == user.id, User.token_version == expected_version)
        .update(values, synchronize_session=False)
    )
    db.commit()
    return updated == 1


@app.post("/auth/reset-password")
def reset_password(payload: ResetPasswordRequest, db: Session = Depends(get_db)):
    email, version = decode_password_reset_token(payload.token)
    invalid = HTTPException(
        status_code=400,
        detail="Ссылка для сброса пароля недействительна или устарела. Запросите новую.",
    )
    user = _find_user_by_email(db, email)
    if user is None or not user.is_active or (user.token_version or 0) != version:
        raise invalid
    # 422, а не 400: ссылка в порядке (и не расходуется), просто нужен другой пароль
    if verify_password(payload.new_password, user.password_hash):
        raise HTTPException(status_code=422, detail="Новый пароль не должен совпадать с текущим.")
    if not _set_new_password(db, user, payload.new_password, version):
        raise invalid
    # Пользователь перешёл по ссылке из письма — значит, доступ к ящику у него есть
    db.query(User).filter(User.id == user.id).update({User.email_verified: True}, synchronize_session=False)
    db.commit()
    return {"message": "Пароль изменён. Теперь можно войти с новым паролем."}


@app.post("/auth/login", response_model=Token)
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    user = _find_user_by_email(db, form_data.username)
    if not user or not _password_matches_or_upgrade(db, user, form_data.password):
        raise HTTPException(
            status_code=401,
            detail="Неверный логин или пароль",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if EMAIL_VERIFICATION_REQUIRED and not getattr(user, "email_verified", True):
        # Пароль уже проверен, поэтому точное время до повторной отправки
        # можно сообщить, ничего не раскрывая постороннему
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Почта не подтверждена. Перейдите по ссылке из письма, которое мы отправили при регистрации.",
                "code": "email_not_verified",
                "retry_after_seconds": _email_slot_wait(db, user.email, EMAIL_PURPOSE_VERIFY),
            },
        )
    return _token_response(db, user)


@app.post("/auth/refresh", response_model=Token)
def refresh_auth_token(
    payload: RefreshTokenRequest,
    db: Session = Depends(get_db),
):
    user = get_user_from_refresh_token(payload.refresh_token, db)
    return _token_response(db, user)


@app.post("/auth/change-password", response_model=Token)
def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    # 400, а не 401: на 401 фронтенд решит, что истекла сессия, и разлогинит пользователя
    if not _password_matches_or_upgrade(db, current_user, payload.current_password):
        raise HTTPException(status_code=400, detail="Текущий пароль указан неверно.")
    if verify_password(payload.new_password, current_user.password_hash):
        raise HTTPException(status_code=422, detail="Новый пароль не должен совпадать с текущим.")
    if not _set_new_password(db, current_user, payload.new_password, current_user.token_version or 0):
        # Пароль успели сменить параллельным запросом (например, с другого устройства)
        raise HTTPException(status_code=409, detail="Пароль только что был изменён. Войдите заново.")
    db.refresh(current_user)
    # Старые токены (в том числе на других устройствах) больше не действуют,
    # а этому устройству выдаём новые, чтобы пользователь остался в системе
    return _token_response(db, current_user)


@app.get("/auth/me", response_model=UserResponse)
def get_me(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _user_response(db, current_user)


@app.put("/auth/me", response_model=UserResponse)
def update_me(
    user_data: UserProfileUpdate,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    payload = user_data.model_dump(exclude_unset=True)
    for field in ("last_name", "first_name", "middle_name"):
        if field in payload:
            value = payload[field]
            setattr(current_user, field, value.strip() if isinstance(value, str) else value)
    db.commit()
    db.refresh(current_user)
    return _user_response(db, current_user)


logger.info("Сервер запущен успешно")
logger.info(f"  • Автообновление RAG:         каждые {get_assistant_settings().update_interval_hours} ч.")
logger.info("  • Инкрементальное обновление: POST /admin/update/run   (сайт + S3)")
logger.info("  • Только сайт:                POST /admin/update/site")
logger.info("  • Только документы:           POST /admin/update/docs")
logger.info("  • Полная переиндексация:      POST /admin/reindex")
logger.info("  • Статус:                     GET  /admin/update/status")
