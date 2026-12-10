from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session
from typing import List, Optional
from io import BytesIO
import os
import zipfile
import re
import uuid
from datetime import datetime
from urllib.parse import quote
from database import get_db
from audit import record_audit
from models import (
    CertificateTemplate, TemplateTextElement, GeneratedCertificate,
    TemplateSigner, User
)
from schemas import (
    CertificateTemplateCreate, CertificateTemplateResponse,
    TemplateTextElementCreate, TemplateTextElementResponse,
    CertificateGenerateRequest, GeneratedCertificateResponse,
    TemplateSignerCreate, TemplateSignerResponse,
    ManualCertificateRequest,
    TemplateFullUpdateRequest, TemplateFullResponse,
    TemplateVariablesResponse, ExcelInspectResponse,
)
from utils.pdf_generator import generate_certificate_pdf
from utils.excel_batch import (
    read_fio_list_from_excel,
    read_rows_from_excel,
    assign_unique_pdf_names,
    sanitize_zip_entry_basename,
)
from utils.certificate_text import extract_placeholders, merge_legacy_variables
from utils.name_declension import prepare_certificate_variables, prepare_certificate_variables_with_warnings
from reportlab.lib.utils import ImageReader
from PIL import Image, UnidentifiedImageError
from permissions import require_certificate_manager_user

router = APIRouter(
    prefix="/certificates",
    tags=["certificates"],
    dependencies=[Depends(require_certificate_manager_user)],
)

# Пакетная генерация: размер файла и число строк
_MAX_BATCH_EXCEL_BYTES = 15 * 1024 * 1024  # 15 МБ
_MAX_BATCH_ROWS = 500


def _default_archive_name() -> str:
    return f"certificates_{datetime.now().strftime('%y%m%d_%H%M')}"


def _build_archive_filename(archive_name: Optional[str]) -> str:
    raw_name = (archive_name or "").strip()
    if not raw_name:
        return f"{_default_archive_name()}.zip"
    base = sanitize_zip_entry_basename(raw_name, max_len=120)
    if not base.lower().endswith(".zip"):
        base = f"{base}.zip"
    return base


def _attachment_content_disposition(filename: str, ascii_fallback: str = "certificates.zip") -> str:
    encoded_filename = quote(filename, safe="")
    return (
        f'attachment; filename="{ascii_fallback}"; '
        f"filename*=UTF-8''{encoded_filename}"
    )


def _validate_template_selector(
    template_id: Optional[int], template_name: Optional[str]
) -> None:
    has_id = template_id is not None
    name_clean = (template_name or "").strip()
    has_name = bool(name_clean)
    if has_id and has_name:
        raise HTTPException(
            status_code=400,
            detail="Укажите только template_id или только template_name, не оба сразу",
        )
    if not has_id and not has_name:
        raise HTTPException(
            status_code=400,
            detail="Нужно указать template_id или template_name",
        )


def _get_template_by_selector(
    db: Session, template_id: Optional[int], template_name: Optional[str]
) -> CertificateTemplate:
    if template_id is not None:
        template = db.query(CertificateTemplate).filter_by(id=template_id).first()
        if not template:
            raise HTTPException(status_code=404, detail="Шаблон не найден")
        return template
    name_clean = (template_name or "").strip()
    template = (
        db.query(CertificateTemplate).filter(CertificateTemplate.name == name_clean).first()
    )
    if not template:
        raise HTTPException(
            status_code=404,
            detail=f'Шаблон с именем «{name_clean}» не найден',
        )
    return template


def _is_likely_xlsx(content: bytes) -> bool:
    # .xlsx — это ZIP; старый .xls начинается с D0 CF 11 E0
    return len(content) >= 4 and content[:2] == b"PK"


def _template_variables_from_elements(elements: List[TemplateTextElement]) -> List[str]:
    variables: List[str] = []
    seen: set[str] = set()
    for el in elements:
        for key in extract_placeholders(el.text or ""):
            normalized = "".join(str(key).strip().lower().split())
            if normalized and normalized not in seen:
                seen.add(normalized)
                variables.append(key)
    return variables


def _normalized_key(value: str) -> str:
    return "".join(str(value).strip().lower().split())


def _safe_upload_name(filename: str) -> str:
    base = os.path.basename(filename or "")
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", base).strip("._")
    return safe or "upload"


