from __future__ import annotations

from pydantic import BaseModel, EmailStr, Field, TypeAdapter, field_validator, model_validator
from datetime import datetime
from typing import Any, Optional, List, Dict
from urllib.parse import urlparse


# ====================== Аутентификация ======================
# Требования к паролю — одни и те же для регистрации, сброса и смены пароля
PASSWORD_MIN_LENGTH = 8


def _check_password_rules(value: str) -> str:
    if len(value or "") < PASSWORD_MIN_LENGTH:
        raise ValueError(f"Пароль должен быть не короче {PASSWORD_MIN_LENGTH} символов")
    return value


class UserCreate(BaseModel):
    email: EmailStr
    last_name: Optional[str] = Field(None, max_length=100)
    first_name: Optional[str] = Field(None, max_length=100)
    middle_name: Optional[str] = Field(None, max_length=100)
    password: str

    @field_validator("password")
    @classmethod
    def _password_rules(cls, value: str) -> str:
        return _check_password_rules(value)


class UserProfileUpdate(BaseModel):
    last_name: Optional[str] = Field(None, max_length=100)
    first_name: Optional[str] = Field(None, max_length=100)
    middle_name: Optional[str] = Field(None, max_length=100)


class UserAdminCreate(BaseModel):
    email: EmailStr
    last_name: Optional[str] = Field(None, max_length=100)
    first_name: Optional[str] = Field(None, max_length=100)
    middle_name: Optional[str] = Field(None, max_length=100)
    password: str = Field(..., min_length=6)
    role: Optional[str] = Field("user", max_length=50)
    is_active: bool = True
    allowed_methodika_subjects: List[str] = Field(default_factory=list)

    @field_validator("role")
    @classmethod
    def _normalize_role(cls, value: str | None) -> str:
        return str(value or "user").strip().lower() or "user"


class UserAdminUpdate(BaseModel):
    email: Optional[EmailStr] = None
    last_name: Optional[str] = Field(None, max_length=100)
    first_name: Optional[str] = Field(None, max_length=100)
    middle_name: Optional[str] = Field(None, max_length=100)
    password: Optional[str] = Field(None, min_length=6)
    role: Optional[str] = Field(None, max_length=50)
    is_active: Optional[bool] = None
    allowed_methodika_subjects: Optional[List[str]] = None

    @field_validator("role")
    @classmethod
    def _normalize_role(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return str(value or "").strip().lower() or None


class RoleResponse(BaseModel):
    id: int
    role_name: str
    permissions: Dict[str, str] = Field(default_factory=dict)

    model_config = {"from_attributes": True}


class RolePermissionsUpdate(BaseModel):
    permissions: Dict[str, str] = Field(default_factory=dict)

    @field_validator("permissions")
    @classmethod
    def _validate_permissions(cls, value: Dict[str, str]) -> Dict[str, str]:
        allowed_modules = {
            "articles",
            "certificates",
            "certificate_templates",
            "users_roles",
            "tpmpk",
            "audit_log",
            "portal_settings",
            "practice_expert",
            "contact_info",
        }
        allowed_levels = {"none", "view", "edit"}
        invalid_modules = set(value) - allowed_modules
        if invalid_modules:
            raise ValueError(f"unknown permission modules: {', '.join(sorted(invalid_modules))}")

        normalized: Dict[str, str] = {}
        for module_key, level in value.items():
            normalized_level = str(level or "none").strip().lower()
            if normalized_level not in allowed_levels:
                raise ValueError("permission level must be none, view, or edit")
            normalized[module_key] = normalized_level
        return normalized


class AuditLogResponse(BaseModel):
    id: int
    user_id: Optional[int] = None
    user_name: Optional[str] = None
    user_email: Optional[str] = None
    action: str
    entity_type: str
    entity_id: Optional[int] = None
    details: Dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    model_config = {"from_attributes": True}


class PortalSettingsUpdate(BaseModel):
    portal_name: str = Field("МКУ ИМЦРО", min_length=1, max_length=200)
    contact_email: Optional[str] = Field(None, max_length=255)
    contact_phone: Optional[str] = Field(None, max_length=100)
    contact_address: Optional[str] = Field(None, max_length=500)
    footer_text: Optional[str] = Field(None, max_length=500)


class PortalSettingsResponse(PortalSettingsUpdate):
    id: int
    updated_by_id: Optional[int] = None
    updated_at: datetime

    model_config = {"from_attributes": True}


class SiteContactItem(BaseModel):
    label: str = Field(..., min_length=1, max_length=100)
    value: str = Field("", max_length=1000)
    href: Optional[str] = Field(None, max_length=1000)
    group: Optional[str] = Field(None, max_length=200)
    card: Optional[str] = Field(None, max_length=200)
    key: Optional[str] = Field(None, max_length=200)

    @field_validator("label", "value", "href", "group", "card", "key")
    @classmethod
    def _trim_contact_values(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("label")
    @classmethod
    def _require_contact_label(cls, value: str) -> str:
        if not value:
            raise ValueError("Укажите подпись контактного поля")
        return value

    @field_validator("href")
    @classmethod
    def _validate_contact_href(cls, value: Optional[str]) -> Optional[str]:
        if value and not value.startswith(("tel:", "mailto:", "https://", "http://", "/")):
            raise ValueError("Ссылка должна начинаться с tel:, mailto:, http://, https:// или /")
        return value


class SiteContactInfoUpdate(BaseModel):
    path: str = Field(..., min_length=1, max_length=300)
    title: str = Field("Контактная информация", min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=1000)
    contacts: List[SiteContactItem] = Field(default_factory=list, max_length=200)

    @field_validator("path")
    @classmethod
    def _normalize_contact_path(cls, value: str) -> str:
        path = value.strip()
        if not path.startswith("/") or "?" in path or "#" in path or ".." in path:
            raise ValueError("Укажите корректный путь страницы")
        return "/" if path == "/" else path.rstrip("/") + "/"


class SiteContactInfoResponse(SiteContactInfoUpdate):
    id: int
    updated_by_id: Optional[int] = None
    updated_at: datetime

    model_config = {"from_attributes": True}


class UserResponse(BaseModel):
    id: int
    email: str
    last_name: Optional[str] = None
    first_name: Optional[str] = None
    middle_name: Optional[str] = None
    created_at: Optional[datetime] = None
    is_active: bool
    email_verified: bool = True
    role: str = "user"
    can_access_internal_docs: bool = False
    permissions: Dict[str, str] = Field(default_factory=dict)
    allowed_methodika_subjects: List[str] = Field(default_factory=list)

    @field_validator("role", mode="before")
    @classmethod
    def _normalize_role(cls, value):
        if value is None:
            return "user"
        if isinstance(value, str):
            return value
        return getattr(value, "role_name", "user")

    @field_validator("allowed_methodika_subjects", mode="before")
    @classmethod
    def _normalize_allowed_subjects(cls, value):
        return value or []

    @field_validator("can_access_internal_docs", mode="before")
    @classmethod
    def _normalize_internal_docs_access(cls, value):
        return bool(value)

    @field_validator("email_verified", mode="before")
    @classmethod
    def _normalize_email_verified(cls, value):
        # У объекта, ещё не сохранённого в БД, значение может быть None
        return True if value is None else bool(value)

    model_config = {"from_attributes": True}


class Token(BaseModel):
    access_token: str
    refresh_token: Optional[str] = None
    token_type: str = "bearer"
    role: Optional[str] = None
    user: Optional[UserResponse] = None


class RefreshTokenRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1)


class EmailVerifyRequest(BaseModel):
    token: str = Field(..., min_length=1)


class ResendVerificationRequest(BaseModel):
    email: EmailStr


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _password_rules(cls, value: str) -> str:
        return _check_password_rules(value)


class ResetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=1)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _password_rules(cls, value: str) -> str:
        return _check_password_rules(value)


