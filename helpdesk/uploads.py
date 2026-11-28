"""Проверки файлов, общие для формы и сервиса создания заявки."""
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from django.conf import settings
from django.core.exceptions import ValidationError

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".txt", ".log", ".docx", ".xlsx"}


def validate_attachment(upload):
    extension = Path(upload.name).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise ValidationError("Разрешены PDF, PNG, JPEG, TXT, LOG, DOCX и XLSX.")
    if upload.size > settings.ATTACHMENT_MAX_BYTES:
        raise ValidationError("Один файл не должен превышать 10 МБ.")
    position = upload.tell()
    try:
        upload.seek(0)
        head = upload.read(16)
        valid = False
        if extension == ".pdf":
            valid = head.startswith(b"%PDF-")
        elif extension == ".png":
            valid = head.startswith(b"\x89PNG\r\n\x1a\n")
        elif extension in {".jpg", ".jpeg"}:
            valid = head.startswith(b"\xff\xd8\xff")
        elif extension in {".txt", ".log"}:
            upload.seek(0)
            text = upload.read().decode("utf-8-sig")
            valid = "\x00" not in text
        elif extension in {".docx", ".xlsx"}:
            with ZipFile(upload) as archive:
                names = archive.namelist()
                required = "word/document.xml" if extension == ".docx" else "xl/workbook.xml"
                valid = "[Content_Types].xml" in names and required in names
                valid = valid and not any(name.lower().endswith("vbaproject.bin") for name in names)
        if not valid:
            raise ValidationError("Содержимое файла не соответствует разрешённому формату.")
    except (UnicodeDecodeError, BadZipFile):
        raise ValidationError("Файл повреждён или имеет неподдерживаемый формат.")
    finally:
        upload.seek(position)


def validate_attachments(files):
    if len(files) > settings.ATTACHMENT_MAX_COUNT:
        raise ValidationError("К заявке можно приложить не более 5 файлов.")
    if sum(file.size for file in files) > settings.ATTACHMENT_TOTAL_BYTES:
        raise ValidationError("Общий размер вложений не должен превышать 20 МБ.")
    for file in files:
        validate_attachment(file)
