import io
import time
import zipfile
from unittest.mock import AsyncMock

import pytest
from docx import Document as DocxDocument

from app.rag.extract import extract_text, extract_text_async

PASSWORD = "password123"


def _docx_bytes(paragraphs: list[str], table: list[list[str]] | None = None) -> bytes:
    document = DocxDocument()
    for paragraph in paragraphs:
        document.add_paragraph(paragraph)
    if table:
        doc_table = document.add_table(rows=len(table), cols=len(table[0]))
        for row_index, row in enumerate(table):
            for col_index, value in enumerate(row):
                doc_table.cell(row_index, col_index).text = value
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _minimal_pdf(text: str = "Hello PDF") -> bytes:
    """Собирает минимальный валидный PDF с одной страницей текста."""
    stream = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
        + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"

    xref_pos = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF"
    ).encode()
    return bytes(out)


def test_extract_txt_utf8():
    assert extract_text("a.txt", "Отпуск 28 дней".encode()) == "Отпуск 28 дней"


def test_extract_txt_cp1251():
    assert extract_text("a.txt", "Отпуск 28 дней".encode("cp1251")) == "Отпуск 28 дней"


def test_extract_docx_with_table():
    content = _docx_bytes(
        ["Политика отпусков", "Ежегодный отпуск"],
        [["Отпуск", "28 дней"], ["Заявление", "за 14 дней"]],
    )
    text = extract_text("policy.docx", content)
    assert "Политика отпусков" in text
    assert "28 дней" in text
    assert "за 14 дней" in text


def test_extract_pdf():
    text = extract_text("doc.pdf", _minimal_pdf("Hello PDF"))
    assert "Hello" in text


def test_pdf_ocr_fallback_used_for_scanned_doc(mocker):
    # PDF без текстового слоя -> вызывается OCR-фолбэк.
    mocker.patch("app.rag.extract._ocr_pdf", return_value="Распознанный текст")
    text = extract_text("scan.pdf", _minimal_pdf(""))
    assert text == "Распознанный текст"


def test_extract_unsupported_extension():
    with pytest.raises(ValueError):
        extract_text("malware.exe", b"MZ")


def test_extract_empty_text():
    with pytest.raises(ValueError):
        extract_text("empty.txt", b"   \n\t ")


def test_extract_docx_rejects_zip_bomb(mocker):
    mocker.patch("app.rag.extract.MAX_UNCOMPRESSED_BYTES", 10)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("big.txt", "x" * 1000)
    with pytest.raises(ValueError):
        extract_text("bomb.docx", buffer.getvalue())


@pytest.mark.asyncio
async def test_extract_text_async_timeout(mocker):
    mocker.patch("app.rag.extract.extract_text", side_effect=lambda *a, **k: time.sleep(1))
    with pytest.raises(ValueError):
        await extract_text_async("slow.txt", b"x", timeout=0.01)


@pytest.fixture
def mock_embeddings(mocker):
    embeddings = mocker.patch("ollama.AsyncClient.embeddings", new_callable=AsyncMock)
    embeddings.return_value = {"embedding": [0.1] * 1024}
    return embeddings


async def _register_and_login(client, email: str, org_name: str) -> dict[str, str]:
    await client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD, "org_name": org_name},
    )
    res = await client.post(
        "/auth/login", data={"username": email, "password": PASSWORD}
    )
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_upload_docx(client, mock_embeddings):
    headers = await _register_and_login(client, "docx@test.com", "Docx Org")
    content = _docx_bytes(["Ежегодный оплачиваемый отпуск составляет 28 дней."])

    res = await client.post(
        "/admin/documents",
        headers=headers,
        files={
            "file": (
                "policy.docx",
                content,
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert res.status_code == 200, res.text
    assert res.json()["filename"] == "policy.docx"


@pytest.mark.asyncio
async def test_upload_unsupported_format(client):
    headers = await _register_and_login(client, "bad@test.com", "Bad Org")
    res = await client.post(
        "/admin/documents",
        headers=headers,
        files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
    )
    assert res.status_code == 400


@pytest.mark.asyncio
async def test_upload_broken_pdf_returns_400(client):
    headers = await _register_and_login(client, "pdf@test.com", "Pdf Org")
    res = await client.post(
        "/admin/documents",
        headers=headers,
        files={"file": ("broken.pdf", b"not a pdf", "application/pdf")},
    )
    assert res.status_code == 400