class TokenData(BaseModel):
    email: str | None = None


class AppointmentCreate(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=200)
    appointment_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    appointment_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    comment: Optional[str] = Field(None, max_length=500)


class AppointmentResponse(BaseModel):
    id: int
    user_id: Optional[int] = None
    user_email: Optional[str] = None
    full_name: str
    appointment_date: str
    appointment_time: str
    comment: Optional[str]
    status: str = "new"
    source: str = "site"
    created_at: datetime
    updated_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


PUBLISHING_SCOPES = {"imcro_only", "dom_uchitelya_only", "both"}
ARTICLE_STATUSES = {"draft", "published", "archive"}


class ArticleBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    slug: str = Field(..., min_length=1, max_length=160)
    status: str = Field("draft", max_length=20)
    excerpt: Optional[str] = Field(None, max_length=800)
    image: Optional[str] = Field(None, max_length=500)
    lead: Optional[str] = Field(None, max_length=800)
    body: str = ""
    cover_image_url: Optional[str] = Field(None, max_length=500)
    is_pinned: bool = False
    duplicate_to_main: bool = False
    duplicate_to_events: bool = False
    blocks: List[Dict] = Field(default_factory=list)
    attachments: List[Dict] = Field(default_factory=list)
    categories: List = Field(default_factory=list)
    tags: List = Field(default_factory=list)
    sections: List[Dict] = Field(default_factory=list)
    publishing_scope: str = "both"
    methodika_subject: Optional[str] = Field(None, max_length=120)
    dom_uchitelya_section: Optional[str] = Field(None, max_length=120)
    noko_section: Optional[str] = Field(None, max_length=120)
    hub_kind: Optional[str] = Field(None, max_length=64)
    hub_path: Optional[str] = Field(None, max_length=160)
    published_at: Optional[datetime] = None

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str) -> str:
        slug = "-".join(str(value or "").strip().lower().split())
        if not slug:
            raise ValueError("slug is required")
        return slug

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str) -> str:
        if value not in ARTICLE_STATUSES:
            raise ValueError("status must be draft, published, or archive")
        return value

    @field_validator("publishing_scope")
    @classmethod
    def _validate_publishing_scope(cls, value: str) -> str:
        if value not in PUBLISHING_SCOPES:
            raise ValueError("publishing_scope must be imcro_only, dom_uchitelya_only, or both")
        return value

    @model_validator(mode="after")
    def _sync_legacy_fields(self):
        if self.lead is None and self.excerpt is not None:
            self.lead = self.excerpt
        if self.excerpt is None and self.lead is not None:
            self.excerpt = self.lead
        if self.cover_image_url is None and self.image is not None:
            self.cover_image_url = self.image
        if self.image is None and self.cover_image_url is not None:
            self.image = self.cover_image_url
        return self


