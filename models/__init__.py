from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import relationship, validates
from sqlalchemy.sql import func

from database import Base
from utils.html_sanitizer import sanitize_article_blocks, sanitize_article_body
from models.tpmpk import (
    TPMPKAppointment,
    TPMPKAuditLog,
    TPMPKScheduleTemplate,
    TPMPKSlotLock,
    TPMPKUser,
    TPMPKWorkingDay,
)


def _user_display_name(user):
    if user is None:
        return None

    full_name = getattr(user, "full_name", None) or getattr(user, "fullName", None)
    if full_name:
        return full_name

    fio = " ".join(
        part for part in [
            getattr(user, "last_name", None) or getattr(user, "lastName", None),
            getattr(user, "first_name", None) or getattr(user, "firstName", None),
            getattr(user, "middle_name", None) or getattr(user, "middleName", None),
        ]
        if part
    )
    if fio:
        return fio

    return "Редакция ИМЦРО"


class EmailSendThrottle(Base):
    """Когда последний раз отправляли письмо на адрес (для ограничения «не чаще раза в N секунд»)."""
    __tablename__ = "email_send_throttle"

    email = Column(String(320), primary_key=True)
    purpose = Column(String(32), primary_key=True)  # verify | reset
    last_sent_at = Column(DateTime(timezone=True), nullable=False)


