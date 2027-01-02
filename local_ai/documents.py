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
FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
MARKS = {WORD + "tab": "\t", WORD + "br": "\n", WORD + "cr": "\n", WORD + "noBreakHyphen": "-"}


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

    def read(element, words) -> None:
        for node in element:
            if node.tag in (WORD + "moveFrom", WORD + "pPr", FALLBACK):
                continue        # where a moved passage was; settings such as tab stops; Word's second copy of a text box
            if node.tag == WORD + "p":      # also a text box's own paragraph, which follows the one it is anchored in
                paragraphs.append([])
                read(node, paragraphs[-1])
                continue
            if node.tag == WORD + "t":
                words.append(node.text or "")
            elif node.tag in MARKS:
                words.append(MARKS[node.tag])
            read(node, words)

    try:
        read(body, [])
    except RecursionError as exc:
        raise ValueError("Could not read the Word document body. Open the file in Word and save it as .docx.") from exc
    return "\n".join("".join(parts) for parts in paragraphs)


def text_encoding(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    # UTF-16 without its mark: every second byte of ordinary text is zero. No readable UTF-8 file has zero bytes.
    first, second = raw[::2].count(0), raw[1::2].count(0)
    if len(raw) % 2 == 0 and max(first, second) > len(raw) / 4 and max(first, second) > 10 * min(first, second):
        return "utf-16-le" if second > first else "utf-16-be"
    return "utf-8-sig"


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
        encoding = text_encoding(raw)
        try:
            text = raw.decode(encoding)
        except UnicodeError as exc:
            raise ValueError("Save the text file as UTF-8 and choose it again.") from exc
        # A guess: small numbers in a file that is no text look like UTF-16 too, but then give control characters.
        if encoding in ("utf-16-le", "utf-16-be") and any(ord(char) < 32 and char not in "\t\n\v\f\r" for char in text):
            raise ValueError("The selected file has no readable text.")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip() or "\0" in text:
        raise ValueError("The selected file has no readable text.")
    if len(text) > MAX_SOURCE_CHARS:
        raise ValueError("This source has more than 1,000,000 characters. Save a smaller section first.")
    return text