class ArticleCreate(ArticleBase):
    pass


class ArticleUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=300)
    slug: Optional[str] = Field(None, min_length=1, max_length=160)
    status: Optional[str] = Field(None, max_length=20)
    excerpt: Optional[str] = Field(None, max_length=800)
    image: Optional[str] = Field(None, max_length=500)
    lead: Optional[str] = Field(None, max_length=800)
    body: Optional[str] = None
    cover_image_url: Optional[str] = Field(None, max_length=500)
    is_pinned: Optional[bool] = None
    duplicate_to_main: Optional[bool] = None
    duplicate_to_events: Optional[bool] = None
    blocks: Optional[List[Dict]] = None
    attachments: Optional[List[Dict]] = None
    categories: Optional[List] = None
    tags: Optional[List] = None
    sections: Optional[List[Dict]] = None
    publishing_scope: Optional[str] = None
    methodika_subject: Optional[str] = Field(None, max_length=120)
    dom_uchitelya_section: Optional[str] = Field(None, max_length=120)
    noko_section: Optional[str] = Field(None, max_length=120)
    hub_kind: Optional[str] = Field(None, max_length=64)
    hub_path: Optional[str] = Field(None, max_length=160)
    published_at: Optional[datetime] = None

    @field_validator(
        "title", "slug", "status", "body", "blocks", "attachments", "categories", "tags",
        "sections", "publishing_scope", "is_pinned", "duplicate_to_main", "duplicate_to_events",
        mode="before",
    )
    @classmethod
    def _reject_explicit_null(cls, value):
        if value is None:
            raise ValueError("This field cannot be null; omit it to keep the current value")
        return value

    @field_validator("slug")
    @classmethod
    def _normalize_slug(cls, value: str | None) -> str | None:
        if value is None:
            return value
        slug = "-".join(str(value or "").strip().lower().split())
        if not slug:
            raise ValueError("slug is required")
        return slug

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str | None) -> str | None:
        if value is not None and value not in ARTICLE_STATUSES:
            raise ValueError("status must be draft, published, or archive")
        return value

    @field_validator("publishing_scope")
    @classmethod
    def _validate_publishing_scope(cls, value: str | None) -> str | None:
        if value is not None and value not in PUBLISHING_SCOPES:
            raise ValueError("publishing_scope must be imcro_only, dom_uchitelya_only, or both")
        return value


class ArticleResponse(ArticleBase):
    id: int
    author_id: Optional[int]
    author_name: Optional[str] = None
    author_full_name: Optional[str] = None
    author_last_name: Optional[str] = None
    author_first_name: Optional[str] = None
    author_middle_name: Optional[str] = None
    author_key: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class ArticleListResponse(BaseModel):
    title: Optional[str] = None
    items: List[ArticleResponse]


