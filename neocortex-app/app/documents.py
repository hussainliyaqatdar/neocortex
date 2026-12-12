"""Turn an uploaded file into plain text, plus rows for spreadsheet-like files.

The files come from admins and stewards, but they are still untrusted input: size, page, row and
unzipped-size limits are applied, spreadsheets are read without evaluating formulas, and nothing
in a file is ever executed. The bytes are not stored."""
from __future__ import annotations

import codecs
import csv
import io
import struct
import zipfile
from dataclasses import dataclass, field
from itertools import islice

# The limits keep one upload within the memory of a small server (the free Render plan has 512 MB).
MAX_BYTES = 50 * 1024 * 1024
MAX_UNZIPPED = 300 * 1024 * 1024       # Office files are zip archives; this stops zip bombs
MAX_STRUCTURED = 3 * 1024 * 1024       # YAML and JSON are parsed whole, which costs far more memory than rows do
MAX_XML = 25 * 1024 * 1024             # text part of Word and PowerPoint files, which are loaded whole
MAX_PAGES = 300
MAX_ROWS = 50_000                      # across all sheets of one file
MAX_COLS = 40
HEAD_ROWS = 120                        # the first rows of every sheet keep more columns, for exports of wide tables
HEAD_COLS = 300
MAX_CHARS = 120_000                    # text kept from one document, which is what a model gets to read

SUPPORTED = (".pdf", ".xlsx", ".xls", ".pptx", ".ppt", ".docx", ".csv", ".tsv", ".txt", ".md", ".yaml", ".yml", ".json")


class DocumentError(ValueError):
    """Message is safe to show to an admin."""


@dataclass
class Document:
    name: str
    ext: str
    text: str
    sheets: list[tuple[str, list[list[str]]]] = field(default_factory=list)   # spreadsheets and CSV only
    truncated: bool = False    # text was cut at MAX_CHARS
    rows_cut: bool = False     # spreadsheet or CSV rows beyond MAX_ROWS were not read
    source: str = ""           # the whole file, for YAML and JSON only


def extension(name: str) -> str:
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def read(name: str, data: bytes) -> Document:
    ext = extension(name)
    if ext not in SUPPORTED:
        raise DocumentError(f"Unsupported file type '{ext or name}'. Use one of: {', '.join(SUPPORTED)}.")
    if not data:
        raise DocumentError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise DocumentError(f"The file is too large. The limit is {MAX_BYTES // (1024 * 1024)} MB.")
    if ext in (".xlsx", ".pptx", ".docx"):
        _check_zip(data, ext)
    if ext in (".yaml", ".yml", ".json") and len(data) > MAX_STRUCTURED:
        raise DocumentError(f"YAML and JSON files are limited to {MAX_STRUCTURED // (1024 * 1024)} MB. "
                            "Save a larger one as CSV or Excel.")
    rows_cut, source = False, ""
    try:
        sheets: list[tuple[str, list[list[str]]]] = []
        if ext == ".pdf":
            text = _pdf(data)
        elif ext == ".xlsx":
            sheets, rows_cut = _xlsx(data)
            text = _sheets_text(sheets)
        elif ext == ".xls":
            sheets, rows_cut = _xls(data)
            text = _sheets_text(sheets)
        elif ext == ".pptx":
            text = _pptx(data)
        elif ext == ".ppt":
            text = _ppt(data)
        elif ext == ".docx":
            text = _docx(data)
        else:
            encoding = _encoding(data)
            # only the start is decoded as text: decoding all of a large file would copy it several times over
            text = codecs.getincrementaldecoder(encoding)("replace").decode(data[:4 * (MAX_CHARS + 1)])
            if ext in (".csv", ".tsv"):
                sheets, rows_cut = _csv(data, encoding, "\t" if ext == ".tsv" else ",")
            elif ext in (".yaml", ".yml", ".json"):
                source = data.decode(encoding, errors="replace")
    except DocumentError:
        raise
    except Exception as e:  # noqa: BLE001 - a broken or password-protected file, whatever the library raises
        raise DocumentError(f"Could not read this {ext} file. It may be damaged or password protected.") from e
    text = text.strip()
    if not text:
        raise DocumentError("No text was found in the file. Scanned images are not supported.")
    return Document(name=name, ext=ext, text=text[:MAX_CHARS], sheets=sheets, truncated=len(text) > MAX_CHARS,
                    rows_cut=rows_cut, source=source)


def _check_zip(data: bytes, ext: str) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            if ext != ".xlsx" and sum(i.file_size for i in z.infolist() if i.filename.endswith(".xml")) > MAX_XML:
                raise DocumentError(f"The file holds more than {MAX_XML // (1024 * 1024)} MB of text and layout data. "
                                    "Split it and upload the parts. Pictures do not count towards this.")
            if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                raise DocumentError(f"The file expands to more than {MAX_UNZIPPED // (1024 * 1024)} MB. "
                                    "Split it and upload the parts.")
    except zipfile.BadZipFile as e:
        raise DocumentError("This does not look like a valid Office file.") from e