# Картинки для грамот: только эти форматы. SVG и HTML запрещены — браузер
# выполняет скрипты внутри них, а файлы отдаются с домена сайта.
_ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
_IMAGE_FORMAT_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
_MAX_IMAGE_UPLOAD_BYTES = 8 * 1024 * 1024  # 8 МБ
_IMAGE_UPLOAD_ERROR = "Можно загрузить только изображение JPG, PNG или WebP"


async def _save_uploaded_image(file: UploadFile, upload_dir: str) -> str:
    """Проверяет, что файл — настоящая картинка, и сохраняет под случайным именем.

    Заголовку Content-Type и имени файла не доверяем: их задаёт клиент.
    Возвращает имя сохранённого файла.
    """
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in _ALLOWED_IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail=_IMAGE_UPLOAD_ERROR)

    content = await file.read()
    if len(content) > _MAX_IMAGE_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Файл слишком большой")

    try:
        with Image.open(BytesIO(content)) as image:
            image_format = image.format
            image.verify()  # проверяет структуру файла, не загружая его целиком
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise HTTPException(status_code=400, detail=_IMAGE_UPLOAD_ERROR) from None

    real_ext = _IMAGE_FORMAT_EXTENSIONS.get(image_format)
    if real_ext is None:
        raise HTTPException(status_code=400, detail=_IMAGE_UPLOAD_ERROR)

    os.makedirs(upload_dir, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{real_ext}"
    with open(os.path.join(upload_dir, filename), "wb") as buffer:
        buffer.write(content)
    return filename


def _font_family_from_filename(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(filename or ""))[0]
    stem = re.sub(r"^\d{8}_\d{6}_", "", stem)
    family = re.sub(r"[_-]+", " ", stem).strip()
    return family or "Custom font"


def _element_sort_key(el: TemplateTextElement) -> tuple[int, float, int]:
    z_value = getattr(el, "z_index", None)
    if z_value is None:
        z_value = int((getattr(el, "id", 0) or 0) * 10)
    return int(z_value), float(getattr(el, "y_mm", 0) or 0), int(getattr(el, "id", 0) or 0)


def _ordered_elements(elements: List[TemplateTextElement]) -> List[TemplateTextElement]:
    return sorted(elements, key=_element_sort_key)


def _element_from_input(template_id: int, el) -> TemplateTextElement:
    element_type = (el.element_type or "text").strip().lower() or "text"
    width_mm = el.width_mm if el.width_mm is not None else el.max_width_mm
    height_mm = el.height_mm if el.height_mm is not None else el.max_height_mm
    max_width_mm = el.max_width_mm if el.max_width_mm is not None else (width_mm if element_type in {"text", "variable"} else None)
    max_height_mm = el.max_height_mm if el.max_height_mm is not None else (height_mm if element_type in {"text", "variable"} else None)
    text = el.text if el.text is not None else ""
    return TemplateTextElement(
        template_id=template_id,
        client_id=el.client_id,
        element_type=element_type,
        text=text,
        value=el.value,
        is_variable=bool(el.is_variable),
        x_mm=el.x_mm,
        y_mm=el.y_mm,
        width_mm=width_mm,
        height_mm=height_mm,
        font_size=el.font_size,
        align=el.align,
        color=el.color,
        font_weight=el.font_weight,
        font_family=el.font_family,
        italic=bool(el.italic),
        underline=bool(el.underline),
        line_height=el.line_height,
        z_index=el.z_index,
        hidden=bool(el.hidden),
        locked=bool(el.locked),
        opacity=el.opacity,
        source_url=el.source_url,
        variable_name=el.variable_name,
        grammar_settings=el.grammar_settings,
        signer_group_id=el.signer_group_id,
        anchor=el.anchor,
        max_width_mm=max_width_mm,
        max_height_mm=max_height_mm,
    )


def _template_required_columns(elements: List[TemplateTextElement]) -> List[str]:
    return _template_variables_from_elements(elements)


def _excel_column_matches(headers: List[str], variables: List[str]) -> tuple[List[str], List[str]]:
    header_map = {_normalized_key(header): header for header in headers}
    matched_columns = [
        header_map[_normalized_key(variable)]
        for variable in variables
        if _normalized_key(variable) in header_map
    ]
    missing_columns = [
        variable
        for variable in variables
        if _normalized_key(variable) not in header_map
    ]
    return matched_columns, missing_columns


# ====================== ЗАГРУЗКА ФАЙЛОВ ======================
@router.post("/upload-background")
async def upload_background(file: UploadFile = File(...)):
    filename = await _save_uploaded_image(file, "static/certificates/backgrounds")
    return {"background_url": f"/static/certificates/backgrounds/{filename}"}


@router.post("/upload-facsimile")
async def upload_facsimile(file: UploadFile = File(...)):
    filename = await _save_uploaded_image(file, "static/certificates/facsimiles")
    return {"facsimile_url": f"/static/certificates/facsimiles/{filename}"}


@router.post("/upload-image")
async def upload_certificate_image(file: UploadFile = File(...)):
    filename = await _save_uploaded_image(file, "static/certificates/images")
    return {"image_url": f"/static/certificates/images/{filename}", "source_url": f"/static/certificates/images/{filename}"}


@router.post("/upload-font")
async def upload_font(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    allowed_types = {
        "font/ttf",
        "font/otf",
        "application/x-font-ttf",
        "application/x-font-otf",
        "application/octet-stream",
    }
    if ext not in {".ttf", ".otf"} or file.content_type not in allowed_types:
        raise HTTPException(status_code=400, detail="Только файлы шрифтов .ttf или .otf")

    upload_dir = "static/fonts/custom"
    os.makedirs(upload_dir, exist_ok=True)
    filename = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{_safe_upload_name(file.filename)}"
    file_path = os.path.join(upload_dir, filename)

    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Файл слишком большой")
    with open(file_path, "wb") as buffer:
        buffer.write(content)

    return {
        "font_family": _font_family_from_filename(file.filename),
        "font_url": f"/static/fonts/custom/{filename}",
    }


@router.get("/fonts")
def get_fonts():
    fonts = [
        {"font_family": "DejaVu", "font_url": "/static/fonts/DejaVuSans.ttf"},
        {"font_family": "Roboto", "font_url": None},
        {"font_family": "Montserrat", "font_url": None},
        {"font_family": "Open Sans", "font_url": None},
        {"font_family": "Playfair Display", "font_url": None},
        {"font_family": "Oswald", "font_url": None},
    ]
    upload_dir = "static/fonts/custom"
    if os.path.isdir(upload_dir):
        for filename in sorted(os.listdir(upload_dir)):
            if os.path.splitext(filename)[1].lower() in {".ttf", ".otf"}:
                fonts.append({
                    "font_family": _font_family_from_filename(filename),
                    "font_url": f"/static/fonts/custom/{filename}",
                })
    return {"fonts": fonts}


# ====================== ШАБЛОНЫ ======================
@router.post("/templates", response_model=CertificateTemplateResponse)
def create_template(
    data: CertificateTemplateCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_certificate_manager_user),
):
    template = CertificateTemplate(**data.model_dump(), created_by_id=current_user.id)
    db.add(template)
    db.commit()
    db.refresh(template)
    record_audit(db, current_user, action="Создание шаблона грамоты", entity_type="certificate_template", entity_id=template.id, details={"name": template.name})
    db.commit()
    return template


@router.get("/templates", response_model=List[CertificateTemplateResponse])
def get_templates(db: Session = Depends(get_db)):
    return db.query(CertificateTemplate).all()


@router.delete("/templates/{template_id}")
def delete_template(
    template_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_certificate_manager_user),
):
    template = db.query(CertificateTemplate).filter_by(id=template_id).first()
    if not template:
        raise HTTPException(status_code=404, detail="Шаблон не найден")

    linked_count = db.query(GeneratedCertificate).filter_by(template_id=template_id).count()
    if linked_count > 0:
        raise HTTPException(
            status_code=409,
            detail="Нельзя удалить шаблон: по нему уже созданы сертификаты",
        )

    deleted_name = template.name
    db.query(TemplateTextElement).filter_by(template_id=template_id).delete()
    db.query(TemplateSigner).filter_by(template_id=template_id).delete()
    db.delete(template)
    db.commit()
    record_audit(db, current_user, action="Удаление шаблона грамоты", entity_type="certificate_template", entity_id=template_id, details={"name": deleted_name})
    db.commit()
    return {"ok": True, "message": "Шаблон удалён"}


