"""Извлечение текста из загруженных документов.

Поддерживаются:
- .txt / .md — UTF-8 или CP1251;
- .pdf — через pypdf;
- .docx — через python-docx (абзацы + таблицы);
- .doc — через системную утилиту antiword (legacy-формат).
"""
import io
import os
import subprocess
import tempfile
from pathlib import Path

SUPPORTED_EXTENSIONS = {".txt", ".md", ".pdf", ".docx", ".doc"}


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
    return "\n".join(pages)


def _extract_docx(content: bytes) -> str:
    try:
        import docx
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise ValueError("Для чтения DOCX требуется пакет python-docx") from exc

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
            timeout=30,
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
