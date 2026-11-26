import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from compress import (  # noqa: E402
    LEVELS,
    CompressError,
    compress_pdf,
    human_size,
    output_path_for,
)

TEXT = "Invoice number 12345"


def make_photo_pdf(path: Path, pages: int = 2, password: str | None = None) -> None:
    """A PDF with a line of text and a large, noisy, photo-like image per page."""
    doc = pymupdf.open()
    for i in range(pages):
        w, h = 1600, 2200
        noise = os.urandom(w * h // 16)
        # smooth-ish blocks so it compresses like a photo rather than pure noise
        samples = bytearray(w * h * 3)
        for y in range(h):
            row = (y // 4) * (w // 4)
            for x in range(0, w, 4):
                v = noise[(row + x // 4) % len(noise)]
                base = (y * w + x) * 3
                samples[base : base + 12] = bytes([v, (v + x) % 256, (v + y) % 256]) * 4
        pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, bytes(samples), False)
        page = doc.new_page(width=595, height=842)
        page.insert_image(pymupdf.Rect(40, 100, 555, 800), pixmap=pix)
        page.insert_text((50, 60), f"{TEXT} page {i + 1}", fontsize=14)
    if password:
        doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)
    else:
        doc.save(path)
    doc.close()


def make_text_pdf(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 60), TEXT)
    doc.save(path, garbage=4, deflate=True)
    doc.close()


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CompressTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name) / "תיקייה עם רווחים"
        self.dir.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_levels(self):
        self.assertEqual(LEVELS, {"light": (200, 85), "normal": (150, 70), "strong": (96, 50)})

    def test_shrinks_and_keeps_text_and_source(self):
        src = self.dir / "חשבונית.pdf"
        make_photo_pdf(src)
        before_hash = sha(src)

        res = compress_pdf(src, "normal")

        self.assertEqual(res.output, self.dir / "חשבונית (מכווץ).pdf")
        self.assertTrue(res.output.exists())
        self.assertEqual(res.before, src.stat().st_size)
        self.assertEqual(res.after, res.output.stat().st_size)
        self.assertLess(res.after, res.before * 0.7)
        self.assertFalse(res.signed)
        self.assertEqual(sha(src), before_hash)
        with pymupdf.open(res.output) as out:
            self.assertEqual(out.page_count, 2)
            self.assertIn(TEXT, out[0].get_text())
        # no temp files left behind
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()),
                         ["חשבונית (מכווץ).pdf", "חשבונית.pdf"])

    def test_strong_is_smaller_than_light(self):
        src = self.dir / "a.pdf"
        make_photo_pdf(src, pages=1)
        light = compress_pdf(src, "light")
        strong = compress_pdf(src, "strong")
        self.assertLess(strong.after, light.after)

    def test_name_collision_gets_a_number(self):
        src = self.dir / "a.pdf"
        src.write_bytes(b"x")
        self.assertEqual(output_path_for(src).name, "a (מכווץ).pdf")
        (self.dir / "a (מכווץ).pdf").write_bytes(b"x")
        self.assertEqual(output_path_for(src).name, "a (מכווץ 2).pdf")
        (self.dir / "a (מכווץ 2).pdf").write_bytes(b"x")
        self.assertEqual(output_path_for(src).name, "a (מכווץ 3).pdf")

    def test_already_small_saves_nothing(self):
        first = self.dir / "a.pdf"
        make_photo_pdf(first, pages=1)
        src = compress_pdf(first, "strong").output
        res = compress_pdf(src, "strong")
        self.assertIsNone(res.output)
        self.assertEqual(res.after, res.before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["a (מכווץ).pdf", "a.pdf"])

    def test_password_protected(self):
        src = self.dir / "locked.pdf"
        make_photo_pdf(src, pages=1, password="secret")
        with self.assertRaises(CompressError) as ctx:
            compress_pdf(src)
        self.assertIn("סיסמה", str(ctx.exception))
        self.assertEqual([p.name for p in self.dir.iterdir()], ["locked.pdf"])

    def test_not_a_pdf(self):
        src = self.dir / "fake.pdf"
        src.write_bytes(b"this is not a pdf at all")
        with self.assertRaises(CompressError):
            compress_pdf(src)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["fake.pdf"])

    def test_signed_pdf_is_flagged(self):
        src = self.dir / "signed.pdf"
        doc = pymupdf.open()
        make_photo_pdf(src, pages=1)
        doc = pymupdf.open(src)
        doc.xref_set_key(doc.pdf_catalog(), "AcroForm", "<</SigFlags 3/Fields[]>>")
        marked = self.dir / "signed2.pdf"
        doc.save(marked)
        doc.close()
        res = compress_pdf(marked)
        self.assertTrue(res.signed)
        self.assertIsNotNone(res.output)

    def test_image_file_renamed_to_pdf_is_rejected(self):
        src = self.dir / "photo.pdf"
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
        pix.clear_with(200)
        src.write_bytes(pix.tobytes("png"))
        with self.assertRaises(CompressError):
            compress_pdf(src)

    def test_missing_file(self):
        with self.assertRaises(CompressError):
            compress_pdf(self.dir / "nope.pdf")

    def test_unknown_level(self):
        src = self.dir / "a.pdf"
        make_text_pdf(src)
        with self.assertRaises(ValueError):
            compress_pdf(src, "extreme")

    def test_human_size(self):
        self.assertEqual(human_size(512), "512 B")
        self.assertEqual(human_size(1536), "1.5 KB")
        self.assertEqual(human_size(8_800_000), "8.4 MB")


if __name__ == "__main__":
    unittest.main()
