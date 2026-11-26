"""Window for changing text in a PDF. Everything runs on this computer; nothing is sent anywhere."""

from __future__ import annotations

import base64
import os
import re
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pymupdf  # noqa: E402

from edit_text import (  # noqa: E402
    EditError,
    Selection,
    available_families,
    is_signed,
    line_at,
    open_pdf,
    replace_text,
    save_copy,
    selection_in,
)

FONT = ("Segoe UI", 11)
FONT_SMALL = ("Segoe UI", 9)
FONT_TITLE = ("Segoe UI Semibold", 16)
HIGHLIGHT = "#1a73e8"
BIDI_MARKS = re.compile(r"[‎‏‪-‮]")
UNDO_LIMIT = 30


def rtl(text: str) -> str:
    """Force right-to-left layout for a line that mixes Hebrew with Latin or punctuation."""
    return f"‫{text}‬"


class Editor:
    def __init__(self, root: tk.Tk, initial: Path | None):
        self.root = root
        self.doc: pymupdf.Document | None = None
        self.source: Path | None = None
        self.saved_to: Path | None = None
        self.page_no = 0
        self.zoom = 1.0
        self.image: tk.PhotoImage | None = None
        self.undo: list[bytes] = []
        self.dirty = False
        self.sel: Selection | None = None
        self.drag_start: tuple[float, float] | None = None

        root.title("עריכת PDF")
        scale = root.winfo_fpixels("1i") / 96
        self.scale = scale
        root.geometry(f"{int(1000 * scale)}x{int(820 * scale)}")
        root.minsize(int(800 * scale), int(600 * scale))
        root.configure(padx=14, pady=10)
        root.protocol("WM_DELETE_WINDOW", self.close)

        style = ttk.Style()
        style.configure(".", font=FONT)
        style.configure("Big.TButton", font=("Segoe UI Semibold", 12), padding=(16, 6))

        ttk.Label(root, text=rtl("עריכת PDF"), font=FONT_TITLE, anchor="e").pack(fill="x")
        ttk.Label(
            root,
            text=rtl("הקבצים נשארים במחשב שלך. שום דבר לא נשלח לאינטרנט. הקובץ המקורי לא משתנה."),
            font=FONT_SMALL, foreground="#555", anchor="e",
        ).pack(fill="x", pady=(0, 8))

        # Toolbar, laid out from the right.
        bar = ttk.Frame(root)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Button(bar, text="פתח קובץ", style="Big.TButton", command=self.pick_file).pack(side="right")
        self.save_button = ttk.Button(bar, text="שמור", command=self.save, state="disabled")
        self.save_button.pack(side="right", padx=(10, 0))
        self.undo_button = ttk.Button(bar, text="בטל שינוי אחרון", command=self.undo_last, state="disabled")
        self.undo_button.pack(side="right", padx=(10, 0))
        self.folder_button = ttk.Button(bar, text="פתח את התיקייה", command=self.open_folder, state="disabled")
        self.folder_button.pack(side="right", padx=(10, 0))

        nav = ttk.Frame(bar)
        nav.pack(side="left")
        ttk.Button(nav, text="+", width=3, command=lambda: self.set_zoom(1.2)).pack(side="left")
        ttk.Button(nav, text="−", width=3, command=lambda: self.set_zoom(1 / 1.2)).pack(side="left", padx=(4, 16))
        # Next is on the left: pages turn like a Hebrew book.
        self.next_button = ttk.Button(nav, text="הבא ◀", command=lambda: self.go(1))
        self.next_button.pack(side="left")
        self.page_label = ttk.Label(nav, text="", width=14, anchor="center")
        self.page_label.pack(side="left", padx=6)
        self.prev_button = ttk.Button(nav, text="▶ הקודם", command=lambda: self.go(-1))
        self.prev_button.pack(side="left")

        self.hint = ttk.Label(
            root, text=rtl("פתח קובץ PDF כדי להתחיל."), anchor="e", foreground="#333"
        )
        self.hint.pack(fill="x", pady=(0, 6))

        # Edit panel: packed at the bottom before the page, so it never gets pushed off screen.
        self.panel = ttk.Frame(root, padding=(0, 8, 0, 0))
        self._build_panel()

        self.status = ttk.Label(root, text="", anchor="e", foreground="#0a6b2d")
        self.status.pack(side="bottom", fill="x", pady=(6, 0))

        view = ttk.Frame(root)
        view.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(view, background="#d9d9d9", highlightthickness=0, cursor="xterm")
        ys = ttk.Scrollbar(view, orient="vertical", command=self.canvas.yview)
        xs = ttk.Scrollbar(view, orient="horizontal", command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side="left", fill="y")  # scrollbar on the left in a right-to-left window
        xs.pack(side="bottom", fill="x")
        self.canvas.pack(side="left", fill="both", expand=True)

        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<ButtonRelease-1>", self.on_release)
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        root.bind("<Control-z>", lambda e: self.undo_last())
        root.bind("<Control-s>", lambda e: self.save())
        root.bind("<Prior>", lambda e: self.go(-1))
        root.bind("<Next>", lambda e: self.go(1))
        self._update_buttons()

        if initial:
            root.after(150, lambda: self.load(initial))

    # ---------- edit panel ----------

    def _build_panel(self):
        p = self.panel
        row1 = ttk.Frame(p)
        row1.pack(fill="x")
        ttk.Label(row1, text=rtl("הטקסט החדש:")).pack(side="right")
        self.text_var = tk.StringVar()
        self.text_var.trace_add("write", self._keep_rtl)
        self.entry = tk.Entry(
            row1, textvariable=self.text_var, font=("Segoe UI", 13), justify="right", relief="solid", bd=1
        )
        self.entry.pack(side="right", fill="x", expand=True, padx=(10, 0), ipady=4)
        self.entry.bind("<Return>", lambda e: self.apply())
        self.entry.bind("<Escape>", lambda e: self.cancel())

        row2 = ttk.Frame(p)
        row2.pack(fill="x", pady=(8, 0))
        ttk.Button(row2, text="החלף", style="Big.TButton", command=self.apply).pack(side="right")
        ttk.Button(row2, text="מחק את הטקסט", command=self.delete).pack(side="right", padx=(10, 0))
        ttk.Button(row2, text="ביטול", command=self.cancel).pack(side="right", padx=(10, 0))

        ttk.Label(row2, text=rtl("גופן:")).pack(side="right", padx=(24, 0))
        self.family = tk.StringVar()
        self.family_box = ttk.Combobox(
            row2, textvariable=self.family, values=available_families(), state="readonly", width=16
        )
        self.family_box.pack(side="right", padx=(6, 0))
        ttk.Label(row2, text=rtl("גודל:")).pack(side="right", padx=(14, 0))
        self.size = tk.StringVar()
        ttk.Spinbox(row2, from_=4, to=96, increment=0.5, textvariable=self.size, width=6).pack(
            side="right", padx=(6, 0)
        )
        self.bold = tk.BooleanVar()
        ttk.Checkbutton(row2, text="מודגש", variable=self.bold).pack(side="right", padx=(14, 0))

        self.panel_note = ttk.Label(p, text="", font=FONT_SMALL, foreground="#a05a00", anchor="e")
        self.panel_note.pack(fill="x", pady=(6, 0))

    def _keep_rtl(self, *_):
        """Keep a right-to-left mark at the start so Windows lays the field out as Hebrew.

        Without it a line like "100% משרה." shows its period on the wrong side. The mark
        is stripped again before the text is written into the PDF.
        """
        value = self.text_var.get()
        if not value.startswith("‫"):
            pos = self.entry.index("insert")
            self.text_var.set("‫" + BIDI_MARKS.sub("", value))
            self.entry.icursor(pos + 1)

    def show_panel(self, sel: Selection):
        self.sel = sel
        self.entry.delete(0, "end")
        if sel.text:
            self.entry.insert(0, sel.text)
            self.panel_note.configure(text="")
        else:
            self.panel_note.configure(
                text=rtl("לא הצלחתי לקרוא את הטקסט הקיים מהקובץ. הקלד את כל הטקסט מחדש.")
            )
        self.family.set(sel.family)
        self.size.set(f"{sel.size:g}")
        self.bold.set(sel.bold)
        self.panel.pack(side="bottom", fill="x", before=self.status)
        self.entry.focus_set()
        self.entry.select_range(0, "end")
        self.entry.icursor("end")
        self.hint.configure(text=rtl("שנה את הטקסט ולחץ על \"החלף\" (או Enter). Esc לביטול."))
        self.draw_selection()

    def hide_panel(self):
        self.sel = None
        self.panel.pack_forget()
        self.canvas.delete("sel")
        self._idle_hint()

    def _idle_hint(self):
        if self.doc:
            self.hint.configure(
                text=rtl("לחץ על טקסט כדי לשנות אותו. אפשר גם לגרור מלבן סביב חלק מהטקסט.")
            )

    # ---------- file ----------

    def pick_file(self):
        if not self.confirm_discard():
            return
        name = filedialog.askopenfilename(
            title="בחר קובץ PDF", filetypes=[("PDF", "*.pdf")], parent=self.root
        )
        if name:
            self.load(Path(name))

    def load(self, path: Path):
        try:
            doc = open_pdf(path)
        except EditError as exc:
            messagebox.showerror("עריכת PDF", rtl(str(exc)), parent=self.root)
            return
        if self.doc:
            self.doc.close()
        self.doc, self.source, self.saved_to = doc, Path(path), None
        self.page_no, self.undo, self.dirty = 0, [], False
        self.root.title(f"עריכת PDF - {self.source.name}")
        self.status.configure(text="")
        self.hide_panel()
        self.fit_width()
        if is_signed(doc):
            messagebox.showwarning(
                "עריכת PDF",
                rtl("שים לב: בקובץ יש חתימה דיגיטלית. בעותק הערוך החתימה כבר לא תהיה בתוקף."),
                parent=self.root,
            )

    def save(self):
        if not self.doc or not self.dirty:
            return
        try:
            self.saved_to = save_copy(self.doc, self.source, self.saved_to)
        except EditError as exc:
            messagebox.showerror("עריכת PDF", rtl(str(exc)), parent=self.root)
            return
        self.dirty = False
        self.status.configure(text=rtl(f"נשמר בשם \"{self.saved_to.name}\" ליד הקובץ המקורי."))
        self._update_buttons()

    def open_folder(self):
        target = self.saved_to or self.source
        if target and target.parent.is_dir():
            os.startfile(target.parent)

    def confirm_discard(self) -> bool:
        """True when it is fine to drop the current document."""
        if not self.dirty:
            return True
        answer = messagebox.askyesnocancel(
            "עריכת PDF", rtl("יש שינויים שלא נשמרו. לשמור אותם?"), parent=self.root
        )
        if answer is None:
            return False
        if answer:
            self.save()
            return not self.dirty
        return True

    def close(self):
        if self.confirm_discard():
            self.root.destroy()

    # ---------- page view ----------

    def fit_width(self):
        self.root.update_idletasks()
        width = max(self.canvas.winfo_width(), 400) - 30
        self.zoom = width / self.doc[self.page_no].rect.width
        self.render()

    def set_zoom(self, factor: float):
        if self.doc:
            self.zoom = min(max(self.zoom * factor, 0.4), 6)
            self.render()

    def go(self, step: int):
        if not self.doc:
            return
        new = self.page_no + step
        if 0 <= new < len(self.doc):
            self.page_no = new
            self.hide_panel()
            self.render()
            self.canvas.yview_moveto(0)

    def render(self):
        page = self.doc[self.page_no]
        pix = page.get_pixmap(matrix=pymupdf.Matrix(self.zoom, self.zoom), annots=True)
        self.image = tk.PhotoImage(data=base64.b64encode(pix.tobytes("png")))
        self.canvas.delete("all")
        self.offset = 15
        self.canvas.create_image(self.offset, self.offset, image=self.image, anchor="nw", tags="page")
        self.canvas.configure(
            scrollregion=(0, 0, pix.width + 2 * self.offset, pix.height + 2 * self.offset)
        )
        self.page_label.configure(text=rtl(f"עמוד {self.page_no + 1} מתוך {len(self.doc)}"))
        self.draw_selection()
        self._update_buttons()
        if not self.sel:
            self._idle_hint()

    def draw_selection(self):
        self.canvas.delete("sel")
        if self.sel:
            r = self.sel.rect
            self.canvas.create_rectangle(
                *self.to_canvas(r.x0 - 1.5, r.y0 - 1.5), *self.to_canvas(r.x1 + 1.5, r.y1 + 1.5),
                outline=HIGHLIGHT, width=2, tags="sel",
            )

    def to_canvas(self, x: float, y: float) -> tuple[float, float]:
        return x * self.zoom + self.offset, y * self.zoom + self.offset

    def to_pdf(self, event) -> tuple[float, float]:
        cx, cy = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        return (cx - self.offset) / self.zoom, (cy - self.offset) / self.zoom

    def _update_buttons(self):
        has = self.doc is not None
        self.save_button.configure(state="normal" if has and self.dirty else "disabled")
        self.undo_button.configure(state="normal" if self.undo else "disabled")
        self.folder_button.configure(state="normal" if self.saved_to else "disabled")
        self.prev_button.configure(state="normal" if has and self.page_no > 0 else "disabled")
        self.next_button.configure(
            state="normal" if has and self.page_no < len(self.doc) - 1 else "disabled"
        )

    # ---------- mouse ----------

    def on_wheel(self, event):
        if event.state & 0x4:  # Ctrl + wheel zooms
            self.set_zoom(1.1 if event.delta > 0 else 1 / 1.1)
        else:
            self.canvas.yview_scroll(int(-event.delta / 120) * 3, "units")

    def on_press(self, event):
        if not self.doc:
            return
        self.drag_start = (self.canvas.canvasx(event.x), self.canvas.canvasy(event.y))
        self.canvas.delete("drag")

    def on_drag(self, event):
        if not self.drag_start:
            return
        x0, y0 = self.drag_start
        x1, y1 = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        self.canvas.delete("drag")
        if abs(x1 - x0) > 5 or abs(y1 - y0) > 5:
            self.canvas.create_rectangle(x0, y0, x1, y1, outline=HIGHLIGHT, dash=(4, 3), tags="drag")

    def on_release(self, event):
        if not self.drag_start or not self.doc:
            return
        x0, y0 = self.drag_start
        x1, y1 = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        self.drag_start = None
        self.canvas.delete("drag")
        page = self.doc[self.page_no]
        if page.rotation:
            self.flash(rtl("העמוד הזה מסובב, ועדיין אי אפשר לערוך בו טקסט."))
            return
        if abs(x1 - x0) > 5 or abs(y1 - y0) > 5:
            a = ((min(x0, x1) - self.offset) / self.zoom, (min(y0, y1) - self.offset) / self.zoom)
            b = ((max(x0, x1) - self.offset) / self.zoom, (max(y0, y1) - self.offset) / self.zoom)
            sel = selection_in(page, pymupdf.Rect(*a, *b))
        else:
            sel = line_at(page, *self.to_pdf(event))
        if sel:
            self.show_panel(sel)
        else:
            self.hide_panel()
            self.flash(rtl("אין כאן טקסט שאפשר לשנות. אם זה מסמך סרוק, הטקסט הוא חלק מתמונה."))

    def flash(self, text: str):
        self.hint.configure(text=text)
        self.root.after(4000, lambda: self.sel or self._idle_hint())

    # ---------- edits ----------

    def apply(self, text: str | None = None):
        if not self.sel or not self.doc:
            return
        new_text = BIDI_MARKS.sub("", self.entry.get() if text is None else text).strip()
        if text is None and not new_text:
            self.delete()
            return
        try:
            size = float(self.size.get().replace(",", "."))
            if not 2 <= size <= 200:
                raise ValueError
        except ValueError:
            self.panel_note.configure(text=rtl("הגודל צריך להיות מספר, למשל 11."))
            return
        snapshot = self.doc.tobytes()
        try:
            replace_text(
                self.doc[self.page_no], self.sel, new_text,
                size=size, bold=self.bold.get(), family=self.family.get() or None,
            )
        except EditError as exc:
            self._restore(snapshot)
            self.panel_note.configure(text=rtl(str(exc)))
            return
        except Exception:
            self._restore(snapshot)
            self.panel_note.configure(text=rtl("משהו השתבש, הטקסט לא שונה."))
            return
        self.undo.append(snapshot)
        del self.undo[:-UNDO_LIMIT]
        self.dirty = True
        self.status.configure(text=rtl("השינוי בוצע. לחץ \"שמור\" כדי לשמור עותק ערוך."))
        self.hide_panel()
        self.render()

    def delete(self):
        self.apply(text="")

    def cancel(self):
        self.hide_panel()

    def _restore(self, data: bytes):
        self.doc.close()
        self.doc = pymupdf.open("pdf", data)

    def undo_last(self):
        if not self.undo:
            return
        self._restore(self.undo.pop())
        self.dirty = True
        self.hide_panel()
        self.render()
        self.status.configure(text=rtl("השינוי האחרון בוטל."))


def main():
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    files = [Path(a) for a in sys.argv[1:]]
    Editor(root, files[0] if files else None)
    root.lift()
    root.attributes("-topmost", True)
    root.after(400, lambda: root.attributes("-topmost", False))
    root.mainloop()


if __name__ == "__main__":
    main()