@router.post("/templates/full", response_model=TemplateFullResponse)
def create_template_full(
    data: TemplateFullUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_certificate_manager_user),
):
    """
    Атомарное создание шаблона: метаданные + элементы + подписанты.
    Используется конструктором, чтобы новый шаблон не сохранялся частично.
    """
    try:
        template = CertificateTemplate(
            name=data.name,
            background_url=data.background_url,
            signers_y_mm=data.signers_y_mm,
            signers_block_x_mm=data.signers_block_x_mm,
            signers_row_height_mm=data.signers_row_height_mm,
            signers_band_width_mm=data.signers_band_width_mm,
            signers_font_size=data.signers_font_size,
            signers_text_color=data.signers_text_color,
            signers_position_color=data.signers_position_color,
            signers_name_color=data.signers_name_color,
            signers_font_weight=data.signers_font_weight,
            signers_font_family=data.signers_font_family,
            margin_left_mm=data.margin_left_mm,
            margin_right_mm=data.margin_right_mm,
            margin_top_mm=data.margin_top_mm,
            margin_bottom_mm=data.margin_bottom_mm,
            created_by_id=current_user.id,
        )
        db.add(template)
        db.flush()

        new_elements = []
        for el in data.elements:
            obj = _element_from_input(template.id, el)
            db.add(obj)
            new_elements.append(obj)

        new_signers = []
        for i, s in enumerate(data.signers[:3]):
            obj = TemplateSigner(
                template_id=template.id,
                order=s.order if s.order else i + 1,
                position=s.position,
                full_name=s.full_name,
                facsimile_url=s.facsimile_url,
                offset_y_mm=s.offset_y_mm,
                facsimile_offset_x_mm=s.facsimile_offset_x_mm,
                facsimile_offset_y_mm=s.facsimile_offset_y_mm,
                facsimile_scale=s.facsimile_scale,
            )
            db.add(obj)
            new_signers.append(obj)

        db.commit()
        db.refresh(template)
        for el in new_elements:
            db.refresh(el)
        for s in new_signers:
            db.refresh(s)

        record_audit(db, current_user, action="Создание шаблона грамоты", entity_type="certificate_template", entity_id=template.id, details={"name": template.name})
        db.commit()

        return {"template": template, "elements": _ordered_elements(new_elements), "signers": new_signers}

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Ошибка создания шаблона: {str(e)}",
        ) from e