class UserRole(Base):
    __tablename__ = "user_role"
    id = Column(Integer, primary_key=True, index=True)
    role_name = Column(String(50), unique=True, nullable=False)
    can_access_internal_docs = Column(Boolean, nullable=False, default=False, server_default=text("FALSE"))
    permissions = Column(JSON, nullable=False, default=dict)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    last_name = Column(String(100), nullable=True)
    first_name = Column(String(100), nullable=True)
    middle_name = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    email_verified = Column(Boolean, default=False, nullable=False)
    verification_email_sent_at = Column(DateTime(timezone=True), nullable=True)
    # Растёт при каждой смене/сбросе пароля; старые ссылки сброса и токены с другим номером не действуют
    token_version = Column(Integer, nullable=False, default=0, server_default=text("0"))
    role_id = Column(Integer, ForeignKey("user_role.id"), nullable=True)
    allowed_methodika_subjects = Column(JSON, nullable=False, default=list)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    role = relationship("UserRole")

    @property
    def can_access_internal_docs(self) -> bool:
        return bool(getattr(self.role, "can_access_internal_docs", False))


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("audit_log_created_idx", "created_at"),
        Index("audit_log_user_idx", "user_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    user_name = Column(String(255), nullable=True)
    user_email = Column(String(255), nullable=True)
    action = Column(String(120), nullable=False)
    entity_type = Column(String(80), nullable=False)
    entity_id = Column(Integer, nullable=True)
    details = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    user = relationship("User")


class PortalSettings(Base):
    __tablename__ = "portal_settings"

    id = Column(Integer, primary_key=True)
    portal_name = Column(String(200), nullable=False, default="МКУ ИМЦРО")
    contact_email = Column(String(255), nullable=True)
    contact_phone = Column(String(100), nullable=True)
    contact_address = Column(String(500), nullable=True)
    footer_text = Column(String(500), nullable=True)
    updated_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    updated_by = relationship("User", foreign_keys=[updated_by_id])


class SiteContactInfo(Base):
    __tablename__ = "site_contact_info"
    __table_args__ = (UniqueConstraint("path", name="site_contact_info_path_unique"),)

    id = Column(Integer, primary_key=True, index=True)
    path = Column(String(300), nullable=False, index=True)
    title = Column(String(200), nullable=False, default="Контактная информация")
    description = Column(String(1000), nullable=True)
    contacts = Column(JSON, nullable=False, default=list)
    updated_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    updated_by = relationship("User", foreign_keys=[updated_by_id])


class AssistantChatSession(Base):
    __tablename__ = "assistant_chat_session"
    __table_args__ = (
        Index("assistant_chat_session_user_idx", "user_id"),
        Index("assistant_chat_session_updated_idx", "updated_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    session_key = Column(String(255), unique=True, nullable=False, index=True)
    session_id = Column(String(120), nullable=False)
    access_scope = Column(String(20), nullable=False)
    user_role = Column(String(100), nullable=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    user_email = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    user = relationship("User")
    messages = relationship(
        "AssistantChatMessage",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="AssistantChatMessage.id",
    )


class AssistantChatMessage(Base):
    __tablename__ = "assistant_chat_message"
    __table_args__ = (
        Index("assistant_chat_message_session_idx", "assistant_session_id", "id"),
        Index("assistant_chat_message_turn_idx", "turn_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    assistant_session_id = Column(
        Integer,
        ForeignKey("assistant_chat_session.id", ondelete="CASCADE"),
        nullable=False,
    )
    turn_id = Column(String(64), nullable=False)
    role = Column(String(20), nullable=False)
    content = Column(Text, nullable=False)
    message_metadata = Column("metadata", JSONB().with_variant(JSON, "sqlite"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    session = relationship("AssistantChatSession", back_populates="messages")


class AssistantRuntimeSettings(Base):
    __tablename__ = "assistant_runtime_settings"

    id = Column(Integer, primary_key=True)
    update_interval_hours = Column(Float, nullable=False)
    gigachat_model = Column(String(64), nullable=False)
    question_max_length = Column(Integer, nullable=False)
    session_ttl_seconds = Column(Integer, nullable=False)
    history_max_messages = Column(Integer, nullable=False)
    rate_limit_window_seconds = Column(Integer, nullable=False)
    rate_limit_max_requests = Column(Integer, nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class CertificateTemplate(Base):
    __tablename__ = "certificate_templates"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    background_url = Column(String(500), nullable=True)
    signers_y_mm = Column(Float, default=248.0)
    signers_block_x_mm = Column(Float, default=105.0)
    signers_row_height_mm = Column(Float, default=32.0)
    signers_band_width_mm = Column(Float, default=168.0)
    signers_font_size = Column(Float, default=10.0)
    signers_text_color = Column(String(16), default="#1e293b")
    signers_position_color = Column(String(16), nullable=True)
    signers_name_color = Column(String(16), nullable=True)
    signers_font_weight = Column(String(8), default="400")
    signers_font_family = Column(String(120), default="DejaVu")
    margin_left_mm = Column(Float, default=12.0)
    margin_right_mm = Column(Float, default=12.0)
    margin_top_mm = Column(Float, default=12.0)
    margin_bottom_mm = Column(Float, default=12.0)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class TemplateTextElement(Base):
    __tablename__ = "template_text_elements"
    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, ForeignKey("certificate_templates.id"), nullable=False)
    client_id = Column(String(80), nullable=True)
    element_type = Column(String(32), default="text", nullable=False)
    text = Column(String(1000), nullable=False)
    value = Column(String(1000), nullable=True)
    is_variable = Column(Boolean, default=False)
    x_mm = Column(Float, nullable=False)
    y_mm = Column(Float, nullable=False)
    width_mm = Column(Float, nullable=True)
    height_mm = Column(Float, nullable=True)
    font_size = Column(Integer, default=24)
    align = Column(String(10), default="center")
    color = Column(String(16), default="#0F172A")
    font_weight = Column(String(8), default="400")
    font_family = Column(String(120), default="DejaVu")
    italic = Column(Boolean, default=False)
    underline = Column(Boolean, default=False)
    line_height = Column(Float, nullable=True)
    z_index = Column(Integer, nullable=True)
    hidden = Column(Boolean, default=False)
    locked = Column(Boolean, default=False)
    opacity = Column(Float, nullable=True)
    source_url = Column(String(500), nullable=True)
    variable_name = Column(String(120), nullable=True)
    grammar_settings = Column(JSON, nullable=True)
    signer_group_id = Column(String(80), nullable=True)
    anchor = Column(String(20), nullable=True)
    max_width_mm = Column(Float, nullable=True)
    max_height_mm = Column(Float, nullable=True)

    @property
    def public_id(self):
        return self.client_id or self.id


class GeneratedCertificate(Base):
    __tablename__ = "generated_certificates"
    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, ForeignKey("certificate_templates.id"), nullable=False)
    recipient_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    recipient_name = Column(Text, nullable=True)
    event_name = Column(String(300), nullable=True)
    file_url = Column(String(500), nullable=False)
    generated_by_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    generated_at = Column(DateTime(timezone=True), server_default=func.now())


class TemplateSigner(Base):
    __tablename__ = "template_signers"
    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, ForeignKey("certificate_templates.id"), nullable=False)
    order = Column(Integer, default=1)
    position = Column(String(100), nullable=False)
    full_name = Column(String(200), nullable=False)
    facsimile_url = Column(String(500), nullable=True)
    offset_y_mm = Column(Float, default=0.0)
    facsimile_offset_x_mm = Column(Float, default=0.0)
    facsimile_offset_y_mm = Column(Float, default=0.0)
    facsimile_scale = Column(Float, default=1.0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class Appointment(Base):
    __tablename__ = "appointments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    user_email = Column(String, nullable=True)
    full_name = Column(String(200), nullable=False)
    appointment_date = Column(String(10), nullable=False)
    appointment_time = Column(String(5), nullable=False)
    comment = Column(String(500), nullable=True)
    status = Column(String(20), nullable=False, default="new", server_default=text("'new'"))
    source = Column(String(20), nullable=False, default="site", server_default=text("'site'"))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    user = relationship("User")


class ArticleStatus(Base):
    __tablename__ = "article_status"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(50), unique=True, nullable=False)


class Category(Base):
    __tablename__ = "category"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    slug = Column(String(200), nullable=False)


class Tag(Base):
    __tablename__ = "tag"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False)
    slug = Column(String(200), nullable=False)


class Article(Base):
    __tablename__ = "article"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'published', 'archive')",
            name="article_status_chk",
        ),
        CheckConstraint(
            "publishing_scope IN ('imcro_only', 'dom_uchitelya_only', 'both')",
            name="article_publishing_scope_chk",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(500), nullable=False)
    slug = Column(String(500), nullable=False)
    content = Column(Text, nullable=True)
    status_id = Column(Integer, ForeignKey("article_status.id"), nullable=True)
    status = Column(String(20), nullable=False, default="draft", index=True)
    excerpt = Column(String(800), nullable=True)
    image = Column(String(500), nullable=True)
    lead = Column(String(800), nullable=True)
    body = Column(Text, nullable=False, default="")
    cover_image_url = Column(String(500), nullable=True)
    is_pinned = Column(Boolean, nullable=False, default=False, index=True)
    duplicate_to_main = Column(Boolean, nullable=False, default=False, index=True)
    duplicate_to_events = Column(Boolean, nullable=False, default=False, index=True)
    blocks = Column(JSON, nullable=False, default=list)
    attachments = Column(JSON, nullable=False, default=list)
    categories = Column(JSON, nullable=False, default=list)
    tags = Column(JSON, nullable=False, default=list)
    sections = Column(JSON, nullable=False, default=list)
    publishing_scope = Column(String(20), nullable=False, default="both", index=True)
    methodika_subject = Column(String(120), nullable=True, index=True)
    dom_uchitelya_section = Column(String(120), nullable=True, index=True)
    noko_section = Column(String(120), nullable=True, index=True)
    hub_kind = Column(String(64), nullable=True, index=True)
    hub_path = Column(String(160), nullable=True, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    published_at = Column(DateTime(timezone=True), nullable=True)

    author = relationship("User", foreign_keys=[author_id])

    # Любое сохранение статьи (из любого роутера) проходит через очистку HTML — защита от XSS.
    @validates("body")
    def _sanitize_body(self, _key, value):
        return sanitize_article_body(value)

    @validates("blocks")
    def _sanitize_blocks(self, _key, value):
        return sanitize_article_blocks(value)

    @property
    def author_name(self):
        return _user_display_name(self.author)

    @property
    def author_full_name(self):
        return _user_display_name(self.author)

    @property
    def author_last_name(self):
        return getattr(self.author, "last_name", None) if self.author is not None else None

    @property
    def author_first_name(self):
        return getattr(self.author, "first_name", None) if self.author is not None else None

    @property
    def author_middle_name(self):
        return getattr(self.author, "middle_name", None) if self.author is not None else None

    @property
    def author_key(self):
        return f"id-{self.author_id}" if self.author_id else None


class Practice(Base):
    __tablename__ = "practice"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'draft', 'published', 'archive')",
            name="practice_status_chk",
        ),
        CheckConstraint(
            "(latitude IS NULL AND longitude IS NULL) OR (latitude IS NOT NULL AND longitude IS NOT NULL)",
            name="practice_location_pair_chk",
        ),
        Index("practice_status_idx", "status"),
        Index("practice_topic_idx", "topic"),
        Index("practice_level_idx", "level"),
    )

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(300), nullable=False)
    slug = Column(String(180), nullable=False, unique=True, index=True)
    summary = Column(String(1200), nullable=False, default="")
    description = Column(Text, nullable=False, default="")
    topic = Column(String(200), nullable=False, index=True)
    level = Column(String(40), nullable=False, default="Начальный", index=True)
    practice_type = Column(String(40), nullable=True)
    implementation_level = Column(String(40), nullable=True)
    application_data = Column(JSON, nullable=False, default=dict)
    organization = Column(String(300), nullable=False)
    municipality = Column(String(200), nullable=True)
    latitude = Column(Float, nullable=True)
    longitude = Column(Float, nullable=True)
    author_name = Column(String(200), nullable=False)
    author_email = Column(String(255), nullable=True)
    target_audience = Column(String(500), nullable=True)
    implementation_period = Column(String(200), nullable=True)
    results = Column(Text, nullable=True)
    materials = Column(JSON, nullable=False, default=list)
    cover_image_url = Column(String(500), nullable=True)
    status = Column(String(20), nullable=False, default="draft", index=True)
    created_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    published_at = Column(DateTime(timezone=True), nullable=True)

    created_by = relationship("User", foreign_keys=[created_by_id])
    conclusions = relationship("PracticeConclusion", back_populates="practice", cascade="all, delete-orphan")