def _encoding(data: bytes) -> str:
    """UTF-8 if the whole file is valid UTF-8, else Windows-1252. Checked in pieces to save memory."""
    check = codecs.getincrementaldecoder("utf-8-sig")()
    try:
        for i in range(0, len(data), 1024 * 1024):
            check.decode(data[i:i + 1024 * 1024])
        check.decode(b"", final=True)
    except UnicodeDecodeError:
        return "cp1252"
    return "utf-8-sig"


def _take(rows, room: int) -> tuple[list[list[str]], bool]:
    """Up to `room` rows from an iterator, and whether there were more."""
    out = [[_cell(v) for v in row[:HEAD_COLS if i < HEAD_ROWS else MAX_COLS]] for i, row in enumerate(islice(rows, room))]
    return out, next(rows, None) is not None


def _csv(data: bytes, encoding: str, delimiter: str):
    stream = io.TextIOWrapper(io.BytesIO(data), encoding=encoding, errors="replace", newline="")
    rows, cut = _take(csv.reader(stream, delimiter=delimiter), MAX_ROWS)
    return [("", rows)], cut


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _sheets_text(sheets: list[tuple[str, list[list[str]]]]) -> str:
    out = []
    for name, rows in sheets:
        out.append(f"## Sheet: {name}")
        out.extend(" | ".join(r) for r in rows if any(r))
    return "\n".join(out) if any(any(any(r) for r in rows) for _n, rows in sheets) else ""


def _xlsx(data: bytes):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)   # cached values, formulas never run
    try:
        sheets, room, cut = [], MAX_ROWS, False
        for ws in wb.worksheets:
            rows, more = _take(ws.iter_rows(values_only=True), max(room, HEAD_ROWS))   # no sheet is left out
            sheets.append((ws.title, rows))
            room, cut = max(room - len(rows), 0), cut or more
        return sheets, cut
    finally:
        wb.close()


def _xls(data: bytes):
    import xlrd
    wb = xlrd.open_workbook(file_contents=data, on_demand=True)     # one sheet in memory at a time
    sheets, room, cut = [], MAX_ROWS, False
    for i in range(wb.nsheets):
        s = wb.sheet_by_index(i)
        rows, more = _take((s.row_values(r) for r in range(s.nrows)), max(room, HEAD_ROWS))
        sheets.append((s.name, rows))
        room, cut = max(room - len(rows), 0), cut or more
        wb.unload_sheet(i)
    return sheets, cut


def _pdf(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise DocumentError("This PDF is password protected.")
    if len(reader.pages) > MAX_PAGES:
        raise DocumentError(f"The PDF has more than {MAX_PAGES} pages. Split it and upload the parts.")
    out, size = [], 0
    for page in reader.pages:
        t = page.extract_text() or ""
        out.append(t)
        size += len(t)
        if size > MAX_CHARS:
            break
    return "\n".join(out)


def _pptx(data: bytes) -> str:
    from pptx import Presentation
    prs = Presentation(io.BytesIO(data))
    out = []
    for i, slide in enumerate(prs.slides, 1):
        out.append(f"## Slide {i}")
        for shape in slide.shapes:
            if shape.has_text_frame:
                out.append(shape.text_frame.text)
            if getattr(shape, "has_table", False):
                out.extend(" | ".join(c.text for c in row.cells) for row in shape.table.rows)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            out.append(slide.notes_slide.notes_text_frame.text)
    return "\n".join(t for t in out if t.strip()) if any(not t.startswith("## ") and t.strip() for t in out) else ""


def _docx(data: bytes) -> str:
    from docx import Document as Docx
    d = Docx(io.BytesIO(data))
    out = [p.text for p in d.paragraphs]
    for table in d.tables:
        out.extend(" | ".join(c.text for c in row.cells) for row in table.rows)
    return "\n".join(t for t in out if t.strip())


# ---- legacy binary PowerPoint ------------------------------------------------------------------------------
_TEXT_CHARS, _TEXT_BYTES = 0x0FA0, 0x0FA8   # record types that hold slide text (UTF-16LE and Latin-1)


def ppt_records_text(stream: bytes) -> list[str]:
    """Walk the records of a 'PowerPoint Document' stream and collect the text atoms."""
    out: list[str] = []
    i, n = 0, len(stream)
    while i + 8 <= n:
        ver_inst, rtype, length = struct.unpack_from("<HHI", stream, i)
        i += 8
        if ver_inst & 0x000F == 0x000F:        # a container: its children follow straight after the header
            continue
        body = stream[i:i + length]
        if rtype == _TEXT_CHARS:
            out.append(body.decode("utf-16-le", errors="ignore"))
        elif rtype == _TEXT_BYTES:
            out.append(body.decode("latin-1", errors="ignore"))
        i += length
    return [t.replace("\r", "\n").replace("\x0b", "\n").strip() for t in out if t.strip()]


def _ppt(data: bytes) -> str:
    import olefile
    with olefile.OleFileIO(io.BytesIO(data)) as ole:
        if not ole.exists("PowerPoint Document"):
            raise DocumentError("This is not a PowerPoint file.")
        return "\n".join(ppt_records_text(ole.openstream("PowerPoint Document").read()))
