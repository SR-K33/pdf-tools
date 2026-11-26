import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from edit_text import (  # noqa: E402
    EditError,
    line_at,
    open_pdf,
    output_path_for,
    read_chars,
    replace_text,
    save_copy,
    selection_in,
)

FONTS = pymupdf.Archive("C:/Windows/Fonts")


def write(page, rect, text, font="david.ttf", size=12, rtl=True):
    css = (f"@font-face {{font-family: f; src: url({font});}}"
           f" body {{font-family: f; font-size: {size}px; margin: 0;}} p {{margin: 0;}}")
    page.insert_htmlbox(pymupdf.Rect(rect), f'<p dir="{"rtl" if rtl else "ltr"}">{text}</p>',
                        css=css, archive=FONTS)


def make_form(path: Path, password: str | None = None) -> None:
    """A small Hebrew form: labels on the right, values a gap to their left."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(300, 90, 400, 110), color=(0, 0, 0), fill=(0.9, 0.9, 0.6))
    write(page, (480, 95, 560, 115), "מיקום:", font="davidbd.ttf")
    write(page, (300, 95, 400, 115), "משרד ראשי")
    write(page, (480, 135, 560, 155), "היקף:", font="davidbd.ttf")
    write(page, (300, 135, 400, 155), "100%")
    write(page, (40, 200, 300, 220), "Invoice 12345", font="arial.ttf", rtl=False)
    kwargs = {}
    if password:
        kwargs = dict(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)
    doc.save(path, **kwargs)


def text_of(page) -> str:
    # David's nun reads back as a private-use character; the tool itself handles that.
    return " ".join(page.get_text("text").replace("", "נ").split())


def laid_out(visual: str, size: float = 10, y: float = 100) -> list[dict]:
    """Fake letters placed left to right exactly as they appear on the page."""
    chars = []
    for i, ch in enumerate(visual):
        x = 100 + i * size * 0.5
        chars.append({"c": ch, "bbox": (x, y - size, x + size * 0.5, y), "origin": (x, y), "size": size})
    return chars


class ReadCharsTests(unittest.TestCase):
    """Text is rebuilt from what the page shows, whatever order the file stores it in."""

    def test_hebrew_with_trailing_colon(self):
        # On the page: ":שם התפקיד" seen left to right is "דיקפתה םש:" reversed.
        self.assertEqual(read_chars(laid_out(":דיקפתה םש"), rtl=True), "שם התפקיד:")

    def test_number_inside_hebrew(self):
        self.assertEqual(read_chars(laid_out(".הרשמ 100%"), rtl=True), "100% משרה.")
        self.assertEqual(read_chars(laid_out("ח\"ש 1,250 :םוכס"), rtl=True), 'סכום: 1,250 ש"ח')

    def test_english_inside_hebrew(self):
        self.assertEqual(read_chars(laid_out("PMO יבר"), rtl=True), "רבי PMO")

    def test_david_nun_is_read_as_nun(self):
        # "מנהל" seen left to right, with David's nun stored as a private-use character.
        self.assertEqual(read_chars(laid_out("להמ"), rtl=True), "מנהל")

    def test_english_line(self):
        self.assertEqual(read_chars(laid_out("Invoice 12345"), rtl=False), "Invoice 12345")

    def test_two_lines_top_to_bottom(self):
        chars = laid_out("ןושאר", y=100) + laid_out("ינש", y=120)
        self.assertEqual(read_chars(chars, rtl=True), "ראשון שני")

    def test_unknown_letter_gives_none(self):
        self.assertIsNone(read_chars(laid_out("ab�"), rtl=False))


class EditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.src = self.dir / "טופס.pdf"
        make_form(self.src)

    def tearDown(self):
        self.tmp.cleanup()

    def test_click_selects_value_without_its_label(self):
        doc = open_pdf(self.src)
        sel = line_at(doc[0], 350, 105)
        self.assertEqual(sel.text, "משרד ראשי")
        self.assertEqual(sel.family, "David")
        self.assertFalse(sel.bold)
        self.assertLess(sel.rect.x1, 470)
        doc.close()

    def test_bold_label_is_recognised(self):
        doc = open_pdf(self.src)
        sel = line_at(doc[0], 540, 105)
        self.assertEqual(sel.text, "מיקום:")
        self.assertTrue(sel.bold)
        doc.close()

    def test_click_on_empty_space_selects_nothing(self):
        doc = open_pdf(self.src)
        self.assertIsNone(line_at(doc[0], 200, 500))
        doc.close()

    def test_replace_keeps_label_and_background(self):
        doc = open_pdf(self.src)
        page = doc[0]
        drawings_before = len(page.get_drawings())
        sel = line_at(page, 350, 105)
        replace_text(page, sel, "סניף צפון")
        text = text_of(page)
        self.assertIn("סניף צפון", text)
        self.assertNotIn("משרד ראשי", text)
        self.assertIn("מיקום:", text)
        self.assertEqual(len(page.get_drawings()), drawings_before)
        # The new text ends where the old one did (right edge for Hebrew).
        new = line_at(page, sel.rect.x1 - 5, 105)
        self.assertAlmostEqual(new.rect.x1, sel.rect.x1, delta=1)
        self.assertAlmostEqual(new.baseline, sel.baseline, delta=0.5)
        self.assertEqual(new.family, "David")
        doc.close()

    def test_number_in_hebrew_line_stays_right_aligned(self):
        doc = open_pdf(self.src)
        page = doc[0]
        sel = line_at(page, 390, 145)
        replace_text(page, sel, "50%")
        new = line_at(page, sel.rect.x1 - 3, 145)
        self.assertEqual(new.text, "50%")
        self.assertAlmostEqual(new.rect.x1, sel.rect.x1, delta=1)
        doc.close()

    def test_english_stays_left_aligned(self):
        doc = open_pdf(self.src)
        page = doc[0]
        sel = line_at(page, 50, 210)
        self.assertEqual(sel.text, "Invoice 12345")
        replace_text(page, sel, "Invoice 99")
        new = line_at(page, sel.rect.x0 + 3, 210)
        self.assertEqual(new.text, "Invoice 99")
        self.assertAlmostEqual(new.rect.x0, sel.rect.x0, delta=1)
        doc.close()

    def test_empty_text_just_deletes(self):
        doc = open_pdf(self.src)
        page = doc[0]
        replace_text(page, line_at(page, 350, 105), "")
        self.assertNotIn("משרד", text_of(page))
        doc.close()

    def test_too_long_text_is_refused(self):
        doc = open_pdf(self.src)
        page = doc[0]
        with self.assertRaises(EditError):
            replace_text(page, line_at(page, 350, 105), "מילה " * 200)
        doc.close()

    def test_drag_selects_one_word(self):
        doc = open_pdf(self.src)
        page = doc[0]
        # "ראשי" is the left word of the right-to-left phrase "משרד ראשי".
        word = next(w for w in page.get_text("words") if w[4] == "ראשי")
        sel = selection_in(page, pymupdf.Rect(word[:4]) + (-1, 0, 1, 0))
        self.assertEqual(sel.text, "ראשי")
        doc.close()

    def test_save_copy_leaves_original_untouched(self):
        digest = hashlib.sha256(self.src.read_bytes()).hexdigest()
        doc = open_pdf(self.src)
        replace_text(doc[0], line_at(doc[0], 350, 105), "סניף צפון")
        out = save_copy(doc, self.src)
        doc.close()
        self.assertEqual(out.name, "טופס (ערוך).pdf")
        self.assertEqual(hashlib.sha256(self.src.read_bytes()).hexdigest(), digest)
        reopened = pymupdf.open(out)
        self.assertIn("סניף צפון", text_of(reopened[0]))
        reopened.close()

    def test_second_copy_gets_a_new_name(self):
        output_path_for(self.src).write_bytes(b"x")
        self.assertEqual(output_path_for(self.src).name, "טופס (ערוך 2).pdf")

    def test_password_file_is_refused(self):
        locked = self.dir / "נעול.pdf"
        make_form(locked, password="1234")
        with self.assertRaises(EditError):
            open_pdf(locked)

    def test_missing_file(self):
        with self.assertRaises(EditError):
            open_pdf(self.dir / "אין.pdf")


if __name__ == "__main__":
    unittest.main()