class PracticeConclusion(Base):
    __tablename__ = "practice_conclusion"
    __table_args__ = (
        UniqueConstraint("practice_id", "expert_user_id", name="practice_conclusion_expert_unique"),
        Index("practice_conclusion_practice_idx", "practice_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    practice_id = Column(Integer, ForeignKey("practice.id", ondelete="CASCADE"), nullable=False)
    expert_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    expert_name = Column(String(300), nullable=False)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    practice = relationship("Practice", back_populates="conclusions")
    expert_user = relationship("User")


class ArticleCategory(Base):
    __tablename__ = "article_category"
    article_id = Column(Integer, ForeignKey("article.id"), primary_key=True)
    category_id = Column(Integer, ForeignKey("category.id"), primary_key=True)


class ArticleTag(Base):
    __tablename__ = "article_tag"
    article_id = Column(Integer, ForeignKey("article.id"), primary_key=True)
    tag_id = Column(Integer, ForeignKey("tag.id"), primary_key=True)


__all__ = [
    "Appointment",
    "AuditLog",
    "Article",
    "ArticleCategory",
    "ArticleStatus",
    "ArticleTag",
    "AssistantChatMessage",
    "AssistantChatSession",
    "AssistantRuntimeSettings",
    "Category",
    "CertificateTemplate",
    "GeneratedCertificate",
    "PortalSettings",
    "SiteContactInfo",
    "Practice",
    "PracticeConclusion",
    "Tag",
    "TemplateSigner",
    "TemplateTextElement",
    "TPMPKAppointment",
    "TPMPKAuditLog",
    "TPMPKScheduleTemplate",
    "TPMPKSlotLock",
    "TPMPKUser",
    "TPMPKWorkingDay",
    "User",
    "UserRole",
]
