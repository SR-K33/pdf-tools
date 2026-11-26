# PDF Compress Implementation Plan

**Goal:** A local, offline Windows tool that shrinks PDF files, opened from a desktop icon.

**Architecture:** `compress.py` holds all PDF logic with no UI. `app.pyw` is a thin tkinter window that calls it on a worker thread. A desktop shortcut runs `app.pyw` with the folder's own `.venv`.

**Tech Stack:** Python 3.14, PyMuPDF 2.1, tkinter, unittest (stdlib).

**Spec:** `docs/design.md`

## Global Constraints
- No network access anywhere in the code.
- The source file is never modified or deleted.
- Output name: `<stem> (מכווץ).pdf`, then `<stem> (מכווץ 2).pdf`, ...
- Levels: light 200 dpi / q85, normal 150 dpi / q70, strong 96 dpi / q50.
- All user-facing text in Hebrew.

## Review Focus
1. Password-protected PDF → clear Hebrew message, no output file.
2. File that is not a PDF or is corrupted → clear message, no crash.
3. Hebrew file names and folders with spaces → work.
4. Already-small PDF → no output file, message says so.
5. Digitally signed PDF → output is written, result carries a warning.

## Task 1: Compression core
**Files:** `compress.py`, `tests/test_compress.py`

**Produces:**
- `LEVELS: dict[str, tuple[int, int]]` — keys `"light" | "normal" | "strong"` → (dpi, quality)
- `class CompressError(Exception)` — message is Hebrew, shown to the user as is
- `@dataclass Result: source: Path; output: Path | None; before: int; after: int; signed: bool` (`output is None` when nothing was saved)
- `compress_pdf(source: Path, level: str = "normal") -> Result`
- `output_path_for(source: Path) -> Path`
- `human_size(n: int) -> str`

Steps: write tests (shrinks image PDF, text survives, source untouched, Hebrew name, name collision, encrypted, not a PDF, not-smaller, signed flag) → see them fail → implement → see them pass.

## Task 2: Window
**Files:** `app.pyw`

**Consumes:** everything from Task 1.

Window: level radio buttons, "בחר קבצים" button, results area, "פתח תיקייה" button. Files passed on the command line (dropped on the icon) start compressing at once. Work runs on a thread; UI updates via `after`.

Verify: launch it, compress a file through it, look at a screenshot.

## Task 3: Desktop shortcut
Create `כיווץ PDF.lnk` on the desktop → `.venv\Scripts\pythonw.exe "app.pyw"`. Verify the target resolves and launches.
