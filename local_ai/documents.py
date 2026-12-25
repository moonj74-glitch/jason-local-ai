"""Extract text from explicitly selected source files without opening external links."""

import base64
import binascii
from io import BytesIO
from pathlib import PurePath
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile
import zlib


MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_SOURCE_CHARS = 1_000_000
MAX_SOURCE_REQUEST_BYTES = 4 * ((MAX_FILE_BYTES + 2) // 3) + 8192
MAX_DOCX_XML_BYTES = 16 * 1024 * 1024
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(raw: bytes) -> str:
    try:
        with ZipFile(BytesIO(raw)) as archive:
            entry = archive.getinfo("word/document.xml")
            if entry.file_size > MAX_DOCX_XML_BYTES:
                raise ValueError("The Word document body is too large to import.")
            with archive.open(entry) as body_file:
                body_xml = body_file.read(MAX_DOCX_XML_BYTES + 1)
        if len(body_xml) > MAX_DOCX_XML_BYTES:
            raise ValueError("The Word document body is too large to import.")
        xml = body_xml.decode("utf-8-sig")
        if "\0" in xml or "<!DOCTYPE" in xml:
            raise ValueError("Word documents with unsupported XML declarations or encoding cannot be imported.")
        body = ElementTree.fromstring(xml).find(WORD + "body")
    except (BadZipFile, KeyError, RuntimeError, NotImplementedError, UnicodeError,
            ElementTree.ParseError, zlib.error) as exc:
        raise ValueError("Could not read the Word document body. Open the file in Word and save it as .docx.") from exc
    if body is None:
        raise ValueError("The Word file has no supported document body.")

    paragraphs = []
    for node in body.iter():
        if node.tag == WORD + "p":
            paragraphs.append([])
        elif paragraphs and node.tag == WORD + "t":
            paragraphs[-1].append(node.text or "")
        elif paragraphs and node.tag == WORD + "noBreakHyphen":
            paragraphs[-1].append("-")
        elif paragraphs and node.tag in (WORD + "br", WORD + "cr", WORD + "tab"):
            paragraphs[-1].append("\t" if node.tag == WORD + "tab" else "\n")
    return "\n".join("".join(parts) for parts in paragraphs)


def read_source(name: str, encoded: str) -> str:
    if (not isinstance(name, str) or not 1 <= len(name) <= 255
            or any(char in name for char in ("/", "\\")) or any(ord(char) < 32 for char in name)):
        raise ValueError("Choose a file with a valid filename up to 255 characters.")
    extension = PurePath(name).suffix.lower()
    if extension not in (".txt", ".md", ".docx"):
        raise ValueError("Choose a .txt, .md, or .docx file.")
    if not isinstance(encoded, str) or not 0 < len(encoded) <= 4 * ((MAX_FILE_BYTES + 2) // 3):
        raise ValueError("Choose a nonempty file up to 8 MiB.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("The file could not be read. Choose it again.") from exc
    if not 0 < len(raw) <= MAX_FILE_BYTES:
        raise ValueError("Choose a nonempty file up to 8 MiB.")
    if extension == ".docx":
        text = docx_text(raw)
    else:
        encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        try:
            text = raw.decode(encoding)
        except UnicodeError as exc:
            raise ValueError("Save the text file as UTF-8 and choose it again.") from exc
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip() or "\0" in text:
        raise ValueError("The selected file has no readable text.")
    if len(text) > MAX_SOURCE_CHARS:
        raise ValueError("This source has more than 1,000,000 characters. Save a smaller section first.")
    return text