@router.get("/templates/{template_id}/full", response_model=TemplateFullResponse)
def get_template_full(template_id: int, db: Session = Depends(get_db)):
    """
    Загружает шаблон целиком: метаданные + все элементы + все подписанты.
    Используется для загрузки шаблона в конструктор для редактирования.
    """
    template = db.query(CertificateTemplate).filter_by(id=template_id).first()
    if not template:
        raise HTTPException(status_code=404, detail="Шаблон не найден")

    elements = (
        db.query(TemplateTextElement)
        .filter_by(template_id=template_id)
        .all()
    )
    signers = (
        db.query(TemplateSigner)
        .filter_by(template_id=template_id)
        .order_by(TemplateSigner.order)
        .all()
    )
    return {"template": template, "elements": _ordered_elements(elements), "signers": signers}


@router.get("/templates/{template_id}/variables", response_model=TemplateVariablesResponse)
def get_template_variables(template_id: int, db: Session = Depends(get_db)):
    template = db.query(CertificateTemplate).filter_by(id=template_id).first()
    if not template:
        raise HTTPException(status_code=404, detail="Шаблон не найден")

    elements = (
        db.query(TemplateTextElement)
        .filter_by(template_id=template_id)
        .all()
    )
    elements = _ordered_elements(elements)
    return {"template_id": template_id, "variables": _template_variables_from_elements(elements)}


