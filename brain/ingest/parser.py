"""Document parsers for various file formats."""

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import frontmatter
from pypdf import PdfReader


@dataclass
class ParsedDocument:
    """Represents a parsed document with metadata."""

    path: Path
    content: str
    title: Optional[str] = None
    metadata: dict = field(default_factory=dict)
    doc_type: str = (
        "text"  # "markdown", "pdf", "text", "pptx", "docx", "html", "epub", "csv", "xlsx"
    )


def parse_markdown(path: Path) -> ParsedDocument:
    """Parse a markdown file with frontmatter."""
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        post = frontmatter.load(f)

    title = post.metadata.get("title")
    if not title:
        # Try to extract title from first H1
        lines = post.content.split("\n")
        for line in lines:
            if line.startswith("# "):
                title = line[2:].strip()
                break

    return ParsedDocument(
        path=path,
        content=post.content,
        title=title,
        metadata=dict(post.metadata),
        doc_type="markdown",
    )


def parse_pdf(path: Path) -> ParsedDocument:
    """Parse a PDF file and extract text."""
    reader = PdfReader(path)
    pages = []

    for i, page in enumerate(reader.pages):
        text = page.extract_text()
        if text:
            pages.append(f"[Page {i + 1}]\n{text}")

    content = "\n\n".join(pages)

    # Try to get title from PDF metadata
    title = None
    if reader.metadata:
        title = reader.metadata.get("/Title")

    return ParsedDocument(
        path=path,
        content=content,
        title=title,
        metadata={"page_count": len(reader.pages)},
        doc_type="pdf",
    )


def parse_text(path: Path) -> ParsedDocument:
    """Parse a plain text file."""
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    return ParsedDocument(
        path=path,
        content=content,
        title=path.stem,
        metadata={},
        doc_type="text",
    )


def parse_pptx(path: Path) -> ParsedDocument:
    """Parse a PowerPoint file and extract text from slides."""
    try:
        from pptx import Presentation
    except ImportError:
        raise ImportError(
            "python-pptx is required for PowerPoint files. Install with: pip install python-pptx"
        )

    prs = Presentation(path)
    slides = []
    title = None

    for i, slide in enumerate(prs.slides, 1):
        slide_text = []
        for shape in slide.shapes:
            if hasattr(shape, "text") and shape.text.strip():
                slide_text.append(shape.text.strip())

        if slide_text:
            slides.append(f"[Slide {i}]\n" + "\n".join(slide_text))

        # Get title from first slide
        if i == 1 and slide_text:
            title = slide_text[0][:100]  # First text on first slide

    content = "\n\n".join(slides)

    return ParsedDocument(
        path=path,
        content=content,
        title=title,
        metadata={"slide_count": len(prs.slides)},
        doc_type="pptx",
    )


def parse_docx(path: Path) -> ParsedDocument:
    """Parse a Word document and extract text."""
    try:
        from docx import Document
    except ImportError:
        raise ImportError(
            "python-docx is required for Word files. Install with: pip install python-docx"
        )

    doc = Document(path)
    paragraphs = []
    title = None

    for para in doc.paragraphs:
        text = para.text.strip()
        if text:
            paragraphs.append(text)
            # Get title from first heading or paragraph
            if title is None and (para.style.name.startswith("Heading") or len(paragraphs) == 1):
                title = text[:100]

    # Also extract text from tables
    for table in doc.tables:
        table_rows = []
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                table_rows.append(" | ".join(cells))
        if table_rows:
            paragraphs.append("\n".join(table_rows))

    content = "\n\n".join(paragraphs)

    return ParsedDocument(
        path=path,
        content=content,
        title=title,
        metadata={"paragraph_count": len(doc.paragraphs)},
        doc_type="docx",
    )


def parse_html(path: Path) -> ParsedDocument:
    """Parse an HTML file and extract text."""
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        raise ImportError(
            "beautifulsoup4 is required for HTML files. Install with: pip install beautifulsoup4 lxml"  # noqa: E501
        )

    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        soup = BeautifulSoup(f, "lxml")

    # Remove script and style elements
    for element in soup(["script", "style", "nav", "footer", "header"]):
        element.decompose()

    # Get title
    title = None
    title_tag = soup.find("title")
    if title_tag:
        title = title_tag.get_text().strip()
    if not title:
        h1 = soup.find("h1")
        if h1:
            title = h1.get_text().strip()

    # Extract text with some structure
    content_parts = []
    for element in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "td", "th"]):
        text = element.get_text().strip()
        if text:
            if element.name.startswith("h"):
                level = int(element.name[1])
                content_parts.append(f"{'#' * level} {text}")
            else:
                content_parts.append(text)

    content = "\n\n".join(content_parts)

    return ParsedDocument(
        path=path,
        content=content,
        title=title,
        metadata={},
        doc_type="html",
    )