PRACTICE_STATUSES = {"pending", "draft", "published", "archive"}
PRACTICE_LEVELS = {"Начальный", "Продвинутый", "Высший"}
PRACTICE_UNASSIGNED_LEVEL = "Не присвоен"
PRACTICE_IMPLEMENTATION_LEVELS = {"Институциональный", "Муниципальный", "Региональный", "Федеральный"}
PRACTICE_TYPES = {"Педагогическая практика", "Методическая практика", "Управленческая практика"}
PRACTICE_EDUCATION_LEVELS = {
    "Начальное общее образование",
    "Основное общее образование",
    "Среднее общее образование",
}
PRACTICE_AUDIENCE_GROUPS = {
    "Обучающиеся",
    "Родители",
    "Учителя-предметники",
    "Классные руководители",
    "Методисты",
    "Наставники",
    "Педагоги дополнительного образования",
    "Педагоги-психологи",
    "Учителя-логопеды",
    "Учителя-дефектологи",
    "Воспитатели ДОУ",
    "Заведующие ДОУ",
    "Заместители заведующего ДОУ",
    "Директора образовательных организаций",
    "Заместители директора по УВР",
    "Заместители директора по ВР",
    "Заместители директора по НМР",
}
PRACTICE_CHANGE_SCOPES = {
    "Уровень образовательной организации",
    "Уровень класса или группы",
    "Уровень муниципалитета",
    "Уровень региона",
}
PRACTICE_SUPPORT_OPTIONS = {
    "Предоставить информационные материалы",
    "Предоставить методические материалы",
    "Провести вебинар, семинар или мастер-класс",
    "Сопровождать реализацию проекта",
}
PRACTICE_TOPICS = {
    "Практики развития системы оценки качества образования",
    "Практики развития финансовой грамотности",
    "Современные образовательные технологии и методики",
    "Практики инклюзивного образования и работа с детьми с ОВЗ",
    "Практики воспитания",
    "Практики работы специалистов с детьми с ОВЗ",
    "Практики взаимодействия общего и дополнительного образования",
    "Сетевое взаимодействие общего, дополнительного и профессионального образования",
    "Практики выявления и индивидуального сопровождения высокомотивированных школьников",
    "Практики наставничества",
    "Практики по самоопределению и профессиональной ориентации обучающихся",
    "Практики здоровьесбережения",
    "Практики развития дошкольного образования",
    "Практики профилактики деструктивного поведения обучающихся",
    "Практики профессионального развития педагогических работников и управленческих кадров",
    "Развитие цифровой образовательной среды",
}


class PracticeBase(BaseModel):
    title: str = Field(..., min_length=1, max_length=300)
    slug: Optional[str] = Field(None, max_length=180)
    summary: str = Field("", max_length=1200)
    description: str = ""
    topic: str = Field(..., min_length=1, max_length=200)
    level: str = Field(PRACTICE_UNASSIGNED_LEVEL, max_length=40)
    practice_type: Optional[str] = Field(None, max_length=40)
    implementation_level: Optional[str] = Field(None, max_length=40)
    application_data: Dict[str, Any] = Field(default_factory=dict)
    organization: str = Field(..., min_length=1, max_length=300)
    municipality: Optional[str] = Field(None, max_length=200)
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    author_name: str = Field(..., min_length=1, max_length=200)
    author_email: Optional[EmailStr] = None
    target_audience: Optional[str] = Field(None, max_length=500)
    implementation_period: Optional[str] = Field(None, max_length=200)
    results: Optional[str] = None
    materials: List[Dict[str, Any]] = Field(default_factory=list)
    cover_image_url: Optional[str] = Field(None, max_length=500)

    @field_validator("level")
    @classmethod
    def _validate_level(cls, value: str) -> str:
        if value not in PRACTICE_LEVELS | {PRACTICE_UNASSIGNED_LEVEL}:
            raise ValueError("Недопустимый уровень становления практики")
        return value

    @field_validator("practice_type")
    @classmethod
    def _validate_practice_type(cls, value: str | None) -> str | None:
        if value is not None and value not in PRACTICE_TYPES:
            raise ValueError("Недопустимый тип практики")
        return value

    @field_validator("implementation_level")
    @classmethod
    def _validate_implementation_level(cls, value: str | None) -> str | None:
        if value is not None and value not in PRACTICE_IMPLEMENTATION_LEVELS:
            raise ValueError("Недопустимый территориальный уровень реализации практики")
        return value

    @model_validator(mode="after")
    def _validate_coordinates(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        return self


class PracticeSubmissionCreate(PracticeBase):
    @model_validator(mode="after")
    def _validate_application(self):
        is_expanded_application = bool(
            self.practice_type
            or self.implementation_level
            or self.application_data
        )
        if not is_expanded_application:
            return self

        if self.topic not in PRACTICE_TOPICS:
            raise ValueError("Выберите направление из списка")
        if self.practice_type not in PRACTICE_TYPES:
            raise ValueError("Выберите тип практики")
        if self.implementation_level not in PRACTICE_IMPLEMENTATION_LEVELS:
            raise ValueError("Выберите уровень реализации практики")
        if not self.municipality or not self.municipality.strip():
            raise ValueError("Укажите территорию реализации практики")

        required_text = {
            "short_organization": "краткое название организации",
            "postal_code": "почтовый индекс",
            "street": "улицу",
            "house_number": "номер дома",
            "organization_url": "ссылку на материалы на сайте организации",
            "curator_name": "Ф.И.О. ответственного лица",
            "curator_position": "должность ответственного лица",
            "curator_work_phone": "рабочий телефон ответственного лица",
            "curator_email": "электронную почту ответственного лица",
            "implementers": "реализаторов практики",
            "keywords": "ключевые слова",
            "relevance": "актуальность практики",
            "problems": "проблему, цель и задачи практики",
            "goal": "цель практики",
            "tasks": "задачи практики",
            "core_idea": "основную идею практики",
            "implementation_methods": "средства и методы реализации",
            "quantitative_results": "количественные результаты",
            "qualitative_results": "качественные результаты",
            "result_measurement": "способы измерения результатов",
            "difficulties": "трудности реализации",
            "recommendations": "рекомендации для коллег",
        }
        missing = [label for key, label in required_text.items() if not str(self.application_data.get(key) or "").strip()]
        required_lists = {
            "education_levels": "уровень образования",
            "audience_groups": "группу участников",
            "change_scopes": "масштаб изменений",
        }
        missing.extend(
            label
            for key, label in required_lists.items()
            if not isinstance(self.application_data.get(key), list) or not self.application_data[key]
        )
        if missing:
            raise ValueError("Заполните обязательные поля: " + ", ".join(missing))

        organization_url = urlparse(str(self.application_data.get("organization_url") or "").strip())
        if organization_url.scheme not in {"http", "https"} or not organization_url.netloc:
            raise ValueError("Укажите полную ссылку на материалы организации, начиная с http:// или https://")

        allowed_lists = {
            "education_levels": PRACTICE_EDUCATION_LEVELS,
            "audience_groups": PRACTICE_AUDIENCE_GROUPS,
            "change_scopes": PRACTICE_CHANGE_SCOPES,
            "support_options": PRACTICE_SUPPORT_OPTIONS,
        }
        invalid = []
        for key, allowed in allowed_lists.items():
            values = self.application_data.get(key, [])
            if not isinstance(values, list):
                if key != "support_options" or values is not None:
                    invalid.append(key)
                continue
            if any(not isinstance(item, str) or item not in allowed for item in values):
                invalid.append(key)
        if invalid:
            raise ValueError("Содержатся недопустимые варианты в полях: " + ", ".join(invalid))

        for key in ("is_repeat_application", "low_performance_school", "has_tochka_rosta"):
            value = self.application_data.get(key)
            if value is not None and not isinstance(value, bool):
                raise ValueError("Некорректный ответ в дополнительной информации")

        email_adapter = TypeAdapter(EmailStr)
        try:
            for address in str(self.application_data.get("curator_email") or "").split(";"):
                email_adapter.validate_python(address.strip())
        except ValueError as exc:
            raise ValueError("Проверьте адреса электронной почты ответственного лица") from exc
        return self


class PracticeAdminCreate(PracticeBase):
    status: str = "draft"

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str) -> str:
        if value not in PRACTICE_STATUSES:
            raise ValueError("status must be pending, draft, published, or archive")
        return value


class PracticeAdminUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=300)
    slug: Optional[str] = Field(None, max_length=180)
    summary: Optional[str] = Field(None, max_length=1200)
    description: Optional[str] = None
    topic: Optional[str] = Field(None, min_length=1, max_length=200)
    level: Optional[str] = Field(None, max_length=40)
    practice_type: Optional[str] = Field(None, max_length=40)
    implementation_level: Optional[str] = Field(None, max_length=40)
    application_data: Optional[Dict[str, Any]] = None
    organization: Optional[str] = Field(None, min_length=1, max_length=300)
    municipality: Optional[str] = Field(None, max_length=200)
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    author_name: Optional[str] = Field(None, min_length=1, max_length=200)
    author_email: Optional[EmailStr] = None
    target_audience: Optional[str] = Field(None, max_length=500)
    implementation_period: Optional[str] = Field(None, max_length=200)
    results: Optional[str] = None
    materials: Optional[List[Dict[str, Any]]] = None
    cover_image_url: Optional[str] = Field(None, max_length=500)
    status: Optional[str] = None

    @field_validator("level")
    @classmethod
    def _validate_level(cls, value: str | None) -> str | None:
        if value is not None and value not in PRACTICE_LEVELS | {PRACTICE_UNASSIGNED_LEVEL}:
            raise ValueError("Недопустимый уровень становления практики")
        return value

    @field_validator("practice_type")
    @classmethod
    def _validate_practice_type(cls, value: str | None) -> str | None:
        if value is not None and value not in PRACTICE_TYPES:
            raise ValueError("Недопустимый тип практики")
        return value

    @field_validator("implementation_level")
    @classmethod
    def _validate_implementation_level(cls, value: str | None) -> str | None:
        if value is not None and value not in PRACTICE_IMPLEMENTATION_LEVELS:
            raise ValueError("Недопустимый территориальный уровень реализации практики")
        return value

    @field_validator("status")
    @classmethod
    def _validate_status(cls, value: str | None) -> str | None:
        if value is not None and value not in PRACTICE_STATUSES:
            raise ValueError("status must be pending, draft, published, or archive")
        return value


class PracticeResponse(PracticeBase):
    id: int
    status: str
    created_by_id: Optional[int] = None
    created_at: datetime
    updated_at: datetime
    published_at: Optional[datetime] = None

    model_config = {"from_attributes": True}


class PracticeListResponse(BaseModel):
    items: List[PracticeResponse]
    total: int


class PracticeStatisticsTopic(BaseModel):
    topic: str
    total: int
    levels: Dict[str, int]


