from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from auth import get_current_user
from database import get_db
from models import Article, AuditLog, CertificateTemplate, GeneratedCertificate, User
from permissions import has_permission, user_role_name
from schemas import AuditLogResponse

router = APIRouter(tags=["dashboard"])


class DashboardMetrics(BaseModel):
    articles_in_progress: int | None = None
    published_articles: int | None = None
    certificates_this_year: int | None = None
    active_users: int | None = None


class DashboardArticle(BaseModel):
    id: int
    title: str
    status: str
    published_at: datetime | None
    updated_at: datetime | None


class DashboardCertificate(BaseModel):
    id: int
    template_name: str
    recipient_name: str | None
    generated_at: datetime | None
    file_url: str


class DashboardResponse(BaseModel):
    metrics: DashboardMetrics
    available: dict[str, bool]
    own_articles: bool
    own_certificates: bool
    academic_year: str
    latest_articles: list[DashboardArticle]
    latest_certificates: list[DashboardCertificate]
    activity: list[AuditLogResponse]
    updated_at: datetime


@router.get("/api/admin/dashboard/", response_model=DashboardResponse)
def get_dashboard(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    role = user_role_name(current_user)
    available = {
        # Match the roles and ownership rules of /api/admin/articles/.
        "articles": role in {"admin", "methodist"} and has_permission(current_user, "articles", "view"),
        "certificates": has_permission(current_user, "certificates", "edit"),
        "users": role == "admin",
        "activity": has_permission(current_user, "audit_log", "view"),
    }
    if role == "domu_editor" or not (
        role in {"admin", "methodist"}
        or has_permission(current_user, "articles", "view")
        or has_permission(current_user, "certificates", "view")
        or has_permission(current_user, "certificate_templates", "view")
    ):
        raise HTTPException(status_code=403, detail="Access denied")

    now = datetime.now(timezone.utc)
    local_now = now.astimezone(ZoneInfo("Asia/Irkutsk"))
    start_year = local_now.year if local_now.month >= 9 else local_now.year - 1
    year_start = datetime(start_year, 9, 1, tzinfo=ZoneInfo("Asia/Irkutsk")).astimezone(timezone.utc)
    metrics = DashboardMetrics()
    own = role != "admin"
    latest_articles = []
    latest_certificates = []
    activity = []

    if available["articles"]:
        articles = db.query(Article)
        if own:
            articles = articles.filter(Article.author_id == current_user.id)
        metrics.articles_in_progress = articles.filter(or_(
            Article.status == "draft",
            and_(Article.status == "published", Article.published_at > now),
        )).count()
        metrics.published_articles = articles.filter(
            Article.status == "published",
            or_(Article.published_at.is_(None), Article.published_at <= now),
        ).count()
        latest_articles = articles.order_by(Article.updated_at.desc(), Article.id.desc()).limit(5).all()

    if available["certificates"]:
        certificates = db.query(GeneratedCertificate)
        if own:
            certificates = certificates.filter(GeneratedCertificate.generated_by_id == current_user.id)
        metrics.certificates_this_year = certificates.filter(
            GeneratedCertificate.generated_at >= year_start,
            GeneratedCertificate.generated_at <= now,
        ).count()
        rows = certificates.add_entity(CertificateTemplate).join(
            CertificateTemplate, GeneratedCertificate.template_id == CertificateTemplate.id,
        ).order_by(GeneratedCertificate.generated_at.desc(), GeneratedCertificate.id.desc()).limit(5).all()
        latest_certificates = [DashboardCertificate(
            id=certificate.id,
            template_name=template.name,
            recipient_name=certificate.recipient_name,
            generated_at=certificate.generated_at,
            file_url=certificate.file_url,
        ) for certificate, template in rows]

    if available["users"]:
        metrics.active_users = db.query(User).filter(User.is_active.is_(True)).count()
    if available["activity"]:
        activity = db.query(AuditLog).order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(5).all()

    return DashboardResponse(
        metrics=metrics,
        available=available,
        own_articles=own,
        own_certificates=own,
        academic_year=f"{start_year}/{start_year + 1}",
        latest_articles=[DashboardArticle(
            id=article.id, title=article.title, status=article.status,
            published_at=article.published_at, updated_at=article.updated_at,
        ) for article in latest_articles],
        latest_certificates=latest_certificates,
        activity=activity,
        updated_at=now,
    )
