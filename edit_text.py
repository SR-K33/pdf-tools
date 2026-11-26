"""Replace text inside a PDF locally. No network access, the source file is never changed.

The old text is removed (only the text: backgrounds, lines and images stay) and the new
text is written in its place, at the same size and color, anchored to the same edge.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

SUFFIX = "ערוך"
FONTS_DIR = Path("C:/Windows/Fonts")
# Hebrew-capable Windows fonts: (name shown to the user, regular file, bold file or None).
FONT_FAMILIES = [
    ("Arial", "arial.ttf", "arialbd.ttf"),
    ("David", "david.ttf", "davidbd.ttf"),
    ("Times New Roman", "times.ttf", "timesbd.ttf"),
    ("Miriam", "mriam.ttf", None),
    ("Narkisim", "nrkis.ttf", None),
    ("Frank Ruehl", "frank.ttf", "FRANKB.TTF"),
    ("Tahoma", "tahoma.ttf", "tahomabd.ttf"),
    ("Gisha", "gisha.ttf", "gishabd.ttf"),
    ("Segoe UI", "segoeui.ttf", "segoeuib.ttf"),
    ("Rod", "rod.ttf", None),
]
DEFAULT_FAMILY = "Arial"
# Room the new text may grow into, measured from the page edge.
PAGE_MARGIN = 18

HEBREW = re.compile(r"[\u0590-\u05FF]")
# Private-use and replacement characters mean the PDF did not say which letter a glyph is.
UNREADABLE = re.compile(r"[\uE000-\uF8FF\uFFFD]")


class EditError(Exception):
    """The message is in Hebrew and is shown to the user as is."""


@dataclass
class Selection:
    rect: pymupdf.Rect
    text: str | None  # None when the PDF's text could not be read reliably
    size: float
    color: int  # 0xRRGGBB
    bold: bool
    rtl: bool
    family: str = DEFAULT_FAMILY  # closest installed font, see match_font
    baseline: float | None = None  # y of the line the letters sit on
    anchor_right: bool = False  # the text is lined up by its right edge (Hebrew layout)


def has_hebrew(text: str) -> bool:
    return bool(HEBREW.search(text))


def available_families() -> list[str]:
    return [name for name, regular, _bold in FONT_FAMILIES if (FONTS_DIR / regular).exists()]


def font_file(family: str, bold: bool) -> str:
    """The font file to write with; a family without a bold file falls back to regular."""
    for name, regular, bold_file in FONT_FAMILIES:
        if name == family and (FONTS_DIR / regular).exists():
            if bold and bold_file and (FONTS_DIR / bold_file).exists():
                return bold_file
            return regular
    return "arialbd.ttf" if bold else "arial.ttf"


_font_cache: dict[str, pymupdf.Font] = {}


def _font(file: str) -> pymupdf.Font:
    if file not in _font_cache:
        _font_cache[file] = pymupdf.Font(fontfile=str(FONTS_DIR / file))
    return _font_cache[file]


def match_font(spans: list[dict]) -> tuple[str, bool] | None:
    """The installed font (and boldness) whose letter widths best match the PDF's.

    The PDF rarely names its fonts usefully, but every letter's width is known, and
    those widths differ enough between fonts to tell them apart.
    """
    chars = [
        (c["c"], c["bbox"][2] - c["bbox"][0], s["size"])
        for s in spans
        for c in s.get("chars", [])
        if c["c"].strip() and not UNREADABLE.search(c["c"])
    ]
    if len(chars) < 3:
        return None
    best = None
    for name, regular, bold_file in FONT_FAMILIES:
        for file, bold in ((regular, False), (bold_file, True)):
            if not file or not (FONTS_DIR / file).exists():
                continue
            font = _font(file)
            if not all(font.has_glyph(ord(ch)) for ch, _w, _s in chars):
                continue
            error = sum(abs(font.glyph_advance(ord(ch)) * size - w) for ch, w, size in chars)
            total = sum(w for _ch, w, _s in chars) or 1
            score = error / total
            if best is None or score < best[0]:
                best = (score, name, bold)
    # Above this the guess is poor; Arial is the safest default then.
    if best is None or best[0] > 0.12:
        return None
    return best[1], best[2]


def open_pdf(source: Path) -> pymupdf.Document:
    source = Path(source)
    if not source.is_file():
        raise EditError("הקובץ לא נמצא")
    try:
        doc = pymupdf.open(source)
    except Exception as exc:
        raise EditError("הקובץ פגום או שהוא לא קובץ PDF") from exc
    if not doc.is_pdf:
        doc.close()
        raise EditError("זה לא קובץ PDF")
    if doc.needs_pass:
        doc.close()
        raise EditError("הקובץ מוגן בסיסמה, אי אפשר לערוך אותו")
    return doc


def is_signed(doc: pymupdf.Document) -> bool:
    return doc.get_sigflags() > 0


def _spans(page: pymupdf.Page):
    # "rawdict" keeps each letter's box, which match_font needs.
    for block in page.get_text("rawdict")["blocks"]:
        for line in block.get("lines", []):
            spans = []
            for s in line["spans"]:
                s["text"] = "".join(c["c"] for c in s["chars"])
                if s["text"].strip():
                    spans.append(s)
            if spans:
                yield line, spans


LTR_CHAR = re.compile(r"[A-Za-z0-9]")
# Signs that travel with a number or English word: 100%, 1,250, 12/05, +972.
LTR_JOINER = re.compile(r"[%.,/:\-+]")
# The David font (Word's Hebrew default) maps nun to this private-use character.
DAVID_NUN = ""


def _centre(c: dict) -> tuple[float, float]:
    return (c["bbox"][0] + c["bbox"][2]) / 2, (c["bbox"][1] + c["bbox"][3]) / 2


def read_chars(chars: list[dict], rtl: bool) -> str | None:
    """The text as a person would type it, rebuilt from where each letter sits on the page.

    PDFs store Hebrew in all sorts of orders, but the letters' positions do not lie: read
    a Hebrew line right to left, then turn numbers and English back to left to right.
    Several lines are read top to bottom. Returns None when a letter cannot be identified.
    """
    chars = [c for c in chars if c["c"]]
    if not chars:
        return None
    rows: list[list[dict]] = []
    for c in sorted(chars, key=lambda c: c["origin"][1]):
        if rows and abs(rows[-1][0]["origin"][1] - c["origin"][1]) < c["size"] * 0.5:
            rows[-1].append(c)
        else:
            rows.append([c])
    lines = []
    for row in rows:
        line = _read_row(row, rtl)
        if line is None:
            return None
        lines.append(line)
    text = re.sub(r"\s+", " ", " ".join(lines)).strip()
    return text or None


def _read_row(row: list[dict], rtl: bool) -> str | None:
    letters: list[str] = []
    prev = None
    for c in sorted(row, key=lambda c: _centre(c)[0], reverse=rtl):
        ch = c["c"]
        if rtl and ch == DAVID_NUN:
            ch = "נ"
        if UNREADABLE.search(ch):
            return None
        if ch.isspace():
            ch = " "
        if prev is not None and ch != " " and letters[-1] != " ":
            gap = (prev["bbox"][0] - c["bbox"][2]) if rtl else (c["bbox"][0] - prev["bbox"][2])
            if gap > c["size"] * 0.2:
                letters.append(" ")
        letters.append(ch)
        prev = c
    if rtl:
        letters = _unflip_ltr_runs(letters)
    return "".join(letters)


def _unflip_ltr_runs(letters: list[str]) -> list[str]:
    """In a line read right to left, put numbers and English back in their own order."""
    out: list[str] = []
    i = 0
    while i < len(letters):
        if not LTR_CHAR.match(letters[i]):
            out.append(letters[i])
            i += 1
            continue
        j = i
        while j < len(letters) and (
            LTR_CHAR.match(letters[j])
            or (LTR_JOINER.match(letters[j]) and j + 1 < len(letters) and LTR_CHAR.match(letters[j + 1]))
            or (letters[j] == " " and j + 1 < len(letters)
                and re.match(r"[A-Za-z]", letters[j + 1]) and re.match(r"[A-Za-z]", letters[j - 1]))
        ):
            j += 1
        run = list(reversed(letters[i:j]))
        # Read right to left, the '%' of "100%" comes before its digits; keep it after them.
        if out and out[-1] in "%":
            out.pop()
            run.append("%")
        out.extend(run)
        i = j
    return out


def _hebrew_page(spans: list[dict]) -> bool:
    text = "".join(s["text"] for s in spans)
    return len(HEBREW.findall(text)) > len(re.findall(r"[A-Za-z]", text))


def _selection_from(spans: list[dict], rect: pymupdf.Rect, area: pymupdf.Rect | None = None,
                    hebrew_page: bool = False) -> Selection:
    main = max(spans, key=lambda s: len(s["text"].strip()))
    rtl = any(has_hebrew(s["text"]) for s in spans)
    latin = any(re.search(r"[A-Za-z]", s["text"]) for s in spans)
    # Hebrew lines up on the right, English on the left; a bare number follows the page.
    anchor_right = rtl or (not latin and hebrew_page)
    chars = [
        {**c, "size": s["size"]}
        for s in spans
        for c in s["chars"]
        if area is None or area.contains(pymupdf.Point(*_centre(c)))
    ]
    text = read_chars(chars, rtl)
    bold = bool(main["flags"] & 16) or "bold" in main["font"].lower()
    family = DEFAULT_FAMILY
    match = match_font(spans)
    if match:
        family, bold = match
    baseline = main["chars"][0]["origin"][1] if main.get("chars") else None
    return Selection(rect, text, round(main["size"], 1), main["color"], bold, rtl, family, baseline,
                     anchor_right)


def line_at(page: pymupdf.Page, x: float, y: float, slack: float = 2) -> Selection | None:
    """The text line under a click, or None when the click is not on text."""
    point = pymupdf.Point(x, y)
    pieces = [(pymupdf.Rect(s["bbox"]), s) for _line, spans in _spans(page) for s in spans]
    hit = next(
        (p for p in pieces
         if pymupdf.Rect(p[0].x0 - slack, p[0].y0 - slack, p[0].x1 + slack, p[0].y1 + slack).contains(point)),
        None,
    )
    if hit is None:
        return None
    # The PDF's own "lines" often join a label and its value; group by spacing instead,
    # growing from the clicked piece to neighbours on the same row that nearly touch it.
    rect = pymupdf.Rect(hit[0])
    mid = (rect.y0 + rect.y1) / 2
    max_gap = hit[1]["size"] * 0.8
    row = [p for p in pieces if p[0].y0 < mid < p[0].y1]
    chosen = [hit]
    changed = True
    while changed:
        changed = False
        for p in row:
            if p in chosen:
                continue
            gap = max(p[0].x0 - rect.x1, rect.x0 - p[0].x1)
            if gap < max_gap:
                rect |= p[0]
                chosen.append(p)
                changed = True
    return _selection_from([s for _r, s in chosen], rect,
                           hebrew_page=_hebrew_page([s for _r, s in pieces]))


def selection_in(page: pymupdf.Page, area: pymupdf.Rect) -> Selection | None:
    """The text inside a dragged rectangle, or None when there is none."""
    area = pymupdf.Rect(area).normalize()
    found = []
    everything = []
    for _line, spans in _spans(page):
        for s in spans:
            everything.append(s)
            r = pymupdf.Rect(s["bbox"])
            if r.intersects(area):
                found.append((r, s))
    if not found:
        return None
    spans = [s for _, s in found]
    # Only the letters inside the box are removed, so read just those.
    tight = pymupdf.Rect(found[0][0])
    for r, _ in found:
        tight |= r
    tight &= area
    return _selection_from(spans, tight, area, hebrew_page=_hebrew_page(everything))


def _css(size: float, color: int, family: str, bold: bool) -> str:
    font = font_file(family, bold)
    return (
        f"@font-face {{font-family: edit; src: url({font});}}"
        # In PyMuPDF's HTML boxes 1px is one PDF point, so px matches the original size.
        f"body {{font-family: edit; font-size: {size}px; color: #{color:06x}; margin: 0;}}"
        f" p {{margin: 0;}}"
    )


def _html(text: str, rtl: bool) -> str:
    # Alignment is not set here: replace_text measures the text and moves it into place.
    return f'<p dir="{"rtl" if rtl else "ltr"}">{html.escape(text)}</p>'


def _measure(width: float, height: float, text: str, css: str, rtl: bool):
    """Where the text lands inside a box at (0, 0): its bounding box and baseline."""
    scratch = pymupdf.open()
    try:
        page = scratch.new_page(width=width, height=height)
        page.insert_htmlbox(
            pymupdf.Rect(0, 0, width, height), _html(text, rtl), css=css,
            archive=pymupdf.Archive(str(FONTS_DIR)), scale_low=1,
        )
        box, baseline = None, None
        for _line, spans in _spans(page):
            for sp in spans:
                r = pymupdf.Rect(sp["bbox"])
                box = r if box is None else box | r
                if baseline is None:
                    baseline = sp["chars"][0]["origin"][1]
        return box, baseline
    finally:
        scratch.close()


def replace_text(page: pymupdf.Page, sel: Selection, new_text: str, size: float | None = None,
                 bold: bool | None = None, family: str | None = None) -> None:
    """Remove the text inside sel.rect and write new_text where it was."""
    size = size or sel.size
    bold = sel.bold if bold is None else bold
    css = _css(size, sel.color, family or sel.family, bold)
    new_text = new_text.strip()
    # Numbers typed into a Hebrew line stay anchored to the right like the line was.
    rtl = has_hebrew(new_text) or (sel.anchor_right and not re.search(r"[A-Za-z]", new_text))
    rect = pymupdf.Rect(sel.rect)

    # Remove only the text; keep backgrounds, table lines and pictures as they are.
    page.add_redact_annot(rect, fill=False)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
        text=pymupdf.PDF_REDACT_TEXT_REMOVE,
    )
    if not new_text:
        return

    page_rect = page.rect
    if rtl:
        box = pymupdf.Rect(page_rect.x0 + PAGE_MARGIN, 0, rect.x1, 0)
    else:
        box = pymupdf.Rect(rect.x0, 0, page_rect.x1 - PAGE_MARGIN, 0)
    if box.width < 5:
        box = pymupdf.Rect(page_rect.x0 + PAGE_MARGIN, 0, page_rect.x1 - PAGE_MARGIN, 0)
    line_height = size * 3

    measured, measured_base = _measure(box.width, line_height, new_text, css, rtl)
    if measured is None:
        raise EditError("לא הצלחתי לכתוב את הטקסט החדש")
    if measured.height > size * 1.8:  # it wrapped onto a second line
        raise EditError("הטקסט החדש ארוך מדי לשורה הזאת")
    # Line the new text up with the old one: same edge, letters on the same baseline.
    dx = (rect.x1 - (box.x0 + measured.x1)) if rtl else (rect.x0 - (box.x0 + measured.x0))
    if sel.baseline is not None and measured_base is not None:
        dy = sel.baseline - measured_base
    else:
        dy = (rect.y0 + rect.y1) / 2 - (measured.y0 + measured.y1) / 2
    target = pymupdf.Rect(box.x0 + dx, dy, box.x1 + dx, dy + line_height)

    page.insert_htmlbox(
        target,
        _html(new_text, rtl),
        css=css,
        archive=pymupdf.Archive(str(FONTS_DIR)),
        scale_low=1,
    )


def output_path_for(source: Path) -> Path:
    candidate = source.with_name(f"{source.stem} ({SUFFIX}).pdf")
    n = 2
    while candidate.exists():
        candidate = source.with_name(f"{source.stem} ({SUFFIX} {n}).pdf")
        n += 1
    return candidate


def save_copy(doc: pymupdf.Document, source: Path, output: Path | None = None) -> Path:
    """Save next to the source under a new name, or over an earlier edited copy.

    The source itself is never overwritten.
    """
    output = Path(output) if output else output_path_for(Path(source))
    if output.resolve() == Path(source).resolve():
        raise ValueError("refusing to overwrite the source")
    try:
        doc.save(output, garbage=3, deflate=True)
    except PermissionError as exc:
        raise EditError("אין הרשאה לשמור בתיקייה של הקובץ") from exc
    except Exception as exc:
        raise EditError("השמירה נכשלה") from exc
    return output
