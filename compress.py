"""Shrink PDF files locally. No network access, the source file is never changed."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pymupdf

# level -> (target dpi for images, JPEG quality)
LEVELS: dict[str, tuple[int, int]] = {
    "light": (200, 85),
    "normal": (150, 70),
    "strong": (96, 50),
}

SUFFIX = "מכווץ"
# A result that saves less than this is not worth a second file.
MIN_GAIN = 0.02


class CompressError(Exception):
    """The message is in Hebrew and is shown to the user as is."""


@dataclass
class Result:
    source: Path
    output: Path | None  # None when the result was not smaller, so nothing was saved
    before: int
    after: int
    signed: bool  # the source carried a digital signature, which the copy invalidates


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def output_path_for(source: Path) -> Path:
    candidate = source.with_name(f"{source.stem} ({SUFFIX}).pdf")
    n = 2
    while candidate.exists():
        candidate = source.with_name(f"{source.stem} ({SUFFIX} {n}).pdf")
        n += 1
    return candidate


def compress_pdf(source: Path, level: str = "normal") -> Result:
    if level not in LEVELS:
        raise ValueError(f"unknown level: {level}")
    source = Path(source)
    if not source.is_file():
        raise CompressError("הקובץ לא נמצא")
    before = source.stat().st_size

    try:
        doc = pymupdf.open(source)
    except Exception as exc:
        raise CompressError("הקובץ פגום או שהוא לא קובץ PDF") from exc

    tmp_name = None
    try:
        if not doc.is_pdf:
            raise CompressError("זה לא קובץ PDF")
        if doc.needs_pass:
            raise CompressError("הקובץ מוגן בסיסמה, אי אפשר לכווץ אותו")

        signed = doc.get_sigflags() > 0
        dpi, quality = LEVELS[level]

        try:
            doc.rewrite_images(dpi_threshold=dpi + 25, dpi_target=dpi, quality=quality)
            fd, tmp_name = tempfile.mkstemp(suffix=".tmp", dir=source.parent)
            os.close(fd)
            doc.save(tmp_name, garbage=4, deflate=True, use_objstms=1)
        except PermissionError as exc:
            raise CompressError("אין הרשאה לשמור בתיקייה של הקובץ") from exc
        except CompressError:
            raise
        except Exception as exc:
            raise CompressError("הכיווץ נכשל, ייתכן שהקובץ פגום") from exc

        after = os.path.getsize(tmp_name)
        if after > before * (1 - MIN_GAIN):
            return Result(source, None, before, before, signed)

        output = output_path_for(source)
        os.replace(tmp_name, output)
        tmp_name = None
        return Result(source, output, before, after, signed)
    finally:
        doc.close()
        if tmp_name and os.path.exists(tmp_name):
            os.remove(tmp_name)