def parse_epub(path: Path) -> ParsedDocument:
    """Parse an EPUB ebook and extract text."""
    try:
        import ebooklib
        from bs4 import BeautifulSoup
        from ebooklib import epub
    except ImportError:
        raise ImportError(
            "ebooklib and beautifulsoup4 are required for EPUB files. Install with: pip install ebooklib beautifulsoup4 lxml"  # noqa: E501
        )

    book = epub.read_epub(path)
    chapters = []
    title = book.get_metadata("DC", "title")
    title = title[0][0] if title else path.stem

    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_DOCUMENT:
            soup = BeautifulSoup(item.get_content(), "lxml")
            text = soup.get_text().strip()
            if text and len(text) > 50:  # Skip very short sections
                chapters.append(text)

    content = "\n\n---\n\n".join(chapters)

    # Get author metadata
    author = book.get_metadata("DC", "creator")
    author = author[0][0] if author else None

    return ParsedDocument(
        path=path,
        content=content,
        title=title,
        metadata={"author": author, "chapter_count": len(chapters)},
        doc_type="epub",
    )


def parse_csv(path: Path) -> ParsedDocument:
    """Parse a CSV file and convert to readable text."""
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        # Sniff the dialect
        sample = f.read(8192)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample)
        except csv.Error:
            dialect = csv.excel

        reader = csv.reader(f, dialect)
        rows = list(reader)

    if not rows:
        return ParsedDocument(path=path, content="", title=path.stem, metadata={}, doc_type="csv")

    # Use first row as headers
    headers = rows[0] if rows else []
    content_parts = []

    # Add header row
    if headers:
        content_parts.append("Headers: " + " | ".join(headers))
        content_parts.append("")

    # Convert rows to readable format
    for i, row in enumerate(rows[1:], 1):
        if any(cell.strip() for cell in row):
            row_text = []
            for j, cell in enumerate(row):
                if cell.strip():
                    header = headers[j] if j < len(headers) else f"Column {j + 1}"
                    row_text.append(f"{header}: {cell.strip()}")
            if row_text:
                content_parts.append(f"[Row {i}] " + " | ".join(row_text))

    content = "\n".join(content_parts)

    return ParsedDocument(
        path=path,
        content=content,
        title=path.stem,
        metadata={"row_count": len(rows) - 1, "column_count": len(headers)},
        doc_type="csv",
    )


def parse_xlsx(path: Path) -> ParsedDocument:
    """Parse an Excel file and convert to readable text."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        raise ImportError(
            "openpyxl is required for Excel files. Install with: pip install openpyxl"
        )

    wb = load_workbook(path, read_only=True, data_only=True)
    sheets = []
    total_rows = 0

    for sheet_name in wb.sheetnames:
        sheet = wb[sheet_name]
        rows = list(sheet.iter_rows(values_only=True))

        if not rows:
            continue

        sheet_parts = [f"## Sheet: {sheet_name}"]

        # Use first row as headers
        headers = [str(h) if h else f"Col{i}" for i, h in enumerate(rows[0], 1)]
        sheet_parts.append("Headers: " + " | ".join(headers))
        sheet_parts.append("")

        # Convert rows to readable format
        for i, row in enumerate(rows[1:], 1):
            if any(cell is not None for cell in row):
                row_text = []
                for j, cell in enumerate(row):
                    if cell is not None:
                        header = headers[j] if j < len(headers) else f"Col{j + 1}"
                        row_text.append(f"{header}: {cell}")
                if row_text:
                    sheet_parts.append(f"[Row {i}] " + " | ".join(row_text))
                    total_rows += 1

        sheets.append("\n".join(sheet_parts))

    wb.close()
    content = "\n\n".join(sheets)

    return ParsedDocument(
        path=path,
        content=content,
        title=path.stem,
        metadata={"sheet_count": len(wb.sheetnames), "total_rows": total_rows},
        doc_type="xlsx",
    )


def parse_file(path: Path) -> ParsedDocument:
    """Parse a file based on its extension."""
    path = Path(path)
    suffix = path.suffix.lower()

    if suffix in (".md", ".markdown"):
        return parse_markdown(path)
    elif suffix == ".pdf":
        return parse_pdf(path)
    elif suffix in (".pptx", ".ppt"):
        return parse_pptx(path)
    elif suffix in (".docx", ".doc"):
        return parse_docx(path)
    elif suffix in (".html", ".htm"):
        return parse_html(path)
    elif suffix == ".epub":
        return parse_epub(path)
    elif suffix == ".csv":
        return parse_csv(path)
    elif suffix in (".xlsx", ".xls"):
        return parse_xlsx(path)
    else:
        return parse_text(path)