@router.post("/excel/inspect", response_model=ExcelInspectResponse)
async def inspect_excel_variables(
    file: UploadFile = File(..., description="Excel .xlsx с динамическими переменными"),
    template_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
):
    if file.filename and not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(
            status_code=400,
            detail="Ожидается файл Excel в формате .xlsx (или .xlsm)",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Пустой файл")
    if len(raw) > _MAX_BATCH_EXCEL_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Файл слишком большой (максимум {_MAX_BATCH_EXCEL_BYTES // (1024 * 1024)} МБ)",
        )
    if not _is_likely_xlsx(raw):
        raise HTTPException(
            status_code=400,
            detail="Файл не похож на корректный .xlsx. Сохраните таблицу в формате Excel Workbook (.xlsx).",
        )

    try:
        excel = read_rows_from_excel(raw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    template_variables: List[str] = []
    if template_id is not None:
        template = db.query(CertificateTemplate).filter_by(id=template_id).first()
        if not template:
            raise HTTPException(status_code=404, detail="Шаблон не найден")
        elements = (
            db.query(TemplateTextElement)
            .filter_by(template_id=template_id)
            .all()
        )
        elements = _ordered_elements(elements)
        template_variables = _template_variables_from_elements(elements)

    matched_columns, missing_columns = _excel_column_matches(excel.headers, template_variables)
    processed_preview: List[dict[str, str]] = []
    warnings: List[str] = []
    if template_id is not None:
        for index, row in enumerate(excel.rows[:5], start=1):
            processed, row_warnings = prepare_certificate_variables_with_warnings(elements, row)
            processed_preview.append(processed)
            warnings.extend(f"Строка {index}: {warning}" for warning in row_warnings)

    return {
        "headers": excel.headers,
        "row_count": excel.row_count,
        "fio_column": excel.fio_column,
        "preview_rows": excel.rows[:5],
        "template_variables": template_variables,
        "matched_columns": matched_columns,
        "missing_columns": missing_columns,
        "warnings": warnings,
        "processed_preview": processed_preview,
    }


@router.put("/templates/{template_id}/full", response_model=TemplateFullResponse)
def update_template_full(
    template_id: int,
    data: TemplateFullUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_certificate_manager_user),
):
    """
    Атомарное обновление шаблона: метаданные + элементы + подписанты.
    Старые элементы и подписанты удаляются и заменяются новыми.
    Операция выполняется в одной транзакции — нет риска рассинхронизации.
    """
    template = db.query(CertificateTemplate).filter_by(id=template_id).first()
    if not template:
        raise HTTPException(status_code=404, detail="Шаблон не найден")

    try:
        # 1. Обновляем метаданные шаблона
        template.name = data.name
        template.background_url = data.background_url
        template.signers_y_mm = data.signers_y_mm
        template.signers_block_x_mm = data.signers_block_x_mm
        template.signers_row_height_mm = data.signers_row_height_mm
        template.signers_band_width_mm = data.signers_band_width_mm
        template.signers_font_size = data.signers_font_size
        template.signers_text_color = data.signers_text_color
        template.signers_position_color = data.signers_position_color
        template.signers_name_color = data.signers_name_color
        template.signers_font_weight = data.signers_font_weight
        template.signers_font_family = data.signers_font_family
        template.margin_left_mm = data.margin_left_mm
        template.margin_right_mm = data.margin_right_mm
        template.margin_top_mm = data.margin_top_mm
        template.margin_bottom_mm = data.margin_bottom_mm

        # 2. Удаляем старые элементы и подписантов
        db.query(TemplateTextElement).filter_by(template_id=template_id).delete()
        db.query(TemplateSigner).filter_by(template_id=template_id).delete()

        # 3. Создаём новые элементы
        new_elements = []
        for el in data.elements:
            obj = _element_from_input(template_id, el)
            db.add(obj)
            new_elements.append(obj)

        # 4. Создаём новых подписантов (максимум 3)
        new_signers = []
        for i, s in enumerate(data.signers[:3]):
            obj = TemplateSigner(
                template_id=template_id,
                order=s.order if s.order else i + 1,
                position=s.position,
                full_name=s.full_name,
                facsimile_url=s.facsimile_url,
                offset_y_mm=s.offset_y_mm,
                facsimile_offset_x_mm=s.facsimile_offset_x_mm,
                facsimile_offset_y_mm=s.facsimile_offset_y_mm,
                facsimile_scale=s.facsimile_scale,
            )
            db.add(obj)
            new_signers.append(obj)

        db.commit()
        db.refresh(template)
        for el in new_elements:
            db.refresh(el)
        for s in new_signers:
            db.refresh(s)

        record_audit(db, current_user, action="Изменение шаблона грамоты", entity_type="certificate_template", entity_id=template.id, details={"name": template.name})
        db.commit()

        return {"template": template, "elements": _ordered_elements(new_elements), "signers": new_signers}

    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Ошибка обновления шаблона: {str(e)}",
        ) from e


# ====================== ЭЛЕМЕНТЫ ======================
@router.post("/templates/{template_id}/elements", response_model=TemplateTextElementResponse)
def add_text_element(template_id: int, element: TemplateTextElementCreate, db: Session = Depends(get_db)):
    if not db.query(CertificateTemplate).filter_by(id=template_id).first():
        raise HTTPException(404, "Шаблон не найден")
    
    el = _element_from_input(template_id, element)
    db.add(el)
    db.commit()
    db.refresh(el)
    return el


@router.get("/templates/{template_id}/elements", response_model=List[TemplateTextElementResponse])
def get_template_elements(template_id: int, db: Session = Depends(get_db)):
    return _ordered_elements(db.query(TemplateTextElement).filter_by(template_id=template_id).all())


# ====================== ПОДПИСАНТЫ ======================
@router.post("/templates/{template_id}/signers", response_model=TemplateSignerResponse)
def add_signer(template_id: int, signer: TemplateSignerCreate, db: Session = Depends(get_db)):
    if not db.query(CertificateTemplate).filter_by(id=template_id).first():
        raise HTTPException(404, "Шаблон не найден")
    
    signer_obj = TemplateSigner(template_id=template_id, **signer.dict())
    db.add(signer_obj)
    db.commit()
    db.refresh(signer_obj)
    return signer_obj


@router.get("/templates/{template_id}/signers", response_model=List[TemplateSignerResponse])
def get_signers(template_id: int, db: Session = Depends(get_db)):
    return db.query(TemplateSigner).filter_by(template_id=template_id).order_by(TemplateSigner.order).all()


# ====================== ГЕНЕРАЦИЯ ======================
@router.post("/batch")
async def batch_generate_certificates(
    file: UploadFile = File(..., description="Excel .xlsx со столбцом «ФИО»"),
    template_id: Optional[int] = Form(None),
    template_name: Optional[str] = Form(None),
    event_name: str = Form(""),            # оставлен для обратной совместимости
    extra_variables: Optional[str] = Form(None),  # JSON: {"Ключ": "Значение"}
    archive_name: Optional[str] = Form(None),
    response_mode: str = Form("zip"),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_certificate_manager_user),
):
    """
    Пакетная генерация PDF по списку ФИО из Excel. Ответ — ZIP со всеми грамотами.
    extra_variables — JSON-словарь переменных, общих для всех грамот (не из Excel).
    """
    import json as _json

    _validate_template_selector(template_id, template_name)

    if file.filename and not file.filename.lower().endswith((".xlsx", ".xlsm")):
        raise HTTPException(
            status_code=400,
            detail="Ожидается файл Excel в формате .xlsx (или .xlsm)",
        )

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Пустой файл")
    if len(raw) > _MAX_BATCH_EXCEL_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Файл слишком большой (максимум {_MAX_BATCH_EXCEL_BYTES // (1024 * 1024)} МБ)",
        )

    if not _is_likely_xlsx(raw):
        raise HTTPException(
            status_code=400,
            detail="Файл не похож на корректный .xlsx. Сохраните таблицу в формате Excel Workbook (.xlsx).",
        )

    # Разбираем дополнительные переменные из JSON
    extra_vars: dict = {}
    if extra_variables:
        try:
            parsed = _json.loads(extra_variables)
            if isinstance(parsed, dict):
                extra_vars = {str(k): str(v) for k, v in parsed.items()}
        except Exception:
            raise HTTPException(status_code=400, detail="extra_variables должен быть валидным JSON-объектом")

    # Обратная совместимость: если передан event_name — добавляем как переменную
    event_name = (event_name or "").strip()
    if event_name:
        extra_vars.setdefault("Мероприятие", event_name)

    try:
        excel = read_rows_from_excel(raw)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    if not excel.rows:
        raise HTTPException(
            status_code=400,
            detail="В Excel нет ни одной заполненной строки",
        )

    if len(excel.rows) > _MAX_BATCH_ROWS:
        raise HTTPException(
            status_code=400,
            detail=f"Слишком много строк: {len(excel.rows)}. Максимум {_MAX_BATCH_ROWS} за один запрос.",
        )

    template = _get_template_by_selector(db, template_id, template_name)

    elements = (
        db.query(TemplateTextElement)
        .filter_by(template_id=template.id)
        .all()
    )
    elements = _ordered_elements(elements)
    if not elements:
        raise HTTPException(
            status_code=400,
            detail="У выбранного шаблона нет текстовых элементов",
        )

    template_variables = _template_required_columns(elements)
    _matched_columns, missing_columns = _excel_column_matches(excel.headers, template_variables)
    if missing_columns:
        raise HTTPException(
            status_code=400,
            detail=f"В Excel не найдены обязательные столбцы: {', '.join(missing_columns)}.",
        )

    signers = (
        db.query(TemplateSigner)
        .filter_by(template_id=template.id)
        .order_by(TemplateSigner.order)
        .all()
    )
    signers_arg = signers if signers else None
    bg_reader = None
    bg_url = getattr(template, "background_url", None)
    if bg_url:
        resolved_bg_path = bg_url.lstrip("/")
        if os.path.exists(resolved_bg_path):
            try:
                bg_reader = ImageReader(resolved_bg_path)
            except Exception:
                bg_reader = None

    fio_values = []
    for index, row in enumerate(excel.rows, start=1):
        fio = row.get(excel.fio_column or "", "").strip() if excel.fio_column else ""
        fio_values.append(fio or f"certificate_{index}")

    pdf_names = assign_unique_pdf_names(fio_values)
    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", compression=zipfile.ZIP_STORED) as zf:
        for row, fio, entry_name in zip(excel.rows, fio_values, pdf_names):
            try:
                variables = merge_legacy_variables(row, fio, extra_vars.get("Мероприятие", ""))
                # Накладываем дополнительные переменные поверх строки Excel (не перетираем Excel-данные)
                for k, v in extra_vars.items():
                    variables.setdefault(k, v)
                variables = prepare_certificate_variables(elements, variables)
                pdf_buffer = generate_certificate_pdf(
                    template=template,
                    elements=elements,
                    variables=variables,
                    signers=signers_arg,
                    font_name=None,
                    bg_reader=bg_reader,
                )
                zf.writestr(entry_name, pdf_buffer.getvalue())
            except HTTPException:
                raise
            except Exception as e:
                raise HTTPException(
                    status_code=500,
                    detail=f"Ошибка генерации PDF для «{fio}»: {e}",
                ) from e

    payload = zip_buffer.getvalue()
    archive_filename = _build_archive_filename(archive_name)
    json_response = str(response_mode or "").strip().lower() == "json"
    output_dir = "static/certificates/generated"
    os.makedirs(output_dir, exist_ok=True)
    saved_paths = []
    archive_url = None
    try:
        # Count a batch as individual issued certificates and retain their PDFs.
        # Generation must finish successfully before saving any history records.
        with zipfile.ZipFile(BytesIO(payload)) as archive:
            for row, entry_name in zip(excel.rows, pdf_names):
                stored_filename = f"batch_{uuid.uuid4().hex}.pdf"
                file_path = os.path.join(output_dir, stored_filename)
                saved_paths.append(file_path)
                with open(file_path, "wb") as target:
                    target.write(archive.read(entry_name))
                db.add(GeneratedCertificate(
                    template_id=template.id,
                    recipient_id=None,
                    recipient_name=(row.get(excel.fio_column, "").strip() or None) if excel.fio_column else None,
                    event_name=extra_vars.get("Мероприятие", ""),
                    file_url=f"/static/certificates/generated/{stored_filename}",
                    generated_by_id=current_user.id,
                ))
        if json_response:
            stored_filename = f"batch_{uuid.uuid4().hex}.zip"
            file_path = os.path.join(output_dir, stored_filename)
            saved_paths.append(file_path)
            with open(file_path, "wb") as target:
                target.write(payload)
            archive_url = f"/static/certificates/generated/{stored_filename}"
        record_audit(
            db, current_user, action="Выпуск грамот", entity_type="certificate",
            details={"template_name": template.name, "count": len(excel.rows)},
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        for file_path in saved_paths:
            if os.path.exists(file_path):
                os.remove(file_path)
        raise HTTPException(status_code=500, detail="Не удалось сохранить историю выпуска грамот") from exc

    if json_response:
        return JSONResponse(
            {
                "file_url": archive_url,
                "filename": archive_filename,
                "count": len(excel.rows),
            }
        )

    return Response(
        content=payload,
        media_type="application/zip",
        headers={
            "Content-Disposition": _attachment_content_disposition(archive_filename)
        },
    )


@router.post("/manual", response_model=GeneratedCertificateResponse)
def manual_generate_certificate(
    request: ManualCertificateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_certificate_manager_user),
):
    """
    Ручная выдача сертификата: все переменные задаются вручную через JSON.

    Собирает итоговый словарь variables из:
    - fio → {ФИО}, {fio}
    - event_name → {Мероприятие}, {мероприятие}
    - date → {Дата}, {дата}
    - extra_variables → произвольные {Ключ: Значение}

    Возвращает GeneratedCertificateResponse с file_url для скачивания.
    """
    try:
        template = _get_template_by_selector(db, request.template_id, request.template_name)

        elements = (
            db.query(TemplateTextElement)
            .filter_by(template_id=template.id)
            .all()
        )
        elements = _ordered_elements(elements)
        if not elements:
            raise HTTPException(status_code=400, detail="У шаблона нет текстовых элементов")

        # Собираем переменные: extra_variables → быстрые поля (быстрые поля имеют приоритет)
        variables: dict = dict(request.extra_variables)

        # Быстрые поля перезаписывают extra_variables при совпадении ключей
        fio = request.fio.strip()
        variables["ФИО"] = fio
        variables["фио"] = fio
        variables["fio"] = fio
        variables["FIO"] = fio

        event = request.event_name.strip()
        variables["Мероприятие"] = event
        variables["мероприятие"] = event
        variables["event"] = event
        variables["Event"] = event

        if request.date and request.date.strip():
            date_val = request.date.strip()
            variables["Дата"] = date_val
            variables["дата"] = date_val
            variables["date"] = date_val

        variables = prepare_certificate_variables(elements, variables)

        signers = (
            db.query(TemplateSigner)
            .filter_by(template_id=template.id)
            .order_by(TemplateSigner.order)
            .all()
        )
        signers_arg = signers if signers else None

        pdf_buffer = generate_certificate_pdf(
            template=template,
            elements=elements,
            variables=variables,
            signers=signers_arg,
        )

        output_dir = "static/certificates/generated"
        os.makedirs(output_dir, exist_ok=True)
        filename = f"manual_{uuid.uuid4().hex}.pdf"
        file_path = os.path.join(output_dir, filename)

        with open(file_path, "wb") as f:
            f.write(pdf_buffer.getvalue())

        file_url = f"/static/certificates/generated/{filename}"

        cert = GeneratedCertificate(
            template_id=template.id,
            recipient_id=None,
            recipient_name=fio,
            event_name=event,
            file_url=file_url,
            generated_by_id=current_user.id,
        )
        db.add(cert)
        db.flush()
        record_audit(
            db, current_user, action="Выпуск грамоты", entity_type="certificate", entity_id=cert.id,
            details={"template_name": template.name, "recipient_name": fio},
        )
        db.commit()
        db.refresh(cert)

        return cert

    except HTTPException:
        raise
    except Exception as e:
        import logging

        logging.getLogger(__name__).exception("Ошибка ручной генерации сертификата")
        raise HTTPException(status_code=500, detail=f"Ошибка генерации: {str(e)}") from e


@router.post("/generate", response_model=GeneratedCertificateResponse)
def generate_certificate(
    request: CertificateGenerateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_certificate_manager_user),
):
    """
    Одиночная генерация PDF: variables подставляются в плейсхолдеры {Ключ} в тексте шаблона.
    Поле event_name (если передано) добавляет variables['Мероприятие'] для обратной совместимости.
    """
    try:
        template = _get_template_by_selector(db, request.template_id, request.template_name)

        elements = (
            db.query(TemplateTextElement)
            .filter_by(template_id=template.id)
            .all()
        )
        elements = _ordered_elements(elements)
        if not elements:
            raise HTTPException(status_code=400, detail="У шаблона нет текстовых элементов")

        variables = dict(request.variables)
        if request.event_name and str(request.event_name).strip():
            variables.setdefault("Мероприятие", request.event_name.strip())

        variables = prepare_certificate_variables(elements, variables)

        signers = (
            db.query(TemplateSigner)
            .filter_by(template_id=template.id)
            .order_by(TemplateSigner.order)
            .all()
        )
        signers_arg = signers if signers else None

        pdf_buffer = generate_certificate_pdf(
            template=template,
            elements=elements,
            variables=variables,
            signers=signers_arg,
        )

        output_dir = "static/certificates/generated"
        os.makedirs(output_dir, exist_ok=True)
        filename = f"cert_{uuid.uuid4().hex}.pdf"
        file_path = os.path.join(output_dir, filename)

        with open(file_path, "wb") as f:
            f.write(pdf_buffer.getvalue())

        file_url = f"/static/certificates/generated/{filename}"

        event_snapshot = variables.get("Мероприятие") or request.event_name

        cert = GeneratedCertificate(
            template_id=template.id,
            recipient_id=request.recipient_id,
            recipient_name=next((str(request.variables[key]).strip() for key in ("ФИО", "фио", "fio", "FIO") if request.variables.get(key)), None),
            event_name=event_snapshot,
            file_url=file_url,
            generated_by_id=current_user.id,
        )

        db.add(cert)
        db.flush()
        record_audit(
            db, current_user, action="Выпуск грамоты", entity_type="certificate", entity_id=cert.id,
            details={"template_name": template.name, "recipient_name": cert.recipient_name},
        )
        db.commit()
        db.refresh(cert)

        return cert

    except HTTPException:
        raise
    except Exception as e:
        import logging

        logging.getLogger(__name__).exception("Ошибка одиночной генерации сертификата")
        raise HTTPException(status_code=500, detail=f"Ошибка генерации: {str(e)}") from e
