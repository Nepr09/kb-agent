"""Извлечение текста из загруженных документов.

Поддерживаются:
- .txt / .md — UTF-8 или CP1251;
- .pdf — через pypdf;
- .docx — через python-docx (абзацы + таблицы);
- .doc — через системную утилиту antiword (legacy-формат).
"""
import asyncio
import io
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path

from app.core.config import settings

SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx", ".doc"}

# Жёсткий таймаут на разбор одного файла (защита от «зависших» крафтнутых PDF/DOCX).
EXTRACT_TIMEOUT_SECONDS = 20
# Защита от decompression-бомбы в DOCX (zip): суммарный распакованный размер.
MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
# Ограничение числа страниц PDF, чтобы не парсить бесконечный документ.
MAX_PDF_PAGES = 2000


def _extract_txt(content: bytes) -> str:
    for encoding in ("utf-8", "cp1251"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError("Текстовый файл должен быть в кодировке UTF-8 или CP1251")


def _extract_pdf(content: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise ValueError("Для чтения PDF требуется пакет pypdf") from exc

    try:
        reader = PdfReader(io.BytesIO(content))
    except Exception as exc:  # noqa: BLE001 - битый PDF
        raise ValueError("Не удалось прочитать PDF-файл") from exc

    if len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"PDF слишком большой: максимум {MAX_PDF_PAGES} страниц")

    if reader.is_encrypted:
        try:
            if not reader.decrypt(""):
                raise ValueError("PDF защищён паролем")
        except Exception as exc:  # noqa: BLE001
            raise ValueError("PDF защищён паролем") from exc

    pages: list[str] = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - битая страница не должна ронять весь файл
            text = ""
        if text.strip():
            pages.append(text)

    extracted = "\n".join(pages)
    if not extracted.strip():
        # Скан без текстового слоя — пробуем OCR (если доступен).
        extracted = _ocr_pdf(content)
    return extracted


def _ocr_pdf(content: bytes) -> str:
    """
    OCR для сканированных PDF.

    Требует системные `tesseract` и `poppler` (pdf2image). Если они недоступны
    или OCR выключен, возвращает пустую строку — вызывающий код отдаст ошибку.
    """
    if not settings.OCR_ENABLED:
        return ""

    try:
        import pdf2image
        import pytesseract
    except ImportError:  # pragma: no cover - зависит от окружения
        return ""

    try:
        images = pdf2image.convert_from_bytes(
            content,
            first_page=1,
            last_page=settings.OCR_MAX_PAGES,
        )
    except Exception:  # noqa: BLE001 - нет poppler/битый файл
        return ""

    parts: list[str] = []
    for image in images:
        try:
            text = pytesseract.image_to_string(
                image, lang=settings.OCR_LANGUAGES
            )
        except Exception:  # noqa: BLE001 - нет tesseract/языка
            return ""
        if text.strip():
            parts.append(text)
    return "\n".join(parts)


def _check_zip_bomb(content: bytes) -> None:
    """Отклоняет DOCX, который после распаковки даёт слишком большой объём."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            total = sum(info.file_size for info in archive.infolist())
    except zipfile.BadZipFile:
        return  # не zip — пусть парсер вернёт свою ошибку
    if total > MAX_UNCOMPRESSED_BYTES:
        raise ValueError("Файл слишком большой после распаковки")


def _extract_docx(content: bytes) -> str:
    try:
        import docx
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise ValueError("Для чтения DOCX требуется пакет python-docx") from exc

    _check_zip_bomb(content)

    try:
        document = docx.Document(io.BytesIO(content))
    except Exception as exc:  # noqa: BLE001 - битый DOCX
        raise ValueError("Не удалось прочитать DOCX-файл") from exc

    parts = [p.text for p in document.paragraphs if p.text.strip()]

    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))

    return "\n".join(parts)


def _extract_doc(content: bytes) -> str:
    """Legacy .doc читаем через antiword (устанавливается в Dockerfile)."""
    with tempfile.NamedTemporaryFile(suffix=".doc", delete=False) as tmp:
        tmp.write(content)
        temp_path = tmp.name

    try:
        result = subprocess.run(
            ["antiword", temp_path],
            capture_output=True,
            timeout=EXTRACT_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ValueError(
            "Для чтения .doc требуется утилита antiword"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("Превышено время чтения .doc файла") from exc
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass

    if result.returncode != 0:
        raise ValueError("Не удалось прочитать .doc файл")
    return result.stdout.decode("utf-8", errors="replace")


async def extract_text_async(
    filename: str, content: bytes, timeout: float = EXTRACT_TIMEOUT_SECONDS
) -> str:
    """
    Асинхронная обёртка над extract_text.

    Тяжёлый синхронный разбор (pypdf/python-docx/antiword) выполняется в
    отдельном потоке, чтобы не блокировать event loop, и ограничивается
    по времени.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(extract_text, filename, content),
            timeout=timeout,
        )
    except TimeoutError as exc:
        raise ValueError(
            "Превышено время обработки файла (возможно, файл повреждён)"
        ) from exc


def extract_text(filename: str, content: bytes) -> str:
    """
    Извлекает текст из файла по расширению.

    Бросает ValueError с понятным сообщением для неподдерживаемого формата
    или пустого/битого файла.
    """
    extension = Path(filename).suffix.lower()

    if extension in {".txt", ".md"}:
        text = _extract_txt(content)
    elif extension == ".pdf":
        text = _extract_pdf(content)
    elif extension == ".docx":
        text = _extract_docx(content)
    elif extension == ".doc":
        text = _extract_doc(content)
    else:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        raise ValueError(f"Неподдерживаемый формат файла. Доступны: {supported}")

    if not text.strip():
        raise ValueError("Не удалось извлечь текст из файла (файл пустой или без текста)")
    return text
