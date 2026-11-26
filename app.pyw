"""Window for the PDF compressor. Everything runs on this computer; nothing is sent anywhere."""

from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))

from compress import CompressError, compress_pdf, human_size  # noqa: E402

LEVEL_CHOICES = [
    ("light", "קל", "כמעט בלי שינוי באיכות"),
    ("normal", "רגיל", "מתאים לרוב הקבצים"),
    ("strong", "חזק", "הכי קטן, תמונות פחות חדות"),
]

def rtl(text: str) -> str:
    """Force right-to-left layout for a line that mixes Hebrew with Latin or punctuation."""
    return f"‫{text}‬"


FONT = ("Segoe UI", 11)
FONT_SMALL = ("Segoe UI", 9)
FONT_TITLE = ("Segoe UI Semibold", 16)


class App:
    def __init__(self, root: tk.Tk, initial_files: list[Path]):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.busy = False
        self.last_folder: Path | None = None
        self.level = tk.StringVar(value="normal")

        root.title("כיווץ PDF")
        scale = root.winfo_fpixels("1i") / 96
        root.geometry(f"{int(860 * scale)}x{int(520 * scale)}")
        root.minsize(int(760 * scale), int(420 * scale))
        root.configure(padx=18, pady=14)

        style = ttk.Style()
        style.configure(".", font=FONT)
        style.configure("Treeview", rowheight=int(26 * scale), font=FONT)
        style.configure("Treeview.Heading", font=FONT)
        style.configure("Big.TButton", font=("Segoe UI Semibold", 12), padding=(18, 8))

        ttk.Label(root, text=rtl("כיווץ PDF"), font=FONT_TITLE, anchor="e").pack(fill="x")
        ttk.Label(
            root,
            text=rtl("הקבצים נשארים במחשב שלך. שום דבר לא נשלח לאינטרנט."),
            font=FONT_SMALL,
            foreground="#555",
            anchor="e",
        ).pack(fill="x", pady=(0, 12))

        levels = ttk.Frame(root)
        levels.pack(fill="x")
        ttk.Label(levels, text=rtl("רמת כיווץ:"), anchor="e").pack(side="right", padx=(10, 0))
        self.level_hint = ttk.Label(levels, font=FONT_SMALL, foreground="#555", anchor="w")
        for key, name, _hint in LEVEL_CHOICES:
            ttk.Radiobutton(
                levels, text=name, value=key, variable=self.level, command=self._show_hint
            ).pack(side="right", padx=8)
        self.level_hint.pack(side="right", padx=12)
        self._show_hint()

        buttons = ttk.Frame(root)
        buttons.pack(fill="x", pady=14)
        self.pick_button = ttk.Button(
            buttons, text="בחר קבצים", style="Big.TButton", command=self.pick_files
        )
        self.pick_button.pack(side="right")
        self.folder_button = ttk.Button(
            buttons, text="פתח את התיקייה", command=self.open_folder, state="disabled"
        )
        self.folder_button.pack(side="right", padx=10)

        # Columns run right to left, so the file name sits on the right.
        columns = ("status", "saved", "after", "before", "name")
        self.table = ttk.Treeview(root, columns=columns, show="headings", height=8)
        for col, title, width, anchor in [
            ("name", "קובץ", 280, "e"),
            ("before", "לפני", 95, "center"),
            ("after", "אחרי", 95, "center"),
            ("saved", "חיסכון", 75, "center"),
            ("status", "מצב", 260, "e"),
        ]:
            self.table.heading(col, text=title, anchor=anchor)
            self.table.column(
                col, width=int(width * scale), anchor=anchor, stretch=col in ("name", "status")
            )
        self.table.pack(fill="both", expand=True)

        self.status = ttk.Label(root, text=rtl("בחר קבצי PDF כדי להתחיל."), anchor="e")
        self.status.pack(fill="x", pady=(10, 0))
        self.note = ttk.Label(root, text="", font=FONT_SMALL, foreground="#a05a00", anchor="e")
        self.note.pack(fill="x")

        root.after(100, self._drain)
        if initial_files:
            self.start(initial_files)

    def _show_hint(self):
        for key, _name, hint in LEVEL_CHOICES:
            if key == self.level.get():
                self.level_hint.configure(text=rtl(hint))

    def pick_files(self):
        names = filedialog.askopenfilenames(
            title="בחר קבצי PDF", filetypes=[("PDF", "*.pdf")], parent=self.root
        )
        if names:
            self.start([Path(n) for n in names])

    def open_folder(self):
        if self.last_folder and self.last_folder.is_dir():
            os.startfile(self.last_folder)

    def start(self, files: list[Path]):
        if self.busy:
            return
        self.busy = True
        self.pick_button.configure(state="disabled")
        self.note.configure(text="")
        self.table.delete(*self.table.get_children())
        rows = [
            self.table.insert("", "end", values=(rtl("ממתין"), "", "", "", rtl(f.name))) for f in files
        ]
        threading.Thread(
            target=self._work, args=(files, rows, self.level.get()), daemon=True
        ).start()

    def _work(self, files: list[Path], rows: list[str], level: str):
        saved_any = False
        signed_any = False
        for i, (f, row) in enumerate(zip(files, rows), 1):
            self.events.put(("status", f"מכווץ קובץ {i} מתוך {len(files)}"))
            self.events.put(("row", row, ("מכווץ עכשיו", "", "", "", f.name)))
            try:
                res = compress_pdf(f, level)
            except CompressError as exc:
                self.events.put(("row", row, (str(exc), "", "", "", f.name)))
                continue
            except Exception:
                self.events.put(("row", row, ("משהו השתבש בקובץ הזה", "", "", "", f.name)))
                continue
            before = human_size(res.before)
            if res.output is None:
                self.events.put(("row", row, ("כבר קטן, לא נשמר קובץ", "", before, before, f.name)))
                continue
            saved_any = True
            signed_any = signed_any or res.signed
            percent = f"{round(100 * (1 - res.after / res.before))}%"
            self.events.put(
                ("row", row, ("נשמר ליד המקור", percent, human_size(res.after), before, f.name))
            )
            self.events.put(("folder", res.output.parent))
        self.events.put(("done", saved_any, signed_any))

    def _drain(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "status":
                    self.status.configure(text=rtl(event[1]))
                elif kind == "row":
                    status, saved, after, before, name = event[2]
                    self.table.item(
                        event[1], values=(rtl(status), saved, after, before, rtl(name))
                    )
                elif kind == "folder":
                    self.last_folder = event[1]
                    self.folder_button.configure(state="normal")
                elif kind == "done":
                    self.busy = False
                    self.pick_button.configure(state="normal")
                    _, saved_any, signed_any = event
                    self.status.configure(
                        text=rtl(
                            "סיימתי. הקבצים המכווצים נשמרו ליד המקוריים, והמקוריים לא השתנו."
                            if saved_any
                            else "סיימתי. לא נשמרו קבצים חדשים."
                        )
                    )
                    if signed_any:
                        self.note.configure(
                            text=rtl(
                                "שים לב: קובץ עם חתימה דיגיטלית מאבד את תוקף החתימה בעותק המכווץ."
                            )
                        )
        except queue.Empty:
            pass
        self.root.after(100, self._drain)


def main():
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root, [Path(a) for a in sys.argv[1:]])
    # Come to the front once, so the window is not hidden behind whatever was open.
    root.lift()
    root.attributes("-topmost", True)
    root.after(400, lambda: root.attributes("-topmost", False))
    root.mainloop()


if __name__ == "__main__":
    main()