class PracticeStatisticsResponse(BaseModel):
    total: int
    by_level: Dict[str, int]
    by_topic: List[PracticeStatisticsTopic]


class PracticeMapItem(BaseModel):
    id: int
    slug: str
    title: str
    summary: Optional[str] = None
    topic: str
    level: str
    organization: str
    municipality: Optional[str] = None
    address: Optional[str] = None
    latitude: float
    longitude: float

    model_config = {"from_attributes": True}


class PracticeMapResponse(BaseModel):
    items: List[PracticeMapItem]
    total: int
    unlocated_total: int


class PracticeConclusionCreate(BaseModel):
    content: str = Field(..., min_length=10, max_length=10000)

    @field_validator("content")
    @classmethod
    def _validate_content(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 10:
            raise ValueError("Заключение должно содержать не менее 10 символов")
        return normalized


class PracticeConclusionResponse(BaseModel):
    id: int
    practice_id: int
    expert_name: str
    content: str
    created_at: datetime
    updated_at: datetime
    is_mine: bool = False


class PracticeConclusionListResponse(BaseModel):
    items: List[PracticeConclusionResponse]
    total: int


# ====================== ШАБЛОНЫ ======================
class CertificateTemplateCreate(BaseModel):
    name: str = Field(..., max_length=200)
    background_url: Optional[str] = None
    signers_y_mm: float = Field(248.0, ge=0, le=297, description="Первая строка подписей от верха листа, мм")
    signers_block_x_mm: float = Field(105.0, ge=0, le=210, description="Центр блока подписей по X, мм")
    signers_row_height_mm: float = Field(32.0, ge=10, le=160, description="Высота строки подписанта, мм")
    signers_band_width_mm: float = Field(168.0, ge=25, le=210, description="Ширина полосы подписей, мм")
    signers_font_size: float = Field(10.0, ge=5, le=36, description="Базовый кегль текста подписей (макс. до auto-fit)")
    signers_text_color: str = Field("#1e293b", max_length=16)
    signers_position_color: Optional[str] = Field(None, max_length=16, description="Цвет должности (если None — signers_text_color)")
    signers_name_color: Optional[str] = Field(None, max_length=16, description="Цвет ФИО (если None — signers_text_color)")
    signers_font_weight: str = Field("400", max_length=8, description="400–800 (жирность, при 600+ — полужирный шрифт если есть)")
    signers_font_family: str = Field("DejaVu", max_length=120)
    margin_left_mm: float = Field(12.0, ge=0, le=80)
    margin_right_mm: float = Field(12.0, ge=0, le=80)
    margin_top_mm: float = Field(12.0, ge=0, le=120)
    margin_bottom_mm: float = Field(12.0, ge=0, le=120)


class CertificateTemplateResponse(BaseModel):
    id: int
    name: str
    background_url: Optional[str]
    signers_y_mm: float
    signers_block_x_mm: float
    signers_row_height_mm: float
    signers_band_width_mm: float
    signers_font_size: float
    signers_text_color: str
    signers_position_color: Optional[str]
    signers_name_color: Optional[str]
    signers_font_weight: str
    signers_font_family: str
    margin_left_mm: float
    margin_right_mm: float
    margin_top_mm: float
    margin_bottom_mm: float
    created_at: datetime

    model_config = {"from_attributes": True}


# ====================== ЭЛЕМЕНТЫ ТЕКСТА ======================
class TemplateTextElementCreate(BaseModel):
    client_id: Optional[str] = Field(None, alias="id", max_length=80)
    element_type: str = Field("text", alias="type", max_length=32)
    text: str = ""
    value: Optional[str] = None
    is_variable: bool = False
    x_mm: float
    y_mm: float
    width_mm: Optional[float] = Field(None, alias="width", ge=0, le=400)
    height_mm: Optional[float] = Field(None, alias="height", ge=0, le=400)
    font_size: int = 24
    align: str = "center"
    color: str = Field("#0F172A", max_length=16)
    font_weight: str = Field("400", max_length=8)
    font_family: str = Field("DejaVu", max_length=120)
    italic: bool = False
    underline: bool = False
    line_height: Optional[float] = Field(None, ge=0.5, le=4)
    z_index: Optional[int] = None
    hidden: bool = False
    locked: bool = False
    opacity: Optional[float] = Field(None, ge=0, le=1)
    source_url: Optional[str] = Field(None, max_length=500)
    variable_name: Optional[str] = Field(None, alias="variableName", max_length=120)
    grammar_settings: Optional[Dict[str, Any]] = None
    signer_group_id: Optional[str] = Field(None, alias="signerGroupId", max_length=80)
    anchor: Optional[str] = Field(None, max_length=20)
    max_width_mm: Optional[float] = Field(None, ge=5, le=210)
    max_height_mm: Optional[float] = Field(None, ge=5, le=280)

    @field_validator("client_id", mode="before")
    @classmethod
    def _coerce_client_id(cls, value):
        if value is None or value == "":
            return None
        return str(value)

    model_config = {"populate_by_name": True}


class TemplateTextElementResponse(BaseModel):
    id: str | int = Field(validation_alias="public_id")
    db_id: Optional[int] = Field(None, validation_alias="id")
    client_id: Optional[str] = None
    element_type: str = Field("text", alias="type")
    text: str
    value: Optional[str] = None
    is_variable: bool
    x_mm: float
    y_mm: float
    width_mm: Optional[float] = Field(None, alias="width")
    height_mm: Optional[float] = Field(None, alias="height")
    font_size: int
    align: str
    color: str
    font_weight: str
    font_family: str
    italic: bool = False
    underline: bool = False
    line_height: Optional[float] = None
    z_index: Optional[int] = None
    hidden: bool = False
    locked: bool = False
    opacity: Optional[float] = None
    source_url: Optional[str] = None
    variable_name: Optional[str] = Field(None, alias="variableName")
    grammar_settings: Optional[Dict[str, Any]] = None
    signer_group_id: Optional[str] = Field(None, alias="signerGroupId")
    anchor: Optional[str] = None
    max_width_mm: Optional[float]
    max_height_mm: Optional[float]

    model_config = {"from_attributes": True, "populate_by_name": True}


# ====================== ГЕНЕРАЦИЯ ======================
class CertificateGenerateRequest(BaseModel):
    """Ровно один из template_id / template_name; variables — значения для {Ключ} в шаблоне."""

    template_id: Optional[int] = None
    template_name: Optional[str] = Field(None, max_length=200)
    variables: Dict[str, str] = Field(default_factory=dict)
    recipient_id: Optional[int] = None
    event_name: Optional[str] = Field(
        None,
        max_length=300,
        description="Устарело: лучше передавать в variables['Мероприятие']",
    )

    @model_validator(mode="after")
    def _validate_generate(self):
        has_id = self.template_id is not None
        has_name = bool((self.template_name or "").strip())
        if has_id and has_name:
            raise ValueError("Укажите только template_id или только template_name")
        if not has_id and not has_name:
            raise ValueError("Нужен template_id или template_name")
        if len(self.variables) > 80:
            raise ValueError("В variables не больше 80 ключей")
        for k, v in self.variables.items():
            if len(str(v)) > 800:
                raise ValueError(f"Значение переменной «{k}» слишком длинное (макс. 800 символов)")
        return self


class GeneratedCertificateResponse(BaseModel):
    id: int
    template_id: int
    recipient_id: Optional[int]
    recipient_name: Optional[str] = None
    event_name: Optional[str]
    file_url: str
    generated_by_id: int
    generated_at: datetime

    model_config = {"from_attributes": True}


class TemplateVariablesResponse(BaseModel):
    template_id: int
    variables: List[str]


class ExcelInspectResponse(BaseModel):
    headers: List[str]
    row_count: int
    fio_column: Optional[str]
    preview_rows: List[Dict[str, str]]
    template_variables: List[str]
    matched_columns: List[str]
    missing_columns: List[str]
    warnings: List[str] = Field(default_factory=list)
    processed_preview: List[Dict[str, str]] = Field(default_factory=list)


# ====================== АТОМАРНОЕ ОБНОВЛЕНИЕ ШАБЛОНА ======================
class TemplateTextElementInput(BaseModel):
    """Элемент текста для атомарного обновления шаблона."""
    client_id: Optional[str] = Field(None, alias="id", max_length=80)
    element_type: str = Field("text", alias="type", max_length=32)
    text: str = ""
    value: Optional[str] = None
    is_variable: bool = False
    x_mm: float
    y_mm: float
    width_mm: Optional[float] = Field(None, alias="width", ge=0, le=400)
    height_mm: Optional[float] = Field(None, alias="height", ge=0, le=400)
    font_size: int = 24
    align: str = "center"
    color: str = "#0F172A"
    font_weight: str = "400"
    font_family: str = Field("DejaVu", max_length=120)
    italic: bool = False
    underline: bool = False
    line_height: Optional[float] = Field(None, ge=0.5, le=4)
    z_index: Optional[int] = None
    hidden: bool = False
    locked: bool = False
    opacity: Optional[float] = Field(None, ge=0, le=1)
    source_url: Optional[str] = Field(None, max_length=500)
    variable_name: Optional[str] = Field(None, alias="variableName", max_length=120)
    grammar_settings: Optional[Dict[str, Any]] = None
    signer_group_id: Optional[str] = Field(None, alias="signerGroupId", max_length=80)
    anchor: Optional[str] = Field(None, max_length=20)
    max_width_mm: Optional[float] = Field(None, ge=0, le=300)
    max_height_mm: Optional[float] = Field(None, ge=0, le=400)

    @field_validator("client_id", mode="before")
    @classmethod
    def _coerce_client_id(cls, value):
        if value is None or value == "":
            return None
        return str(value)

    model_config = {"populate_by_name": True}


class TemplateSignerInput(BaseModel):
    """Подписант для атомарного обновления шаблона."""
    order: int = 1
    position: str
    full_name: str
    facsimile_url: Optional[str] = None
    offset_y_mm: float = Field(0.0, ge=-200, le=300)
    facsimile_offset_x_mm: float = Field(0.0, ge=-150, le=150)
    facsimile_offset_y_mm: float = Field(0.0, ge=-150, le=150)
    facsimile_scale: float = Field(1.0, ge=0.1, le=5.0)


class TemplateFullUpdateRequest(BaseModel):
    """
    Атомарное обновление шаблона: метаданные + все элементы + все подписанты.
    Старые элементы и подписанты удаляются и заменяются новыми.
    """
    name: str = Field(..., max_length=200)
    background_url: Optional[str] = None
    signers_y_mm: float = Field(248.0, ge=0, le=400)
    signers_block_x_mm: float = Field(105.0, ge=0, le=300)
    signers_row_height_mm: float = Field(32.0, ge=5, le=300)
    signers_band_width_mm: float = Field(168.0, ge=10, le=400)
    signers_font_size: float = Field(10.0, ge=1, le=72)
    signers_text_color: str = Field("#1e293b", max_length=16)
    signers_position_color: Optional[str] = Field(None, max_length=16)
    signers_name_color: Optional[str] = Field(None, max_length=16)
    signers_font_weight: str = Field("400", max_length=8)
    signers_font_family: str = Field("DejaVu", max_length=120)
    margin_left_mm: float = Field(12.0, ge=0, le=200)
    margin_right_mm: float = Field(12.0, ge=0, le=200)
    margin_top_mm: float = Field(12.0, ge=0, le=200)
    margin_bottom_mm: float = Field(12.0, ge=0, le=200)
    elements: List[TemplateTextElementInput] = Field(default_factory=list)
    signers: List[TemplateSignerInput] = Field(default_factory=list, max_length=3)


class TemplateFullResponse(BaseModel):
    """Ответ на атомарное обновление: шаблон + элементы + подписанты."""
    template: CertificateTemplateResponse
    elements: List[TemplateTextElementResponse]
    signers: List[TemplateSignerResponse]


# ====================== РУЧНАЯ ВЫДАЧА ======================
class ManualCertificateRequest(BaseModel):
    """
    Ручная выдача одного сертификата: все переменные задаются вручную.
    Обязательные быстрые поля (ФИО, Мероприятие, Дата) + произвольные доп. переменные.
    """
    template_id: Optional[int] = None
    template_name: Optional[str] = Field(None, max_length=200)

    # Быстрые поля (удобство UX)
    fio: str = Field(..., min_length=1, max_length=300, description="ФИО получателя")
    event_name: str = Field(..., min_length=1, max_length=300, description="Название мероприятия")
    date: Optional[str] = Field(None, max_length=100, description="Дата (необязательно)")

    # Произвольные дополнительные переменные {Ключ: Значение}
    extra_variables: Dict[str, str] = Field(
        default_factory=dict,
        description="Дополнительные переменные для подстановки в шаблон",
    )

    @model_validator(mode="after")
    def _validate_manual(self):
        has_id = self.template_id is not None
        has_name = bool((self.template_name or "").strip())
        if has_id and has_name:
            raise ValueError("Укажите только template_id или только template_name")
        if not has_id and not has_name:
            raise ValueError("Нужен template_id или template_name")
        if len(self.extra_variables) > 50:
            raise ValueError("Не более 50 дополнительных переменных")
        for k, v in self.extra_variables.items():
            if len(str(k)) > 100:
                raise ValueError(f"Имя переменной слишком длинное: «{k[:30]}…»")
            if len(str(v)) > 800:
                raise ValueError(f"Значение переменной «{k}» слишком длинное (макс. 800 символов)")
        return self


# ====================== ПОДПИСАНТЫ ======================
class TemplateSignerCreate(BaseModel):
    order: int = 1
    position: str
    full_name: str
    facsimile_url: Optional[str] = None
    offset_y_mm: float = Field(0.0, ge=-120, le=160, description="Доп. сдвиг строки вниз, мм")
    facsimile_offset_x_mm: float = Field(0.0, ge=-80, le=80, description="Сдвиг факсимиле вправо, мм")
    facsimile_offset_y_mm: float = Field(0.0, ge=-80, le=80, description="Сдвиг факсимиле вниз по листу, мм")
    facsimile_scale: float = Field(1.0, ge=0.2, le=3.0, description="Множитель размера вписанного изображения")


class TemplateSignerResponse(BaseModel):
    id: int
    template_id: int
    order: int
    position: str
    full_name: str
    facsimile_url: Optional[str]
    offset_y_mm: float
    facsimile_offset_x_mm: float
    facsimile_offset_y_mm: float
    facsimile_scale: float
    created_at: datetime

    model_config = {"from_attributes": True}
