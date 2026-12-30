"""Write a simple Word file. A .docx is a zip with a few XML files, so this needs no package."""

import os
import re
import zipfile
from collections.abc import Iterable
from pathlib import Path
from uuid import uuid4
from xml.sax.saxutils import escape

MAIN = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
OFFICE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
NOT_IN_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")

# Style, name in Word, size in half points, space before and after in twentieths of a point, bold or color
STYLES = (
    ("Title", "Title", 40, 0, 120, "<w:b/>"),
    ("Heading1", "heading 1", 28, 360, 80, "<w:b/>"),
    ("Script", "Script", 28, 0, 120, ""),
    ("Quiet", "Quiet", 20, 0, 120, '<w:color w:val="666666"/>'),
)
FILES = {
    "[Content_Types].xml": (
        f'<Types xmlns="{PACKAGE}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    ),
    "_rels/.rels": f'<Relationships xmlns="{PACKAGE}/relationships"><Relationship Id="rId1" Type="{OFFICE}/officeDocument" Target="word/document.xml"/></Relationships>',
    "word/_rels/document.xml.rels": f'<Relationships xmlns="{PACKAGE}/relationships"><Relationship Id="rId1" Type="{OFFICE}/styles" Target="styles.xml"/></Relationships>',
}


def write_word(path: Path, paragraphs: Iterable[tuple[str, str]]) -> None:
    """Each paragraph is a style from STYLES and a text. An existing file is never replaced: that raises FileExistsError."""
    body = "".join(map(_paragraph, paragraphs))
    files = FILES | {
        "word/styles.xml": f'<w:styles xmlns:w="{MAIN}">{"".join(_style(*style) for style in STYLES)}</w:styles>',
        "word/document.xml": f'<w:document xmlns:w="{MAIN}"><w:body>{body}<w:sectPr/></w:body></w:document>',
    }
    partial = path.with_name(f"{uuid4().hex}.partial")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as file:
            for name, content in files.items():
                file.writestr(name, HEAD + content)
        os.rename(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def _paragraph(paragraph: tuple[str, str]) -> str:
    style, text = paragraph
    lines = [f'<w:t xml:space="preserve">{escape(line)}</w:t>' for line in NOT_IN_XML.sub("", text).splitlines()]
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr><w:r>{"<w:br/>".join(lines)}</w:r></w:p>'


def _style(name: str, shown: str, size: int, before: int, after: int, more: str) -> str:
    keep, level = ("<w:keepNext/>", '<w:outlineLvl w:val="0"/>') if name == "Heading1" else ("", "")
    return (
        f'<w:style w:type="paragraph" w:styleId="{name}"><w:name w:val="{shown}"/><w:qFormat/>'
        f'<w:pPr>{keep}<w:spacing w:before="{before}" w:after="{after}"/>{level}</w:pPr>'
        f'<w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/>{more}<w:sz w:val="{size}"/></w:rPr></w:style>'
    )
