"""Tkinter window for the CanoScan LiDE app (see canoscan.py for the driver side).

Two views share the big canvas:
  * Glass - the scanner bed with the preview and a draggable scan area
  * Page  - one scanned page, shown with its adjustments applied
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageEnhance, ImageOps, ImageTk

import canoscan as cs
import scan_extras
from canoscan import MIN_MM

BG = "#f3f4f6"
CARD = "#ffffff"
FG = "#1f2937"
MUTED = "#6b7280"
ACCENT = "#2563eb"
ACCENT_HI = "#1d4ed8"
STAGE = "#2b2e35"
HANDLES = ("nw", "n", "ne", "e", "se", "s", "sw", "w")
CURSORS = {"nw": "size_nw_se", "se": "size_nw_se", "ne": "size_ne_sw",
           "sw": "size_ne_sw", "n": "size_ns", "s": "size_ns",
           "e": "size_we", "w": "size_we", "move": "fleur", None: "crosshair"}
# one-click document types, like the buttons on Canon's Toolbox
PRESETS = {"Photo": ("Color", "300"), "Document": ("Gray", "200"),
           "Text": ("Black & white", "300")}
SLIDERS = (("Brightness", "brightness", -100, 100),
           ("Contrast", "contrast", -100, 100),
           ("Saturation", "saturation", -100, 100),
           ("Sharpen", "sharpen", 0, 100),
           ("Angle", "angle", -10, 10),
           ("Threshold", "threshold", 40, 220))
REPAIR_SLIDERS = (("Warmth", "warmth", -100, 100),
                  ("Tint", "tint", -100, 100))
COLOUR_KEYS = ("saturation", "warmth", "tint")   # only for colour pages
UNDO_BYTES = 600e6        # how much picture data Undo may hold on to per page
MAX_ZOOM = 8.0            # screen pixels per page pixel, at most
VIEW_CAP = 6000           # the page is prepared at most this big for the view
BRUSH = "#ff3b6b"
SAVE_TYPES = [("PDF document (all pages)", "*.pdf"), ("PNG image", "*.png"),
              ("JPEG image", "*.jpg"), ("TIFF image (all pages)", "*.tif")]
SETTINGS_FILE = cs.HOME_DIR / "settings.json"
# One-click profiles: scan with fixed settings, then do something with the
# result. "area": "full" (whole glass), "a4" or "selection" (as drawn on the
# glass, or [left, top, width, height] in mm). "then": "save" (into a folder
# under an automatic name), "print" (a photocopy), "clipboard" or "pages".
BUILTIN_PROFILES = (
    {"name": "Photos on the glass \u2192 one JPEG each", "mode": "Color",
     "dpi": 300, "area": "full", "split": True, "straighten": True,
     "then": "save", "format": "jpg",
     "note": "Whole glass, colour, 300 dpi. Each photo is cut out, "
             "straightened and saved as a JPEG."},
    {"name": "Document \u2192 searchable PDF", "mode": "Gray", "dpi": 300,
     "area": "a4", "clean": True, "then": "save", "format": "pdf",
     "note": "A4, gray, 300 dpi, paper whitened. Saved as a PDF with text "
             "you can search and copy."},
    {"name": "Photocopy (scan and print)", "mode": "Gray", "dpi": 200,
     "area": "a4", "clean": True, "then": "print",
     "note": "A4, gray, 200 dpi, paper whitened, then straight to your "
             "printer."},
    {"name": "Scan to clipboard", "mode": "Color", "dpi": 200,
     "area": "selection", "then": "clipboard",
     "note": "The area drawn on the glass, colour, 200 dpi. Paste it "
             "anywhere with Ctrl+V."},
    {"name": "Book \u2192 two pages per scan", "mode": "Gray", "dpi": 300,
     "area": "full", "book": True, "straighten": True, "then": "pages",
     "note": "Whole glass, gray, 300 dpi. An open book is cut at the "
             "binding into two upright pages."},
    {"name": "ID card \u2192 both sides on one page", "kind": "idcard",
     "mode": "Color", "dpi": 300,
     "note": "Colour, 300 dpi. Scans one side, asks you to turn the card "
             "over, puts both on one page."},
)
ID_STRIP_MM = 130    # an ID card is scanned in this much of the glass's top
THEN = {"pages": "Only add the pages", "save": "Save automatically",
        "print": "Print (photocopy)", "clipboard": "Copy to the clipboard"}
TYPING = ("TEntry", "TSpinbox", "TCombobox", "Entry", "Spinbox", "Text")


def write_pages(pages, path, searchable=False, progress=None):
    """Save [(image, dpi)] to path: (files written, a remark or "").
    A PDF gets a text layer when `searchable` and Windows can read it."""
    note = ""
    if searchable and str(path).lower().endswith(".pdf"):
        try:
            words = scan_extras.save_searchable_pdf(pages, path, progress)
            return [Path(path)], (f"searchable, {words} words" if words
                                  else "no text found on it")
        except scan_extras.ExtraError as e:
            note = "not searchable: " + str(e).splitlines()[0]
    return cs.save_pages(pages, path), note


def auto_names(folder, ext, count=1):
    """The next free Scan_<date>_<number> file names in a folder."""
    folder = Path(folder)
    stamp = time.strftime("%Y-%m-%d")
    used = [0]
    if folder.is_dir():
        for f in folder.iterdir():
            m = re.match(rf"Scan_{stamp}_(\d+)(_\d+)?\.\w+$", f.name)
            if m:
                used.append(int(m.group(1)))
    return [folder / f"Scan_{stamp}_{max(used) + 1 + i:03d}.{ext}"
            for i in range(count)]


def _clock(seconds):
    """75 -> '1:15'."""
    seconds = int(round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def _fmt(v):
    return f"{v:.1f}".rstrip("0").rstrip(".")


class Page:
    """One scanned page: the untouched scan plus its adjustments."""

    def __init__(self, img, dpi, bw=False):
        self.img, self.dpi, self.bw = img, dpi, bw
        self.adj = dict(cs.ADJ_DEFAULT)
        self.thumb = None          # strip thumbnail (PhotoImage)
        self.stale = True          # thumbnail needs redrawing
        self.base = {}             # max_side -> downscaled copy of img
        self.undo = []             # what Undo puts back, oldest first
        self.original = img        # the scan as it came, for Compare
        self.deep = getattr(img, "deep", None)   # the same in 16 bits
        self.version = 0           # goes up with every change
        self._view = None          # ((max_side, version), picture shown)
        self._first = None         # (max_side, the original, downscaled)

    def remember(self, *entry):
        """Note how to take back a change to the pixels, before making it:
        ("image", old image, old angle) or ("patch", box, old pixels)."""
        self.undo.append(entry)
        held = lambda: sum(im.width * im.height * len(im.getbands())
                           for im in (e[1] if e[0] == "image" else e[2]
                                      for e in self.undo))
        while len(self.undo) > 1 and (len(self.undo) > 40
                                      or held() > UNDO_BYTES):
            del self.undo[0]

    def undo_last(self):
        if not self.undo:
            return False
        entry = self.undo.pop()
        if entry[0] == "image":
            self.img, self.adj["angle"] = entry[1], entry[2]
        else:
            self.img.paste(entry[2], entry[1][:2])
        self.changed(pixels=True)
        return True

    def patch(self, box, piece):
        """Put new pixels over part of the page; Undo takes them back."""
        if self.img is self.original:      # keep the scan as it came
            self.img = self.img.copy()
        self.remember("patch", box, self.img.crop(box))
        self.img.paste(piece, box[:2])
        self.changed(pixels=True)

    def changed(self, pixels=False):
        self.stale = True          # keep the old one on screen until then
        self.version += 1
        if pixels:
            self.base = {}

    def render(self, max_side=None):
        img = self.img
        if max_side and max(img.size) > max_side:
            if max_side not in self.base:
                if len(self.base) > 2:     # thumbnail, fitted view, zoomed
                    self.base.pop(next(iter(self.base)))
                small = img.copy()
                small.thumbnail((max_side, max_side))
                self.base[max_side] = small
            img = self.base[max_side]
        return cs.apply_adjust(img, self.adj, self.bw)

    def view(self, max_side):
        """render(), remembered until the page changes (zoom and pan redraw
        often and must not adjust the whole picture every time)."""
        key = (max_side, self.version)
        if not self._view or self._view[0] != key:
            self._view = (key, self.render(max_side))
        return self._view[1]

    def first(self, max_side):
        """The scan as it came, at most max_side across."""
        if not self._first or self._first[0] != max_side:
            small = self.original.copy()
            small.thumbnail((max_side, max_side))
            self._first = (max_side, small)
        return self._first[1]


class ScannerApp:
    def __init__(self, root, demo=False):
        self.root = root
        self.demo = demo
        self.backend = cs.demo_scan if demo else cs.scan
        self.cfg = self._load_settings()
        self.model = cs.MODELS.get(self.cfg.get("scanner"), cs.DEFAULT_MODEL)
        if demo:                       # the simulated scanner offers it all
            for m in cs.MODELS.values():
                m.options = cs.DEMO_OPTIONS
                m.all_dpis = sorted(set(m.all_dpis) | {2400, 4800})
        cs.allow_high_dpi(self.cfg.get("high_dpi", False))
        if cs.set_icc(self.cfg.get("icc", ""), self.cfg.get("icc_convert")):
            self.cfg["icc"] = ""       # that profile file has gone
        self._apply_source(self.model)
        self.preview = None            # full-bed preview as shown (RGB)
        self.preview_raw = None        # the same as it was scanned (RGB or L)
        self._live_bw = False          # show the live picture black & white
        self._book_turn = {}           # {book lies sideways: last turn read}
        self.sel = list(self.cfg.get("sel", [0.0, 0.0, 210.0, 297.0]))
        self.pages = []                # list of Page
        self.current = None            # selected page index
        self.view = "glass"
        self.busy = False
        self.drag = None
        self._syncing = False
        self._page_geo = None      # where the page is drawn (see _draw_page)
        self._stroke = None        # brush path being painted, canvas px
        self.zoom = 1.0            # page view: 1 = the whole page fits
        self.pan = (0.5, 0.5)      # centre of the view, as part of the page
        self._fit = 1.0            # screen px per page px when it just fits
        self._grab = None          # where a pan drag started
        self._comparing = False    # the page view shows the original scan
        self._jobs = {}
        self._photo = None
        self._live = None              # (area mm, picture, fraction) of the
        self._live_photo = None        # scan that is running
        self._live_due = False
        self._park_loop = False        # the returning scan bar is being drawn
        self._waiting_home = False     # a scan is waiting for that bar
        px = root.winfo_fpixels("1i") / 96.0   # HiDPI factor
        self.ruler = round(26 * px)
        self.pad = round(18 * px)
        self.hs = max(4, round(5 * px))        # handle half-size
        self.thumb_h = round(84 * px)

        root.title("CanoScan" + ("  (demo)" if demo else ""))
        try:                           # title bar, taskbar and Alt+Tab
            root.iconbitmap(default=str(cs.ASSETS / "canoscan.ico"))
        except tk.TclError:
            pass
        root.geometry(self.cfg.get("geometry") or
                      f"{round(1120 * px)}x{round(980 * px)}")
        root.minsize(round(960 * px), round(902 * px))
        root.configure(bg=BG)
        self._style()
        self._build()
        self.set_selection(self.sel, custom=self.cfg.get("paper") == "Custom")
        self._load_adjust(None)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_menu()
        self.mode_v.trace_add("write", self._on_mode)
        root.bind("<F5>", lambda e: self.start_preview())
        root.bind("<F6>", lambda e: self.start_scan())
        for key in ("s", "S"):             # "S": with Caps Lock on
            root.bind(f"<Control-{key}>", lambda e: self.save())
            root.bind(f"<Control-Shift-{key}>", lambda e: self.quick_save())
        root.bind("<Control-c>", lambda e: self._unless_typing(self.copy_page))
        root.bind("<Control-z>",
                  lambda e: self._unless_typing(self.undo_repair))
        root.bind("<Delete>", self._on_delete_key)
        if demo:
            self.status.set("Demo mode: scans are simulated.")
        elif not cs.driver_installed() and not self.model.network:
            self.status.set("Scanner driver is not installed yet.")
        else:                      # pick the scanner that is plugged in
            root.after(300, lambda: self.find_scanner(quiet=True))

    @property
    def bed_w(self):
        return self.model.bed[0]

    @property
    def bed_h(self):
        return self.model.bed[1]

    def _unless_typing(self, action):
        """Run a keyboard shortcut unless the keys belong to a text field."""
        w = self.root.focus_get()
        if w is None or w.winfo_class() not in TYPING:
            action()

    # ---- menu bar ----
    def _build_menu(self):
        bar = tk.Menu(self.root)
        self.searchable_v = tk.BooleanVar(
            value=self.cfg.get("searchable", True))

        def keep(key, var):
            return lambda: self.cfg.__setitem__(key, bool(var.get()))

        m = tk.Menu(bar, tearoff=0)
        m.add_command(label="Save...", accelerator="Ctrl+S",
                      command=self.save)
        m.add_command(label="Quick save (automatic name)",
                      accelerator="Ctrl+Shift+S", command=self.quick_save)
        m.add_command(label="Quick-save folder...",
                      command=self.choose_quick_dir)
        m.add_command(label="Save 16-bit original...",
                      command=self.save_deep)
        m.add_checkbutton(label="Make PDFs searchable (reads the text)",
                          variable=self.searchable_v,
                          command=keep("searchable", self.searchable_v))
        m.add_separator()
        m.add_command(label="Copy page to the clipboard",
                      accelerator="Ctrl+C", command=self.copy_page)
        m.add_command(label="Print...", command=self.print_page)
        m.add_command(label="E-mail...", command=self.mail_pages)
        m.add_separator()
        m.add_command(label="Exit", command=self._on_close)
        bar.add_cascade(label="File", menu=m)

        self.oneclick_menu = tk.Menu(bar, tearoff=0)
        bar.add_cascade(label="One click", menu=self.oneclick_menu)
        self._fill_oneclick()

        m = tk.Menu(bar, tearoff=0)
        m.add_command(label="Zoom in", accelerator="+",
                      command=lambda: self.zoom_by(1.5))
        m.add_command(label="Zoom out", accelerator="-",
                      command=lambda: self.zoom_by(1 / 1.5))
        m.add_command(label="Whole page", accelerator="0",
                      command=self.zoom_fit)
        m.add_command(label="Actual pixels", accelerator="1",
                      command=self.zoom_actual)
        m.add_separator()
        m.add_command(label="Glass", command=lambda: self.set_view("glass"))
        m.add_command(label="Page", command=lambda: self.set_view("page"))
        bar.add_cascade(label="View", menu=m)

        m = tk.Menu(bar, tearoff=0)
        m.add_command(label="Undo last repair", accelerator="Ctrl+Z",
                      command=self.undo_repair)
        m.add_separator()
        for label, cmd in (
                ("Remove dust and scratches", self.remove_dust),
                ("Remove print dots", self.descreen_page),
                ("Reduce noise", self.denoise_page),
                ("Whiten paper, remove show-through", self.clean_page),
                ("Remove punch holes", self.punch_page), (None, None),
                ("Read text", self.read_text),
                ("Stitch pages into one", self.stitch_pages),
                ("Split page at the binding (book)", self.split_book_page),
                ("Cut page into its pictures (photo strip)",
                 self.cut_frames_page),
                (None, None),
                ("Scanner options...", self.scanner_options),
                (None, None),
                ("Turn off NI mDNS Responder (so Windows finds network "
                 "scanners)", lambda: self.ni_mdns(False)),
                ("Turn NI mDNS Responder back on",
                 lambda: self.ni_mdns(True))):
            if label:
                m.add_command(label=label, command=cmd)
            else:
                m.add_separator()
        bar.add_cascade(label="Tools", menu=m)
        self.root.configure(menu=bar)
        self.menubar = bar

    def _profiles(self):
        return list(BUILTIN_PROFILES) + list(self.cfg.get("profiles", []))

    def _profile_note(self, prof):
        """A line or two on what a one-click profile does."""
        if prof.get("note"):
            return prof["note"]
        area = prof.get("area", "selection")
        where = {"full": "Whole glass", "a4": "A4",
                 "selection": "The area drawn on the glass"}.get(area) \
            if isinstance(area, str) else f"{area[2]:g} x {area[3]:g} mm"
        said = [where or "The area drawn on the glass",
                {"Color": "colour", "Gray": "gray"}.get(
                    prof.get("mode", "Color"), "black & white"),
                f"{prof.get('dpi', 300)} dpi"]
        for key, text in (("book", "cut at a book's binding"),
                          ("split", "split into items"),
                          ("frames", "each item cut into its pictures"),
                          ("straighten", "straightened"),
                          ("restore", "colours fixed"),
                          ("clean", "paper whitened")):
            if prof.get(key):
                said.append(text)
        then = prof.get("then", "pages")
        end = {"save": f"saved as {str(prof.get('format', 'pdf')).upper()}",
               "print": "printed", "clipboard": "copied to the clipboard",
               "pages": "added as pages"}.get(then, "added as pages")
        return ", ".join(said) + f". Then {end}."

    def _fill_quick_tab(self):
        """The One click tab: a button and a note for every profile; your
        own profiles also get a Delete button."""
        for w in self.quick_list.winfo_children():
            w.destroy()
        self._lockable = [b for b in self._lockable
                          if b not in self._quick_btns]
        self._quick_btns, self._quick_notes = [], []
        mine = self.cfg.get("profiles", [])
        state = "disabled" if self.busy else "normal"

        def wheel(e):
            if self._quick_scrolls:
                self.quick_canvas.yview_scroll(-1 if e.delta > 0 else 1,
                                               "units")
            return "break"
        self.quick_canvas.bind("<MouseWheel>", wheel)
        self.quick_list.bind("<MouseWheel>", wheel)
        for n, prof in enumerate(self._profiles()):
            row = ttk.Frame(self.quick_list, style="Side.TFrame")
            row.pack(fill="x", pady=(0 if n == 0 else 6, 0))
            made = [ttk.Button(row, text=prof["name"], style="Quick.TButton",
                               state=state,
                               command=lambda p=prof: self.run_profile(p))]
            made[0].pack(side="left", fill="x", expand=True)
            if any(prof is p for p in mine):
                made.append(ttk.Button(
                    row, text="Delete", style="Small.TButton", state=state,
                    command=lambda p=prof: self.delete_profile(p)))
                made[1].pack(side="left", padx=(5, 0), fill="y")
            note = ttk.Label(self.quick_list, text=self._profile_note(prof),
                             style="Muted.TLabel", justify="left")
            note.pack(anchor="w", pady=(2, 0))
            self._quick_notes.append(note)
            self._quick_btns += made
            for w in (row, note, *made):
                w.bind("<MouseWheel>", wheel)
        self._lockable += self._quick_btns
        self.quick_canvas.yview_moveto(0)
        self._quick_layout()

    def _quick_layout(self, _=None):
        """Fit the list to the tab: wrap the notes to its width, and show
        the scroll bar only when the list is longer than the tab."""
        c = self.quick_canvas
        wide, have = c.winfo_width(), c.winfo_height()
        if wide < 20:
            return                         # not laid out yet
        for note in self._quick_notes:
            if int(str(note.cget("wraplength")) or 0) != wide - 4:
                note.configure(wraplength=wide - 4)
        need = self.quick_list.winfo_reqheight()
        # a little slack either way, so the bar does not flicker on and off
        scroll = need > have + 2 if not self._quick_scrolls \
            else need > have - 30
        if scroll != self._quick_scrolls:
            self._quick_scrolls = scroll
            if scroll:
                self.quick_bar.pack(side="right", fill="y", padx=(4, 0),
                                    before=c)
            else:
                self.quick_bar.pack_forget()
                c.yview_moveto(0)
        c.itemconfigure(self._quick_win, width=wide)
        c.configure(scrollregion=(0, 0, wide, max(need, have)))

    def _fill_oneclick(self):
        self._fill_quick_tab()
        m = self.oneclick_menu
        m.delete(0, "end")
        for prof in self._profiles():
            m.add_command(label=prof["name"],
                          command=lambda p=prof: self.run_profile(p))
        m.add_separator()
        m.add_command(label="Save the current settings as a profile...",
                      command=self.profile_dialog)
        mine = self.cfg.get("profiles", [])
        if mine:
            sub = tk.Menu(m, tearoff=0)
            for prof in mine:
                sub.add_command(label=prof["name"],
                                command=lambda p=prof: self.delete_profile(p))
            m.add_cascade(label="Delete a profile", menu=sub)
        m.add_separator()
        m.add_checkbutton(
            label="Skip blank pages", variable=self.skip_blank_v,
            command=lambda: self.cfg.__setitem__(
                "skip_blank", bool(self.skip_blank_v.get())))

    # ---- settings ----
    def _load_settings(self):
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        self.cfg.update(scanner=self.model.key,
                        mode=self.mode_v.get(), dpi=self.dpi_v.get(),
                        paper=self.preset_v.get(),
                        sel=[round(v, 1) for v in self.sel],
                        split=bool(self.split_v.get()),
                        book=bool(self.book_v.get()),
                        frames=bool(self.frames_v.get()),
                        straighten=bool(self.straighten_v.get()),
                        geometry=self.root.geometry())
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_FILE.write_text(json.dumps(self.cfg, indent=1),
                                     encoding="utf-8")
        except OSError:
            pass

    def _on_close(self):
        if not self.demo:
            self._save_settings()
        self.root.destroy()

    # ---- look ----
    def _style(self):
        st = ttk.Style(self.root)
        st.theme_use("clam")
        base = ("Segoe UI", 10)
        st.configure(".", font=base, background=BG, foreground=FG)
        st.configure("Side.TFrame", background=CARD)
        st.configure("Side.TLabel", background=CARD, foreground=FG)
        st.configure("Muted.TLabel", background=CARD, foreground=MUTED,
                     font=("Segoe UI", 9))
        st.configure("Title.TLabel", background=CARD, foreground=FG,
                     font=("Segoe UI Semibold", 15))
        st.configure("Head.TLabel", background=CARD, foreground=MUTED,
                     font=("Segoe UI Semibold", 9))
        st.configure("Link.TLabel", background=CARD, foreground=ACCENT,
                     font=("Segoe UI", 9, "underline"))
        st.configure("Status.TLabel", background=BG, foreground=MUTED)
        st.configure("Side.TCheckbutton", background=CARD, foreground=FG,
                     focuscolor=CARD)
        st.map("Side.TCheckbutton", background=[("active", CARD)],
               indicatorcolor=[("selected", ACCENT)])
        st.configure("Side.TRadiobutton", background=CARD, foreground=FG,
                     focuscolor=CARD)
        st.map("Side.TRadiobutton", background=[("active", CARD)],
               indicatorcolor=[("selected", ACCENT)])
        st.configure("TButton", padding=(8, 6), relief="flat",
                     background="#e5e7eb", foreground=FG, borderwidth=0,
                     focuscolor="#e5e7eb")
        st.map("TButton", background=[("disabled", "#eef0f2"),
                                      ("active", "#d1d5db")],
               foreground=[("disabled", "#a3a8b0")])
        st.configure("Small.TButton", padding=(8, 2), font=("Segoe UI", 9))
        st.configure("Accent.TButton", background=ACCENT, foreground="white",
                     font=("Segoe UI Semibold", 11), padding=(10, 9),
                     focuscolor=ACCENT)
        st.map("Accent.TButton", background=[("disabled", "#a9c0f5"),
                                             ("active", ACCENT_HI)],
               foreground=[("disabled", "white")])
        st.configure("View.TButton", background=BG, foreground=MUTED,
                     padding=(14, 5), focuscolor=BG)
        st.map("View.TButton", background=[("active", "#e5e7eb")])
        st.configure("ViewOn.TButton", background=STAGE, foreground="white",
                     padding=(14, 5), focuscolor=STAGE,
                     font=("Segoe UI Semibold", 10))
        st.map("ViewOn.TButton", background=[("active", STAGE)])
        for w in ("TCombobox", "TSpinbox"):
            st.configure(w, fieldbackground="white", background="white",
                         bordercolor="#d1d5db", lightcolor="#d1d5db",
                         darkcolor="#d1d5db", arrowcolor=MUTED, padding=3)
            st.map(w, fieldbackground=[("readonly", "white")],
                   selectbackground=[("readonly", "white")],
                   selectforeground=[("readonly", FG)],
                   bordercolor=[("focus", ACCENT)])
        st.configure("Horizontal.TProgressbar", background=ACCENT,
                     troughcolor="#e5e7eb", bordercolor="#e5e7eb",
                     lightcolor=ACCENT, darkcolor=ACCENT, thickness=6)
        flat = dict(bordercolor=CARD, lightcolor=CARD, darkcolor=CARD)
        st.configure("TNotebook", background=CARD, borderwidth=0,
                     tabmargins=(0, 0, 0, 0), **flat)
        st.configure("Quick.TButton", padding=(8, 4))
        # five tabs have to fit across the side panel
        st.configure("TNotebook.Tab", background="#eef0f3", foreground=MUTED,
                     padding=(4, 6), borderwidth=0,
                     font=("Segoe UI Semibold", 10), **flat)
        st.map("TNotebook.Tab", foreground=[("selected", "white")],
               background=[("selected", ACCENT)], **{k: [("selected", ACCENT)]
                                                     for k in flat})
        st.configure("Horizontal.TScale", background=CARD,
                     troughcolor="#e5e7eb")
        self.root.option_add("*TCombobox*Listbox.font", base)

    def _build(self):
        side = ttk.Frame(self.root, style="Side.TFrame", padding=(16, 14),
                         width=round(306 * self.root.winfo_fpixels("1i") / 96))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        main = ttk.Frame(self.root)
        main.pack(side="left", fill="both", expand=True)
        self._lockable = []

        def frame(parent, **kw):
            return ttk.Frame(parent, style="Side.TFrame", **kw)

        def head(parent, text, top=12):
            ttk.Label(parent, text=text.upper(), style="Head.TLabel").pack(
                anchor="w", pady=(top, 5))

        def button(parent, text, cmd, style="TButton"):
            b = ttk.Button(parent, text=text, command=cmd, style=style)
            self._lockable.append(b)
            return b

        def button_row(parent, items, pady=(0, 0)):
            row = frame(parent)
            row.pack(fill="x", pady=pady)
            row.columnconfigure(tuple(range(len(items))), weight=1, uniform="b")
            for c, (text, cmd) in enumerate(items):
                button(row, text, cmd).grid(row=0, column=c, sticky="ew",
                                            padx=(0 if c == 0 else 5, 0))
            return row

        ttk.Label(side, text="CanoScan", style="Title.TLabel").pack(anchor="w")
        # which scanner: pick it from the list (the one in the network comes
        # first), or let Find look on USB and then in the network
        pick = frame(side)
        pick.pack(fill="x", pady=(4, 2))
        self.scanner_v = tk.StringVar(value=self.model.name)
        self.scanner_cb = ttk.Combobox(
            pick, textvariable=self.scanner_v, state="readonly", height=20,
            values=[m.name for m in cs.MODELS.values()])
        self.scanner_cb.pack(side="left", fill="x", expand=True)
        self.scanner_cb.bind("<<ComboboxSelected>>", self._on_scanner)
        button(pick, "Find", self.find_scanner, "Small.TButton").pack(
            side="left", padx=(6, 0), fill="y")
        # which USB port to use: the wrong one makes scans come out black
        px = self.root.winfo_fpixels("1i") / 96
        ttk.Label(side, text=cs.USB_NOTE, style="Muted.TLabel",
                  wraplength=round(270 * px), justify="left").pack(
            anchor="w", pady=(3, 0))
        usb = frame(side)
        usb.pack(fill="x", pady=(2, 0))
        more = ttk.Label(usb, text="More about the USB port...",
                         style="Link.TLabel", cursor="hand2")
        more.pack(side="left")
        more.bind("<Button-1>", lambda e: self.usb_tips())
        button(usb, "Install driver", self.install_driver,
               "Small.TButton").pack(side="right")

        # the page block sits at the bottom, whatever tab is showing
        pages = frame(side)
        pages.pack(side="bottom", fill="x")
        head(pages, "Pages")
        self.pages_v = tk.StringVar(value="No pages scanned yet.")
        ttk.Label(pages, textvariable=self.pages_v, style="Muted.TLabel").pack(
            anchor="w", pady=(0, 5))
        button_row(pages, (("\u25c0 Move", lambda: self.move_page(-1)),
                           ("Move \u25b6", lambda: self.move_page(1)),
                           ("Delete", self.delete_page)))
        button_row(pages, (("Save...", self.save), ("Print", self.print_page),
                           ("Clear all", self.clear_pages)), pady=(6, 0))
        button_row(pages, (("Read text", self.read_text),
                           ("E-mail", self.mail_pages),
                           ("Open", self.open_page)), pady=(6, 0))
        button_row(pages, (("Stitch pages into one", self.stitch_pages),),
                   pady=(6, 0))

        nb = ttk.Notebook(side)
        nb.pack(fill="both", expand=True, pady=(8, 0))
        self.nb = nb
        scan_tab = frame(nb, padding=(0, 4, 0, 0))
        adj_tab = frame(nb, padding=(0, 4, 0, 0))
        fix_tab = frame(nb, padding=(0, 4, 0, 0))
        nb.add(scan_tab, text="Scan")
        nb.add(adj_tab, text="Adjust")
        clean_tab = frame(nb, padding=(0, 4, 0, 0))
        nb.add(fix_tab, text="Repair")
        nb.add(clean_tab, text="Clean")
        quick_tab = frame(nb, padding=(0, 4, 0, 0))
        nb.add(quick_tab, text="One click")

        # ---- Scan tab ----
        head(scan_tab, "Document type", top=6)
        button_row(scan_tab, [(name, lambda n=name: self.apply_preset(n))
                              for name in PRESETS])
        row = frame(scan_tab)          # heading, with the driver's options
        row.pack(fill="x", pady=(12, 5))
        ttk.Label(row, text="SETTINGS", style="Head.TLabel").pack(side="left")
        self.extra_v = tk.StringVar()
        btn = ttk.Button(scan_tab, textvariable=self.extra_v,
                         style="Small.TButton", command=self.scanner_options)
        btn.place(in_=row, relx=1.0, rely=0.5, anchor="e")
        self._lockable.append(btn)
        self._show_extra()
        grid = frame(scan_tab)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        self.mode_v = tk.StringVar(value=self.cfg.get("mode", "Color"))
        self.dpi_v = tk.StringVar(value=self.cfg.get("dpi", "300"))
        self.preset_v = tk.StringVar(value=self.cfg.get("paper", "A4"))
        rows = (("Mode", self.mode_v, list(cs.MODES)),
                ("Resolution", self.dpi_v,
                 [str(d) for d in self.model.dpis]),
                ("Paper", self.preset_v, list(cs.PAPER) + ["Custom"]))
        for r, (label, var, values) in enumerate(rows):
            ttk.Label(grid, text=label, style="Side.TLabel").grid(
                row=r, column=0, sticky="w", pady=2, padx=(0, 10))
            cb = ttk.Combobox(grid, textvariable=var, values=values,
                              state="readonly")
            cb.grid(row=r, column=1, sticky="ew", pady=2)
            cb.bind("<<ComboboxSelected>>", self._on_combo)
            if var is self.dpi_v:
                self.dpi_cb = cb
        if int(self.dpi_v.get()) not in self.model.dpis:
            self.dpi_v.set(str(self.model.nearest_dpi(int(self.dpi_v.get()))))

        head(scan_tab, "Scan area (mm)")
        area = frame(scan_tab)
        area.pack(fill="x")
        area.columnconfigure((1, 3), weight=1)
        self.vars = [tk.StringVar() for _ in range(4)]
        self.spins = []
        names = ("Left", "Top", "Width", "Height")
        limits = (self.bed_w, self.bed_h, self.bed_w, self.bed_h)
        for i, (name, var, lim) in enumerate(zip(names, self.vars, limits)):
            r, c = divmod(i, 2)
            ttk.Label(area, text=name, style="Side.TLabel").grid(
                row=r, column=c * 2, sticky="w", pady=2, padx=(0, 6))
            sp = ttk.Spinbox(area, textvariable=var, from_=0, to=lim,
                             increment=1, width=6, command=self._sel_from_vars)
            sp.grid(row=r, column=c * 2 + 1, sticky="ew", pady=2,
                    padx=(0, 10 if c == 0 else 0))
            sp.bind("<Return>", self._sel_from_vars)
            sp.bind("<FocusOut>", self._sel_from_vars)
            self.spins.append(sp)
        self.info = tk.StringVar()
        ttk.Label(scan_tab, textvariable=self.info, style="Muted.TLabel").pack(
            anchor="w", pady=(4, 6))
        button(scan_tab, "Auto-select from preview", self.auto_select).pack(
            fill="x")

        self.split_v = tk.BooleanVar(value=self.cfg.get("split", False))
        self.straighten_v = tk.BooleanVar(
            value=self.cfg.get("straighten", False))
        self.book_v = tk.BooleanVar(value=self.cfg.get("book", False))
        self.frames_v = tk.BooleanVar(value=self.cfg.get("frames", False))

        def one_of(mine, *others):     # a book is not split any other way
            return lambda: mine.get() and [o.set(False) for o in others]
        row = frame(scan_tab)
        row.pack(fill="x", pady=(10, 0))
        ttk.Checkbutton(row, text="Split into separate items",
                        variable=self.split_v, style="Side.TCheckbutton",
                        command=one_of(self.split_v, self.book_v)).pack(
            side="left")
        ttk.Checkbutton(row, text="Book", variable=self.book_v,
                        style="Side.TCheckbutton",
                        command=one_of(self.book_v, self.split_v,
                                       self.frames_v)).pack(side="right")
        row = frame(scan_tab)
        row.pack(fill="x", pady=(2, 0))
        ttk.Checkbutton(row, text="Straighten automatically",
                        variable=self.straighten_v,
                        style="Side.TCheckbutton").pack(side="left")
        # a strip or sheet of pictures: each picture becomes its own page
        ttk.Checkbutton(row, text="Photo strip", variable=self.frames_v,
                        style="Side.TCheckbutton",
                        command=one_of(self.frames_v, self.book_v)).pack(
            side="right")

        frame(scan_tab, height=10).pack()
        button(scan_tab, "Preview", self.start_preview).pack(fill="x",
                                                             pady=(0, 6))
        button(scan_tab, "Scan", self.start_scan, "Accent.TButton").pack(
            fill="x")

        # ---- Adjust tab ----
        self.adj_hint = tk.StringVar()
        ttk.Label(adj_tab, textvariable=self.adj_hint, style="Muted.TLabel",
                  wraplength=260, justify="left").pack(anchor="w", pady=(6, 6))
        self.adj_w = {}

        def slider(parent, label, lo, hi, start, cmd):
            row = frame(parent)
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=label, style="Side.TLabel", width=10).pack(
                side="left")
            val = ttk.Label(row, text=str(start), style="Muted.TLabel",
                            width=5, anchor="e")
            val.pack(side="right")
            var = tk.DoubleVar(value=start)
            sc = ttk.Scale(row, from_=lo, to=hi, variable=var,
                           command=lambda v: cmd(float(v)))
            sc.pack(side="left", fill="x", expand=True, padx=(4, 4))
            return var, val, sc

        for label, key, lo, hi in SLIDERS:
            self.adj_w[key] = slider(
                adj_tab, label, lo, hi, 0,
                lambda v, k=key: self._on_slider(k, v))
        self.auto_v = tk.BooleanVar(value=False)
        self.auto_cb = ttk.Checkbutton(
            adj_tab, text="Auto tone (stretch levels)", variable=self.auto_v,
            style="Side.TCheckbutton", command=self._on_auto)
        self.auto_cb.pack(anchor="w", pady=(6, 0))
        self.invert_v = tk.BooleanVar(value=False)
        self.invert_cb = ttk.Checkbutton(
            adj_tab, text="Negative (invert colours)", variable=self.invert_v,
            style="Side.TCheckbutton", command=self._on_invert)
        self.invert_cb.pack(anchor="w", pady=(2, 8))
        button_row(adj_tab, (("Straighten", self.straighten_page),
                             ("Crop to item", self.crop_page)))
        button_row(adj_tab, (("\u21ba Left", lambda: self.rotate_page(90)),
                             ("Right \u21bb", lambda: self.rotate_page(-90)),
                             ("Flip", self.flip_page)), pady=(6, 0))
        button_row(adj_tab, (("Reset", self.reset_adjust),
                             ("Apply to all", self.adjust_all)), pady=(6, 0))

        # ---- Repair tab ----
        # One tool at a time works on the page with the mouse:
        # "" none, "brush" paint over an object, "redeye", "picker".
        self.tool_v = tk.StringVar(value="")

        def tool(parent, text, name, pady=(0, 0)):
            ttk.Checkbutton(parent, text=text, variable=self.tool_v,
                            onvalue=name, offvalue="",
                            style="Side.TCheckbutton",
                            command=self._on_tool).pack(anchor="w", pady=pady)

        head(fix_tab, "Colour", top=6)
        self.restore_v = tk.BooleanVar(value=False)
        self.restore_cb = ttk.Checkbutton(
            fix_tab, text="Fix faded or red-tinted colours",
            variable=self.restore_v, style="Side.TCheckbutton",
            command=self._on_restore)
        self.restore_cb.pack(anchor="w", pady=(0, 2))
        for label, key, lo, hi in REPAIR_SLIDERS:
            self.adj_w[key] = slider(
                fix_tab, label, lo, hi, 0,
                lambda v, k=key: self._on_slider(k, v))
        tool(fix_tab, "Click something white or gray", "picker")

        head(fix_tab, "Dust and scratches")
        self.dust_w = slider(fix_tab, "Strength", 0, 100, 50,
                             lambda v: self.dust_w[1].configure(
                                 text=str(int(round(v)))))
        self.dust_lines_v = tk.BooleanVar(value=False)
        ttk.Checkbutton(fix_tab, text="Also dark lines (a hair)",
                        variable=self.dust_lines_v,
                        style="Side.TCheckbutton").pack(anchor="w",
                                                        pady=(0, 6))
        button(fix_tab, "Remove dust and scratches", self.remove_dust).pack(
            fill="x")

        head(fix_tab, "Retouch with the mouse")
        self.brush_w = slider(fix_tab, "Brush mm", 1, 30, 5,
                              lambda v: (self.brush_w[1].configure(
                                  text=str(int(round(v)))),
                                  self._brush_ring()))
        tool(fix_tab, "Paint over an object to remove it", "brush")
        self.ai_v = tk.BooleanVar(value=bool(self.cfg.get("ai_fill")) and any(
            f.is_dir() and any(f.glob("*.onnx")) for f in (
                cs.MODEL_DIR, cs.APP_DIR / "models",
                cs.APP_DIR.parent / "models")))
        ttk.Checkbutton(fix_tab, text="Fill the gap with AI", variable=
                        self.ai_v, style="Side.TCheckbutton", command=
                        self._on_ai).pack(anchor="w", padx=(18, 0),
                                          pady=(2, 0))
        tool(fix_tab, "Fix red eyes (click each eye)", "redeye",
             pady=(2, 8))
        button(fix_tab, "Undo last repair", self.undo_repair).pack(fill="x")

        # ---- Clean tab ----
        head(clean_tab, "Printed pictures", top=6)
        button(clean_tab, "Remove print dots", self.descreen_page).pack(
            fill="x")
        head(clean_tab, "Noise")
        self.noise_w = slider(clean_tab, "Strength", 0, 100, 50,
                              lambda v: self.noise_w[1].configure(
                                  text=str(int(round(v)))))
        button(clean_tab, "Reduce noise", self.denoise_page).pack(
            fill="x", pady=(4, 0))
        head(clean_tab, "Documents")
        self.paper_w = slider(clean_tab, "Strength", 0, 100, 50,
                              lambda v: self.paper_w[1].configure(
                                  text=str(int(round(v)))))
        button(clean_tab, "Whiten paper, remove show-through",
               self.clean_page).pack(fill="x", pady=(4, 6))
        button(clean_tab, "Remove punch holes", self.punch_page).pack(
            fill="x")
        frame(clean_tab, height=14).pack()
        button(clean_tab, "Undo last repair", self.undo_repair).pack(fill="x")

        # ---- One click tab: every profile as a button with a note ----
        foot = frame(quick_tab)
        foot.pack(side="bottom", fill="x")
        button(foot, "Save current settings as a profile...",
               self.profile_dialog).pack(fill="x", pady=(8, 5))
        row = frame(foot)
        row.pack(fill="x")
        self.skip_blank_v = tk.BooleanVar(
            value=self.cfg.get("skip_blank", False))
        ttk.Checkbutton(row, text="Skip blank pages",
                        variable=self.skip_blank_v, style="Side.TCheckbutton",
                        command=lambda: self.cfg.__setitem__(
                            "skip_blank", bool(self.skip_blank_v.get()))
                        ).pack(side="left")
        button(row, "Save folder...", self.choose_quick_dir,
               "Small.TButton").pack(side="right")
        holder = frame(quick_tab)      # the list scrolls when it grows long
        holder.pack(fill="both", expand=True, pady=(6, 0))
        self.quick_canvas = tk.Canvas(holder, bg=CARD, highlightthickness=0,
                                      bd=0, width=10, height=10)
        self.quick_bar = ttk.Scrollbar(holder, orient="vertical",
                                       command=self.quick_canvas.yview)
        self.quick_canvas.configure(yscrollcommand=self.quick_bar.set)
        self.quick_canvas.pack(side="left", fill="both", expand=True)
        self.quick_list = frame(self.quick_canvas)
        self._quick_win = self.quick_canvas.create_window(
            0, 0, anchor="nw", window=self.quick_list)
        self._quick_btns, self._quick_notes = [], []
        self._quick_scrolls = False
        self.quick_canvas.bind("<Configure>", self._quick_layout)
        self.quick_list.bind("<Configure>", self._quick_layout)

        # ---- right side: view switch, canvas, page strip, status line ----
        bottom = ttk.Frame(main, padding=(12, 6, 12, 8))
        bottom.pack(side="bottom", fill="x")
        self.status = tk.StringVar(value="Ready.")
        ttk.Label(bottom, textvariable=self.status, style="Status.TLabel").pack(
            side="left")
        self.prog = ttk.Progressbar(bottom, maximum=100, length=180)
        self.prog.pack(side="right")
        self.stop_btn = ttk.Button(bottom, text="Stop", style="Small.TButton",
                                   command=self.stop_scan, state="disabled")
        self.stop_btn.pack(side="right", padx=(0, 8))
        self._cancel = threading.Event()

        self.strip = tk.Canvas(main, height=self.thumb_h + 30, bg=BG,
                               highlightthickness=0)
        self.strip.pack(side="bottom", fill="x", padx=12)
        self.strip.bind("<MouseWheel>", lambda e: self.strip.xview_scroll(
            -1 if e.delta > 0 else 1, "units"))

        top = ttk.Frame(main, padding=(12, 10, 12, 0))
        top.pack(side="top", fill="x")
        self.view_btn = {}
        for name, text in (("glass", "Glass"), ("page", "Page")):
            b = ttk.Button(top, text=text, style="View.TButton",
                           command=lambda n=name: self.set_view(n))
            b.pack(side="left")
            self.view_btn[name] = b
        ttk.Frame(top, width=14).pack(side="left")
        for text, cmd in (("\u2212", lambda: self.zoom_by(1 / 1.5)),
                          ("Fit", self.zoom_fit),
                          ("1:1", self.zoom_actual),
                          ("+", lambda: self.zoom_by(1.5))):
            ttk.Button(top, text=text, style="Small.TButton", width=4,
                       command=cmd).pack(side="left", padx=(0, 3))
        hold = ttk.Button(top, text="Compare", style="Small.TButton")
        hold.pack(side="left", padx=(8, 0))
        hold.bind("<ButtonPress-1>", lambda e: self._compare(True))
        hold.bind("<ButtonRelease-1>", lambda e: self._compare(False))
        self.caption = tk.StringVar()
        ttk.Label(top, textvariable=self.caption, style="Status.TLabel").pack(
            side="right")

        self.canvas = tk.Canvas(main, bg=STAGE, highlightthickness=0,
                                cursor="crosshair")
        self.canvas.pack(side="top", fill="both", expand=True,
                         padx=(12, 12), pady=(0, 8))
        self.canvas.bind("<Configure>", lambda e: self._later("redraw", 40,
                                                              self._redraw))
        self.canvas.bind("<Motion>", self._on_hover)
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Leave>", lambda e: self._brush_ring())
        self.canvas.bind("<MouseWheel>", self._on_wheel)
        for button in (2, 3):              # middle or right button: pan
            self.canvas.bind(f"<ButtonPress-{button}>", self._pan_start)
            self.canvas.bind(f"<B{button}-Motion>", self._pan_move)
        for key, cmd in (("<plus>", lambda e: self.zoom_by(1.5)),
                         ("<equal>", lambda e: self.zoom_by(1.5)),
                         ("<minus>", lambda e: self.zoom_by(1 / 1.5)),
                         ("<Key-0>", lambda e: self.zoom_fit()),
                         ("<Key-1>", lambda e: self.zoom_actual()),
                         ("<KeyPress-c>", lambda e: self._compare(True)),
                         ("<KeyRelease-c>", lambda e: self._compare(False))):
            self.canvas.bind(key, cmd)
        self._mark_view()

    def _later(self, name, ms, fn):
        """Run fn after ms, replacing any pending call with the same name."""
        job = self._jobs.pop(name, None)
        if job:
            self.root.after_cancel(job)

        def run():
            self._jobs.pop(name, None)
            fn()
        self._jobs[name] = self.root.after(ms, run)

    # ---- views ----
    def set_view(self, view):
        if view == "page" and not self.pages:
            self.status.set("Scan a page first.")
            return
        self.view = view
        self._mark_view()
        self._redraw()

    def _mark_view(self):
        for name, b in self.view_btn.items():
            b.configure(style="ViewOn.TButton" if name == self.view
                        else "View.TButton")

    def _redraw(self):
        if self.canvas.winfo_width() < 50 or self.canvas.winfo_height() < 50:
            return
        if self.view == "page" and self.pages:
            self._draw_page()
        else:
            self.view = "glass"
            self._mark_view()
            self._draw_glass()

    # ---- page view ----
    def _draw_page(self):
        c = self.canvas
        c.configure(cursor="crosshair" if self.tool_v.get() else "arrow")
        cw, ch = c.winfo_width(), c.winfo_height()
        page = self.pages[self.current]
        first = self._comparing            # show the scan as it came
        w, h = (page.original if first else page.img).size
        self._fit = min((cw - 2 * self.pad) / w, (ch - 2 * self.pad) / h)
        self.zoom = min(max(1.0, self.zoom), max(1.0, MAX_ZOOM / self._fit))
        scale = self._fit * self.zoom      # screen px per page px
        # fitted: just big enough for the screen; zoomed: one full-size
        # picture for every zoom step, prepared once
        side = int(min(max(w, h), VIEW_CAP) if self.zoom > 1 else
                   min(max(w, h), max(64, round(max(w, h) * scale))))
        img = page.first(side) if first else page.view(side)
        k = img.width / w                  # picture px per page px
        # the part of the page that is on screen, in page px
        vw = min(w, cw / scale) if self.zoom > 1 else w
        vh = min(h, ch / scale) if self.zoom > 1 else h
        cx = min(max(self.pan[0] * w, vw / 2), w - vw / 2)
        cy = min(max(self.pan[1] * h, vh / 2), h - vh / 2)
        self.pan = (cx / w, cy / h)
        left, top = cx - vw / 2, cy - vh / 2
        part = img.crop((round(left * k), round(top * k),
                         round((left + vw) * k), round((top + vh) * k)))
        if part.mode == "1":
            part = part.convert("L")
        size = (max(1, round(vw * scale)), max(1, round(vh * scale)))
        if part.size != size:              # big pixels when far zoomed in
            part = part.resize(size, Image.NEAREST if scale > 2.5 * k
                               else Image.BILINEAR if scale > k
                               else Image.LANCZOS)
        self._photo = ImageTk.PhotoImage(part)
        c.delete("all")
        x0, y0 = (cw - size[0]) / 2, (ch - size[1]) / 2
        c.create_image(x0, y0, image=self._photo, anchor="nw")
        # where page pixel (0, 0) is on the canvas, and screen px per page px
        self._page_geo = (x0 - left * scale, y0 - top * scale, scale)
        self._stroke = None
        kind = "black & white" if page.bw else (
            "colour" if page.img.mode == "RGB" else "gray")
        note = "the scan as it came" if first else (
            f"{round(scale * 100)}%" if self.zoom > 1 else "")
        if cw >= 820:
            parts = [f"{w} x {h} px", f"{page.dpi} dpi", kind, note]
        elif note:                         # a narrow window: only the news
            parts = [f"{page.dpi} dpi" if not first else "", note]
        else:
            parts = [f"{w}x{h}", f"{page.dpi} dpi"]
        self.caption.set("  \u00b7  ".join(x for x in parts if x))

    # ---- zoom, pan, compare (page view) ----
    def _zoomable(self):
        return (self.view == "page" and bool(self.pages)
                and self._page_geo is not None)

    def zoom_by(self, factor, at=None):
        """Zoom the page view; `at` is the canvas point that stays put."""
        if not self._zoomable():
            return
        c = self.canvas
        cw, ch = c.winfo_width(), c.winfo_height()
        x0, y0, scale = self._page_geo
        w, h = self.pages[self.current].img.size
        ax, ay = at if at else (cw / 2, ch / 2)
        px, py = (ax - x0) / scale, (ay - y0) / scale   # page point there
        self.zoom = min(max(1.0, self.zoom * factor),
                        max(1.0, MAX_ZOOM / self._fit))
        if abs(self.zoom - 1) < 0.02:
            self.zoom = 1.0
        new = self._fit * self.zoom
        self.pan = ((px + (cw / 2 - ax) / new) / w,
                    (py + (ch / 2 - ay) / new) / h)
        self._redraw()

    def zoom_fit(self):
        self.zoom, self.pan = 1.0, (0.5, 0.5)
        if self._zoomable():
            self._redraw()

    def zoom_actual(self):
        """One page pixel per screen pixel."""
        if self._zoomable():
            self.zoom_by(1 / (self._fit * self.zoom))

    def _on_wheel(self, e):
        if self._zoomable():
            self.zoom_by(1.25 if e.delta > 0 else 1 / 1.25, (e.x, e.y))

    def _pan_start(self, e):
        self.canvas.focus_set()
        self._grab = (e.x, e.y, self.pan) if self._zoomable() else None

    def _pan_move(self, e):
        if not self._grab or not self._zoomable():
            return
        gx, gy, (px, py) = self._grab
        scale = self._page_geo[2]
        w, h = self.pages[self.current].img.size
        self.pan = (px - (e.x - gx) / scale / w, py - (e.y - gy) / scale / h)
        self._later("page", 8, self._redraw)

    def _compare(self, on):
        if on == self._comparing or (on and not self._zoomable()):
            return
        self._comparing = on
        if self.view == "page" and self.pages:
            self._redraw()

    # ---- glass view ----
    def _draw_glass(self):
        c = self.canvas
        c.configure(cursor="crosshair")
        self.caption.set("Drag on the glass to choose what to scan")
        cw, ch = c.winfo_width(), c.winfo_height()
        r, pad = self.ruler, self.pad
        self.scale = max(0.3, min((cw - r - 2 * pad) / self.bed_w,
                                  (ch - r - 2 * pad) / self.bed_h))
        bw, bh = round(self.bed_w * self.scale), round(self.bed_h * self.scale)
        self.bw, self.bh = bw, bh
        self.ox = r + (cw - r - bw) // 2
        self.oy = r + (ch - r - bh) // 2
        if self.preview is not None:
            self.bright = self.preview.resize((bw, bh), Image.LANCZOS)
            self.dim = ImageEnhance.Brightness(self.bright).enhance(0.45)
        else:
            self.bright = Image.new("RGB", (bw, bh), "#f4f5f7")
            self.dim = Image.new("RGB", (bw, bh), "#6e7076")

        c.delete("all")
        ox, oy, s = self.ox, self.oy, self.scale
        for mm in range(0, int(self.bed_w) + 1, 10):      # top ruler
            x = ox + mm * s
            big = mm % 50 == 0
            c.create_line(x, oy - (9 if big else 4), x, oy - 1, fill="#8b919c")
            if big:
                c.create_text(x, oy - 17, text=str(mm), fill="#aab0ba",
                              font=("Segoe UI", 8))
        for mm in range(0, int(self.bed_h) + 1, 10):      # left ruler
            y = oy + mm * s
            big = mm % 50 == 0
            c.create_line(ox - (9 if big else 4), y, ox - 1, y, fill="#8b919c")
            if big:
                c.create_text(ox - 12, y, text=str(mm), fill="#aab0ba",
                              font=("Segoe UI", 8), anchor="e")
        self.img_item = c.create_image(ox, oy, anchor="nw")
        c.create_rectangle(ox - 1, oy - 1, ox + bw, oy + bh, outline="#6b7280")
        if self.preview is None:
            c.create_text(ox + bw / 2, oy + bh / 2, fill="#9ca3af",
                          font=("Segoe UI", 11), justify="center",
                          text="Press Preview to see\nwhat is on the glass")
        self.rect_item = c.create_rectangle(0, 0, 0, 0, outline=ACCENT, width=2)
        self.tag_bg = c.create_rectangle(0, 0, 0, 0, fill=ACCENT, outline="")
        self.tag_item = c.create_text(0, 0, anchor="w", fill="white",
                                      font=("Segoe UI Semibold", 9))
        self.handle_items = {k: c.create_rectangle(
            0, 0, 0, 0, fill="white", outline=ACCENT) for k in HANDLES}
        self.live_item = c.create_image(0, 0, anchor="nw")
        c.tag_lower(self.live_item, self.rect_item)
        self.live_line = c.create_line(0, 0, 0, 0, fill=ACCENT, width=2)
        self.park_line = c.create_line(0, 0, 0, 0, fill="#f59e0b", width=2,
                                       dash=(6, 4))
        self.park_tag = c.create_text(0, 0, anchor="se", fill="#f59e0b",
                                      font=("Segoe UI", 8), text="")
        self._draw_selection()
        self._draw_live()
        self._show_parking()

    # ---- the scan, as it comes in ----
    def _on_live(self, area, picture, fraction):
        """From the scan's thread: the part of `area` scanned so far."""
        self._live = (area, picture, fraction)
        if not self._live_due:
            self._live_due = True
            self.root.after(0, self._draw_live)

    def _show_parking(self):
        """Draw the scan bar on its way home after a scan, until it is there.
        Its place is an estimate (cs.parking_bar)."""
        if not cs.parking():
            return
        if self._park_loop:
            self._park_tick(again=False)   # redraw now, the loop goes on
        else:
            self._park_loop = True
            self._park_tick()

    def _park_tick(self, again=True):
        bar = cs.parking_bar()
        idle = not self.busy or self._waiting_home
        if self._glass_ready():
            c = self.canvas
            if bar:
                y = self.oy + min(self.bh, round(bar[0] * self.scale))
                c.coords(self.park_line, self.ox, y, self.ox + self.bw, y)
                c.coords(self.park_tag, self.ox + self.bw - 4, y - 3)
                c.itemconfigure(self.park_tag,
                                text="\u25b2 scan bar returning home")
            else:
                c.coords(self.park_line, 0, 0, 0, 0)
                c.itemconfigure(self.park_tag, text="")
        if bar and idle:               # the idle progress bar counts down too
            total = bar[1] / max(1e-6, bar[0]) * cs._park.get("bottom", 0)
            self.prog["value"] = 100 * bar[1] / max(total, 0.5)
        if not again:
            return
        if bar is None:
            self._park_loop = False
            if idle:
                self.prog["value"] = 0
            return
        self.root.after(80, self._park_tick)

    def _draw_live(self):
        self._live_due = False
        if not self._glass_ready():
            return
        c = self.canvas
        if not self._live or not self.busy:
            self._live = self._live_photo = None
            c.itemconfigure(self.live_item, image="")
            c.coords(self.live_line, 0, 0, 0, 0)
            return
        (l, t, w, h), picture, fraction = self._live
        s = self.scale
        x0, y0 = round(l * s), round(t * s)
        pw = max(1, min(round(w * s), self.bw - x0))
        ph = max(1, min(round(h * s * fraction), self.bh - y0))
        picture = picture.resize((pw, ph), Image.BILINEAR)
        if self._live_bw:              # as the page will look
            picture = picture.convert("L").point(
                lambda v: 255 if v >= cs.BW_THRESHOLD else 0)
        self._live_photo = ImageTk.PhotoImage(picture.convert("RGB"))
        c.itemconfigure(self.live_item, image=self._live_photo)
        c.coords(self.live_item, self.ox + x0, self.oy + y0)
        if fraction < 1:               # where the carriage is
            y = self.oy + y0 + ph
            c.coords(self.live_line, self.ox + x0, y, self.ox + x0 + pw, y)
        else:
            c.coords(self.live_line, 0, 0, 0, 0)

    def _glass_ready(self):
        return self.view == "glass" and hasattr(self, "img_item")

    def _sel_px(self):
        x, y, w, h = self.sel
        s = self.scale
        return (round(x * s), round(y * s), round((x + w) * s),
                round((y + h) * s))

    def _handle_pos(self):
        x0, y0, x1, y1 = self._sel_px()
        xm, ym = (x0 + x1) // 2, (y0 + y1) // 2
        pts = {"nw": (x0, y0), "n": (xm, y0), "ne": (x1, y0), "e": (x1, ym),
               "se": (x1, y1), "s": (xm, y1), "sw": (x0, y1), "w": (x0, ym)}
        return {k: (self.ox + px, self.oy + py) for k, (px, py) in pts.items()}

    def _draw_selection(self):
        if not self._glass_ready():
            return
        c = self.canvas
        x0, y0, x1, y1 = self._sel_px()
        x1, y1 = min(x1, self.bw), min(y1, self.bh)
        img = self.dim.copy()
        if x1 > x0 and y1 > y0:
            img.paste(self.bright.crop((x0, y0, x1, y1)), (x0, y0))
        self._photo = ImageTk.PhotoImage(img)
        c.itemconfigure(self.img_item, image=self._photo)
        ox, oy = self.ox, self.oy
        c.coords(self.rect_item, ox + x0, oy + y0, ox + x1, oy + y1)
        hs = self.hs
        for k, (hx, hy) in self._handle_pos().items():
            c.coords(self.handle_items[k], hx - hs, hy - hs, hx + hs, hy + hs)
        text = f"{_fmt(self.sel[2])} x {_fmt(self.sel[3])} mm"
        ty = oy + y0 + 13 if y0 < 24 else oy + y0 - 12
        c.itemconfigure(self.tag_item, text=text)
        c.coords(self.tag_item, ox + x0 + 8, ty)
        bb = c.bbox(self.tag_item)
        c.coords(self.tag_bg, bb[0] - 5, bb[1] - 2, bb[2] + 5, bb[3] + 2)

    # ---- selection ----
    def set_selection(self, sel, custom=True):
        x, y, w, h = sel
        x = min(max(0.0, x), self.bed_w - MIN_MM)
        y = min(max(0.0, y), self.bed_h - MIN_MM)
        w = min(max(MIN_MM, w), self.bed_w - x)
        h = min(max(MIN_MM, h), self.bed_h - y)
        self.sel = [x, y, w, h]
        if custom:
            self.preset_v.set("Custom")
        self._syncing = True
        for var, v in zip(self.vars, self.sel):
            var.set(_fmt(v))
        self._syncing = False
        self._update_info()
        self._draw_selection()

    def _sel_from_vars(self, _=None):
        if self._syncing:
            return
        try:
            vals = [float(v.get().replace(",", ".")) for v in self.vars]
        except ValueError:
            vals = list(self.sel)
        if [round(v, 1) for v in vals] != [round(v, 1) for v in self.sel]:
            self.set_selection(vals)
        else:
            self.set_selection(self.sel, custom=False)

    def _on_combo(self, event):
        event.widget.selection_clear()
        name = self.preset_v.get()
        if event.widget.cget("textvariable") == str(self.preset_v) \
                and name in cs.PAPER:
            w, h = self.model.bed if name == "Full bed" else cs.PAPER[name]
            self.set_selection((0, 0, w, h), custom=False)
        self._update_info()

    def apply_preset(self, name):
        mode, dpi = PRESETS[name]
        dpi = str(self.model.nearest_dpi(int(dpi)))
        self.mode_v.set(mode)
        self.dpi_v.set(dpi)
        self._update_info()
        self.status.set(f"{name}: {mode.lower()}, {dpi} dpi.")

    def _update_info(self):
        dpi = int(self.dpi_v.get())
        w = round(self.sel[2] / 25.4 * dpi)
        h = round(self.sel[3] / 25.4 * dpi)
        per = {"Color": 3}.get(self.mode_v.get(), 1)
        self.info.set(f"{w} x {h} px  \u00b7  about {w * h * per / 1e6:.1f} MB")

    def auto_select(self):
        if self.preview is None:
            messagebox.showinfo("Auto-select", "Run a preview first.")
            return
        box = cs.detect_content(self.preview_raw.convert("RGB"),
                                self.model.bed)
        if box is None:
            messagebox.showinfo("Auto-select",
                                "Could not find anything on the glass.")
            return
        self.set_view("glass")
        self.set_selection(box)
        if box[2] * box[3] > 0.93 * self.bed_w * self.bed_h:
            # typical with the lid open in a lit room: the empty glass then
            # scans as uneven gray, which cannot be told from an item
            self.status.set("Everything looks covered - close the lid, or "
                            "drag the area by hand.")
        else:
            self.status.set("Area set around what was found on the glass.")

    # ---- mouse on the glass ----
    def _to_mm(self, e):
        return ((e.x - self.ox) / self.scale, (e.y - self.oy) / self.scale)

    def _hit(self, e):
        if not self._glass_ready():
            return None
        tol = self.hs + 3
        for k, (hx, hy) in self._handle_pos().items():
            if abs(e.x - hx) <= tol and abs(e.y - hy) <= tol:
                return k
        x0, y0, x1, y1 = self._sel_px()
        px, py = e.x - self.ox, e.y - self.oy
        if x0 < px < x1 and y0 < py < y1:
            return "move"
        return None

    # ---- painting over something on the page (Repair tab) ----
    def _tool(self):
        """The mouse tool in use on the page, or "" (see tool_v)."""
        if (self.view == "page" and self.pages and not self.busy
                and self._page_geo is not None):
            return self.tool_v.get()
        return ""

    def _brushing(self):
        return self._tool() == "brush"

    def _brush_px(self):
        """Brush width in pixels of the page."""
        page = self._page()
        mm = int(round(self.brush_w[0].get()))
        return max(2.0, mm / 25.4 * page.dpi)

    def _brush_ring(self, e=None):
        """The circle that shows the brush under the mouse (None: hide it)."""
        c = self.canvas
        c.delete("brush_ring")
        if e is None or self._tool() not in ("brush", "redeye"):
            return
        r = self._brush_px() * self._page_geo[2] / 2
        c.create_oval(e.x - r, e.y - r, e.x + r, e.y + r, outline="#000000",
                      width=3, tags="brush_ring")
        c.create_oval(e.x - r, e.y - r, e.x + r, e.y + r, outline="#ffffff",
                      width=1, tags="brush_ring")

    def _warm_ai(self):
        """The brush was switched on with the AI fill ticked: start loading
        the model now, so it is there when the first stroke is done."""
        if self.ai_v.get():
            try:
                import repair
                repair.warm_up()
            except ImportError:
                pass

    def _on_tool(self):
        name = self.tool_v.get()
        if name:
            page = self._need_page()
            if page is None:
                self.tool_v.set("")
                return
            if name != "brush" and (page.img.mode != "RGB" or page.bw):
                self.tool_v.set("")
                self.status.set("That needs a colour page.")
                return
            if self.view != "page":
                self.set_view("page")
            self.status.set({
                "brush": "Paint over what should go, then let go of the "
                         "mouse button.",
                "redeye": "Click each red eye. The circle shows how far "
                          "around the click it looks.",
                "picker": "Click something that should be white or gray.",
            }[name])
            if name == "brush":
                self._warm_ai()
        if self.view == "page":
            self.canvas.configure(cursor="crosshair" if name else "arrow")
        self._brush_ring()

    def _page_point(self, e):
        """The pixel of the stored page under a canvas event."""
        import repair
        x0, y0, scale = self._page_geo
        page = self._page()
        return repair.to_image_point((e.x - x0) / scale, (e.y - y0) / scale,
                                     page.img.size, page.adj["angle"])

    def _click_tool(self, e):
        """Red eye and white point: one click on the page."""
        page, name = self._page(), self._tool()
        try:
            import repair
        except ImportError as err:
            self.tool_v.set("")
            self._on_tool()
            messagebox.showerror("Repair", "This needs the numpy package "
                                 f"({err}).\n\nRun setup.bat.")
            return
        x, y = self._page_point(e)
        if not (0 <= x < page.img.width and 0 <= y < page.img.height):
            self.status.set("That was outside the page.")
            return
        if name == "redeye":
            found = repair.red_eye(page.img, x, y, self._brush_px() / 2)
            if found is None:
                self.status.set("No red eye found there. Click on the red, "
                                "or make the brush bigger.")
                return
            page.patch(*found)
            self._page_changed(page, pixels=True)
            self.status.set("Red eye fixed. Click the next one, or untick "
                            "the tool when done.")
        else:
            img = page.img
            if page.adj.get("invert"):     # pick from what is shown
                img = ImageOps.invert(img.crop((
                    max(0, int(x) - 12), max(0, int(y) - 12),
                    int(x) + 13, int(y) + 13)))
                x, y = min(x, 12), min(y, 12)
            gains = repair.white_point(img, x, y,
                                       max(2, round(page.dpi / 100)))
            if gains is None:
                self.status.set("That spot is too dark to go by. Click "
                                "something lighter.")
                return
            page.adj["balance"] = gains
            self.tool_v.set("")
            self._on_tool()
            self._page_changed(page)
            self.status.set("Colours balanced on that spot. Reset on the "
                            "Adjust tab takes it back.")

    def _brush_paint(self, e):
        c = self.canvas
        self._stroke.append((e.x, e.y))
        width = max(2, self._brush_px() * self._page_geo[2])
        pts = self._stroke[-2:] if len(self._stroke) > 1 else [(e.x, e.y)] * 2
        c.create_line(*pts[0], *pts[1], width=width, fill=BRUSH,
                      capstyle="round", stipple="gray50", tags="brush_paint")
        self._brush_ring(e)

    def _on_ai(self):
        """The AI fill was ticked: it needs its model, an 88 MB download."""
        if not self.ai_v.get():
            self.cfg["ai_fill"] = False
            return
        try:
            import repair
            ready, missing = repair.ai_ready(), repair.cv2 is None
        except ImportError:
            ready, missing = False, True
        if ready:
            self.cfg["ai_fill"] = True
            repair.warm_up()
            return
        self.ai_v.set(False)
        if missing:
            messagebox.showerror(
                "AI fill", "The AI fill needs the OpenCV package.\n\nRun "
                "setup.bat, or: pip install opencv-python-headless")
            return
        if self.busy or not messagebox.askyesno(
                "AI fill", "The AI fill needs its model: a file of 88 MB, "
                "downloaded once from OpenCV's page on huggingface.co and "
                f"kept in\n{repair.MODEL_DIR}\n\nIt is the LaMa "
                "inpainting model. It runs on this PC; your scans are not "
                "sent anywhere.\n\nDownload it now?"):
            return
        cancel = threading.Event()

        def job(progress):
            try:
                return repair.download_model(progress, cancel)
            except Exception as e:
                return e

        def done(result):
            self.stop_btn.configure(state="disabled", command=self.stop_scan)
            if isinstance(result, Exception):
                self.status.set("The AI model was not downloaded.")
                messagebox.showerror("AI fill", str(result))
                return
            self.ai_v.set(True)
            self.cfg["ai_fill"] = True
            repair.warm_up()
            self.status.set("The AI fill is ready: paint over what to "
                            "remove.")
        self._work("Downloading the AI model (88 MB)...", job, done,
                   failed="The download failed")
        if self.busy:                      # Stop ends the download
            self.stop_btn.configure(state="normal", command=cancel.set)

    def _brush_apply(self):
        stroke, self._stroke = self._stroke, None
        page = self._page()
        if not stroke or page is None:
            return
        x0, y0, scale = self._page_geo
        import repair
        if repair.cv2 is None:
            self.canvas.delete("brush_paint")
            self.tool_v.set("")
            self._on_tool()
            self.status.set("Nothing was removed.")
            messagebox.showerror(
                "Remove an object", "Removing objects needs the OpenCV "
                "package.\n\nRun setup.bat, or: "
                "pip install opencv-python-headless")
            return
        path = [repair.to_image_point((x - x0) / scale, (y - y0) / scale,
                                      page.img.size, page.adj["angle"])
                for x, y in stroke]
        if page.img.mode not in ("L", "RGB"):
            page.img = page.img.convert("L" if page.img.mode == "1" else "RGB")
        img, width = page.img, self._brush_px()
        self.canvas.configure(cursor="watch")
        ai = bool(self.ai_v.get()) and repair.ai_ready()

        def job(progress):
            try:
                return repair.remove_object(img, path, width, progress, ai=ai)
            except Exception as e:         # shown by done(), which tidies up
                cs._log(f"object removal failed: {e!r}")
                return e

        def done(found):
            if self.view == "page":
                self.canvas.configure(
                    cursor="crosshair" if self.tool_v.get() else "arrow")
            if isinstance(found, Exception):
                self.canvas.delete("brush_paint")
                self.status.set("Nothing was removed.")
                messagebox.showerror("Remove an object", str(found))
                return
            if page not in self.pages or page.img is not img:
                return                     # the page changed meanwhile
            if found is None:
                self.canvas.delete("brush_paint")
                self.status.set("That was outside the page.")
                return
            box, patch = found
            page.patch(box, patch)
            self._page_changed(page, pixels=True)
            self.status.set("Removed. Not right? Press \"Undo last repair\" "
                            "and paint it again, a little wider.")
        self._work("Loading the AI model (half a minute, once per start)..."
                   if ai and not repair.ai_loaded() else
                   "Removing it and filling the gap...", job, done,
                   failed="Removing the object failed")

    def _on_hover(self, e):
        if self._tool():
            self._brush_ring(e)
        elif self._glass_ready() and not self.drag:
            self.canvas.configure(cursor=CURSORS[self._hit(e)])

    def _on_press(self, e):
        self.canvas.focus_set()
        if self._brushing():
            self._stroke = []
            self._brush_paint(e)
            return
        if self._tool():
            self._click_tool(e)
            return
        if self.view == "page":
            self._pan_start(e)
            return
        if self.busy or not self._glass_ready():
            return
        kind = self._hit(e) or "new"
        mx, my = self._to_mm(e)
        if kind == "new":
            mx = min(max(0.0, mx), self.bed_w)
            my = min(max(0.0, my), self.bed_h)
        self.drag = (kind, mx, my, list(self.sel))

    def _on_drag(self, e):
        if self._stroke is not None:
            if self._brushing():
                self._brush_paint(e)
            return
        if self._tool():
            return
        if self.view == "page":
            self._pan_move(e)
            return
        if not self.drag or not self._glass_ready():
            return
        kind, sx, sy, (x, y, w, h) = self.drag
        mx, my = self._to_mm(e)
        dx, dy = mx - sx, my - sy
        if kind == "move":
            nx = min(max(0.0, x + dx), self.bed_w - w)
            ny = min(max(0.0, y + dy), self.bed_h - h)
            self.set_selection((nx, ny, w, h))
            return
        if kind == "new":
            cx = min(max(0.0, mx), self.bed_w)
            cy = min(max(0.0, my), self.bed_h)
            l, r = sorted((sx, cx))
            t, b = sorted((sy, cy))
            if r - l < 1 or b - t < 1:
                return
        else:
            l, t, r, b = x, y, x + w, y + h
            if "w" in kind:
                l = min(max(0.0, l + dx), r - MIN_MM)
            if "e" in kind:
                r = max(min(self.bed_w, r + dx), l + MIN_MM)
            if "n" in kind:
                t = min(max(0.0, t + dy), b - MIN_MM)
            if "s" in kind:
                b = max(min(self.bed_h, b + dy), t + MIN_MM)
        self.set_selection((l, t, r - l, b - t))

    def _on_release(self, _):
        self.drag = None
        self._grab = None
        if self._stroke is not None:
            self._brush_apply()

    # ---- background work ----
    def _lock(self, busy):
        self.busy = busy
        for b in self._lockable:
            b.configure(state="disabled" if busy else "normal")
        self.scanner_cb.configure(state="disabled" if busy else "readonly")

    # ---- which scanner ----
    def set_model(self, model):
        """Switch the window to `model`: its glass size and resolutions."""
        if model is not self.model:
            self.preview = None            # that was another scanner's glass
            self.preview_raw = None
            self._apply_source(model)
        self.model = model
        self._show_extra()
        self.scanner_v.set(model.name)
        self.dpi_cb.configure(values=[str(d) for d in model.dpis])
        if int(self.dpi_v.get()) not in model.dpis:
            self.dpi_v.set(str(model.nearest_dpi(int(self.dpi_v.get()))))
        for sp, lim in zip(self.spins, model.bed * 2):
            sp.configure(to=lim)
        if self.preset_v.get() == "Full bed":
            self.sel = [0, 0, model.bed[0], model.bed[1]]
        self.set_selection(self.sel, custom=False)     # fit it on this glass
        self._redraw()

    def _learn(self, model, then=None):
        """Ask the driver what a scanner can do (glass, dpi, options), once:
        the answer is kept. then() runs afterwards."""
        if (model.known and model.options is not None and not then) \
                or self.demo \
                or not (model.network or cs.driver_installed()):
            return

        def done(ok):
            self._apply_source(model)
            self.set_model(model)
            if then:
                then()
            self.status.set(
                f"{model.name}: {_fmt(model.bed[0])} x {_fmt(model.bed[1])} "
                f"mm glass, up to {model.dpis[-1]} dpi." if ok else
                f"{model.name}: the driver did not say what it can do; "
                "using standard settings.")
        self._work(f"Asking the {model.name} what it can do...",
                   lambda progress: cs.read_caps(model), done,
                   failed="Could not read the scanner's settings")

    def _on_scanner(self, event=None):
        self.scanner_cb.selection_clear()
        model = next(m for m in cs.MODELS.values()
                     if m.name == self.scanner_v.get())
        self.set_model(model)
        if model.network:              # no USB, no driver: look for it
            self._find_network()
            return
        note = "" if model.tested else "  Not tried on a real one yet."
        self.status.set(f"Scanner set to {model.name}.{note}")
        try:
            if dict(cs.find_scanners()).get(model):
                self._learn(model)
        except OSError:
            pass

    def _find_network(self, quiet=False, url=None, usb_too=False):
        """Look in the network for a shared scanner (AirSane, eSCL), ask it
        what it can do and switch to it. Not found: offer to type its
        address, unless `quiet`. usb_too: the search came from Find with
        nothing on USB either, and the messages say so."""
        model = cs.MODELS[cs.NETWORK]
        title = "Find scanner"
        if self.demo:
            self.set_model(model)
            return

        def done(ok):
            if ok:
                self._apply_source(model)
                self.set_model(model)
                self.status.set(
                    f"Found the {model.device} in the network"
                    + (f" (on {model.host})" if model.host else "")
                    + f": {_fmt(model.bed[0])} x {_fmt(model.bed[1])} mm "
                    f"glass, up to {model.dpis[-1]} dpi.")
                return
            self.status.set(
                f"No scanner answered at {cs.escl.normal_url(url)}." if url
                else "No supported scanner found on USB or in the network."
                if usb_too else "No scanner found in the network.")
            if quiet:
                return
            if model.problem:          # one was there, but did not answer
                why = model.problem
            elif url:
                why = "No scanner answered at that address."
            else:
                why = ("No supported scanner is connected to this PC, and "
                       "none " if usb_too else "No scanner ") \
                    + "announces itself in the network."
            typed = simpledialog.askstring(
                title, why + "\n\nA scanner shared by AirSane must be "
                "switched on and in the same network as this PC. If it is, "
                "type its address here (for example 192.168.1.50:8090), or "
                "press Cancel.",
                initialvalue=(url or model.url or "").replace(
                    "http://", "").replace("/eSCL", ""), parent=self.root)
            if typed and typed.strip():
                self._find_network(url=typed.strip())

        self._work("Looking for a scanner in the network..." if not url else
                   "Asking the scanner what it can do...",
                   lambda progress: cs.connect_network(model, url), done,
                   failed="Could not look for scanners in the network")

    def find_scanner(self, quiet=False):
        """Look on USB for a supported scanner and switch to it; with none
        there, look in the network. A network scanner that was chosen by
        hand stays chosen: Find then looks for that one."""
        if self.busy:
            return
        title = "Find scanner"
        if self.model.network:
            self._find_network(quiet)
            return
        try:
            found = cs.find_scanners()
        except OSError as e:
            self.status.set("Could not look for scanners.")
            if not quiet:
                messagebox.showerror(title, str(e))
            return
        if not found:
            self._find_network(quiet, usb_too=True)
            return
        ready = [m for m, ok in found if ok]
        models = [m for m, _ok in found]
        if self.model in ready:
            model = self.model
        elif ready:
            model = ready[0]
        else:
            model = self.model if self.model in models else models[0]
        self.set_model(model)
        if model not in ready:
            text = (f"Found the {model.name}, but it has no driver on this "
                    "USB port yet.")
            self.status.set(text + " Press Install driver.")
            if not quiet:
                messagebox.showinfo(title, text + "\n\nPress Install driver.")
            return
        others = [m.name for m in models if m is not model]
        self.status.set(f"Found the {model.name}." + (
            f" Also connected: {', '.join(others)}." if others else ""))
        self._learn(model)

    def usb_tips(self):
        messagebox.showinfo("Which USB port to use", cs.USB_TIPS)

    def install_driver(self):
        """Give the scanner Windows' WinUSB driver on the port it is in now
        (the Device Manager steps of CLAUDE.md, done by winusb_setup.py)."""
        import winusb_setup as wu
        title = "Scanner driver"
        try:
            found = wu.scanners()
        except OSError as e:
            messagebox.showerror(title, str(e))
            return
        if not found:
            messagebox.showinfo(
                title, "No supported scanner is connected.\n\nPlug its USB cable "
                "into a port on the motherboard (back of the PC), wait a few "
                "seconds and press Install driver again.")
            return
        if all(wu.has_winusb(svc) for _i, _n, svc in found):
            self.status.set("Scanner driver: already installed on this port.")
            messagebox.showinfo(
                title, "The WinUSB driver is already installed for the "
                "scanner on this USB port. Nothing to do.")
            return
        other = sorted({svc for _i, _n, svc in found
                        if svc and not wu.has_winusb(svc)})
        text = ("This gives the scanner Windows' own WinUSB driver on the USB "
                "port it is plugged into now - the same as the Device Manager "
                "steps in CLAUDE.md. Nothing is downloaded.\n\n")
        if other:
            text += (f"The scanner uses another driver now ({', '.join(other)})"
                     "; it will be replaced.\n\n")
        text += ("Windows will ask for administrator permission.\n\n"
                 "Install the driver?")
        if not messagebox.askyesno(title, text):
            return

        def done(res):
            cs._log(f"driver install: {res}")
            self.status.set("Scanner driver: installed." if res.get("ok")
                            else "Scanner driver: not installed.")
            if res.get("ok"):
                self.find_scanner(quiet=True)
            if res.get("ok"):
                messagebox.showinfo(title, res["message"])
            elif res.get("cancelled"):
                messagebox.showinfo(title, res["message"])
            else:
                messagebox.showerror(
                    title, res.get("message", "The install failed.") +
                    "\n\nYou can still do it by hand: see 'Installing the "
                    "WinUSB driver' in CLAUDE.md.")

        self._work("Installing the scanner driver - answer the Windows "
                   "permission prompt...", lambda progress: wu.install_elevated(),
                   done, failed="Driver install failed")

    def ni_mdns(self, on):
        """Turn the NI mDNS Responder service off or back on (ni_mdns.py).
        While it runs, Windows itself finds no scanner in the network."""
        import ni_mdns as ni
        title = ni.NAME
        st = ni.state()
        if not st["installed"]:
            messagebox.showinfo(
                title, f"{ni.NAME} is not installed on this PC. Nothing to do.")
            return
        if (st["running"] and not st["disabled"]) if on else ni.is_off(st):
            messagebox.showinfo(
                title, f"{ni.NAME} is already "
                f"{'running' if on else 'turned off'}. Nothing to do.")
            return
        if on:
            text = (f"This starts the {ni.NAME} service of the National "
                    "Instruments software again, and with Windows from now "
                    "on.\n\nWhile it runs, Windows finds no scanners or "
                    "printers in the network (Add device).")
        else:
            text = (f"The {ni.NAME} service of the National Instruments "
                    "software keeps Windows from finding scanners and "
                    "printers in the network (Add device). This stops it "
                    "and keeps it from starting with Windows.\n\nNational "
                    "Instruments programs may then not find instruments in "
                    "the network. Tools has the item to turn it back on.")
        if not messagebox.askyesno(
                title, text + "\n\nWindows will ask for administrator "
                "permission.\n\nGo on?"):
            return

        def done(res):
            cs._log(f"ni mdns {'on' if on else 'off'}: {res}")
            self.status.set(res["message"].split(". ")[0].rstrip(".") + ".")
            if res.get("ok") or res.get("cancelled"):
                messagebox.showinfo(title, res["message"])
            else:
                messagebox.showerror(title, res["message"])

        self._work(f"{ni.NAME} - answer the Windows permission prompt...",
                   lambda progress: ni.set_enabled(on), done,
                   failed=f"{ni.NAME} could not be changed")

    def _work(self, message, job, done, failed="Scan failed", timed=False,
              eta=None):
        """Run job(progress) off the UI thread, then done(result) on it.

        timed marks a scan: the status line then shows the time spent and the
        time left, and Stop works. eta is how long it should take in seconds
        (cs.estimate_time), or None when nothing similar was scanned yet."""
        if self.busy:
            return
        self._lock(True)
        self.prog["value"] = 0
        self.status.set(message)
        self._cancel = threading.Event()
        cancel = self._cancel
        clock = {"t0": time.time(), "pct": 0.0, "first": None, "on": timed}
        if timed:
            self.stop_btn.configure(state="normal")

        def progress(v):
            if timed:                  # the ticker below draws the bar
                if clock["first"] is None and v > 0:
                    clock["first"] = time.time()
                clock["pct"] = v
            else:
                self.root.after(0, lambda: self.prog.configure(value=v))

        def tick():
            if not clock["on"]:
                return
            now = time.time()
            if cs.parking() and not clock["pct"]:
                # the last scan's bar is still driving home; ours starts then
                clock["t0"] = now
                self._waiting_home = True
                self.status.set(
                    "Stopping..." if cancel.is_set() else
                    "Waiting for the scan bar to get back home...")
                self.root.after(300, tick)
                return
            self._waiting_home = False
            spent, pct, first = now - clock["t0"], clock["pct"], clock["first"]
            # Once image data flows, its rate says how long is left. Before
            # that (warm-up, calibration, or a driver that delivers the whole
            # scan at the end) only earlier scans can tell.
            left = None
            if pct >= 99.5:
                left = 0.0
            elif first and pct > 3 and now - first > 2:
                left = (now - first) * (100 - pct) / pct
            elif eta:
                left = max(0.0, eta - spent)
            if cancel.is_set():
                text = "Stopping - waiting for the scanner to park..."
            else:
                text = f"{message}  {_clock(spent)} so far"
                if left is None:
                    text += " (no time estimate for this setting yet)"
                elif left >= 1.5:
                    text += f", about {_clock(left)} left"
                elif eta and not first and spent > eta * 1.15 + 5:
                    text += ", taking longer than usual"
                else:
                    text += ", almost done"
            self.status.set(text)
            self.prog["value"] = pct if left is None else \
                100 * spent / (spent + max(left, 0.5))
            self.root.after(500, tick)

        def finish(result, err):
            clock["on"] = False
            self._live = None
            self.stop_btn.configure(state="disabled")
            self._lock(False)
            self.prog["value"] = 0
            self._waiting_home = False
            self._draw_live()              # takes the live picture away
            self._show_parking()           # the bar may still be driving home
            if isinstance(err, cs.ScanCancelled):
                self.status.set("Scan stopped.")
            elif err is not None:
                self.status.set(failed + ".")
                messagebox.showerror(failed, str(err))
            else:
                done(result)

        def run():
            try:
                result = job(progress)
                self.root.after(0, finish, result, None)
            except Exception as e:           # reported to the user
                self.root.after(0, finish, None, e)

        threading.Thread(target=run, daemon=True).start()
        if timed:
            tick()

    def stop_scan(self):
        """Ask the running scan to stop. The driver sends the carriage home
        first, so it takes a few seconds. The scan is never ended by force
        (see cs._interrupt)."""
        if self.busy and not self._cancel.is_set():
            self._cancel.set()
            self.stop_btn.configure(state="disabled")
            self.status.set("Stopping - waiting for the scanner to park...")

    def _show_preview(self):
        """Make the preview picture look like the chosen scan type: colour,
        gray, or black & white (cut at the same gray level as a scan)."""
        raw = self.preview_raw
        if raw is None:
            return
        kind = cs.MODES.get(self.mode_v.get(), "Color")
        img = raw
        if kind != "Color" and img.mode != "L":
            img = img.convert("L")
        if kind == "Lineart":
            cut = cs.BW_THRESHOLD
            extra = self._extra()
            if extra["native_bw"] and cs.can(self.model, "threshold"):
                cut = round(extra["threshold"] * 2.55)   # the scanner's level
            img = img.point(lambda v: 255 if v >= cut else 0)
        self.preview = img.convert("RGB")

    def _on_mode(self, *_):
        """The scan type changed: show the preview that way at once. Colour
        cannot be made from a gray preview; that needs a new one."""
        if self.preview_raw is None:
            return
        self._show_preview()
        if self.view == "glass" and not self.busy:
            self._redraw()
        if (cs.MODES.get(self.mode_v.get()) == "Color"
                and self.preview_raw.mode != "RGB"):
            self.status.set("This preview was made in gray. Press Preview "
                            "again to see it in colour.")

    def start_preview(self):
        """Scan the whole glass quickly, in the chosen scan type."""
        model = self.model

        area = (0, 0) + model.bed
        kind = cs.MODES.get(self.mode_v.get(), "Color")
        # black & white is cut from a gray scan, as a real scan is
        mode = "Color" if kind == "Color" else "Gray"
        self._live_bw = kind == "Lineart"
        # as the scan will be, but quick: 8 bits, and black & white cut here
        extra = dict(self._extra(model), depth=8, native_bw=False)

        def job(progress):
            return self.backend(
                mode, 75, area, progress, model=model, cancel=self._cancel,
                live=lambda pic, part: self._on_live(area, pic, part),
                extra=extra)

        def done(img):
            self.preview_raw = img if img.mode in ("RGB", "L") else \
                img.convert("L")
            self._show_preview()
            self.view = "glass"
            self._mark_view()
            self._redraw()
            self.status.set("Preview ready. Drag on the glass to pick an area.")
        self.set_view("glass")
        self._work("Previewing the whole glass...", job, done, timed=True,
                   eta=cs.estimate_time(model, mode, 75))

    def start_scan(self):
        self._scan(self.mode_v.get(), int(self.dpi_v.get()),
                   tuple(round(v, 1) for v in self.sel),
                   self.split_v.get(), self.straighten_v.get(),
                   book=self.book_v.get(), frames=self.frames_v.get())

    def _book_pages(self, img, straighten=False):
        """Cut the scan of an open book into its two pages, upright and in
        reading order: (pages, a remark for the status line)."""
        import book
        if straighten:
            img = cs.straighten(img)[0]
        halves, sideways, found = book.split_book(img)
        turn = book.upright(halves, sideways)      # read from the text
        if turn is None:           # no text to go by: as the last spread
            turn = self._book_turn.get(sideways, 90 if sideways else 0)
            guess = sideways and sideways not in self._book_turn
        else:
            self._book_turn[sideways], guess = turn, False
        note = "" if found else \
            " No binding showed: cut in the middle."
        if guess:
            note += (" The pages lie sideways and have no text that says "
                     "which way is up: turn them with Rotate if needed.")
        return book.arrange(halves, turn), note

    def _add_pages(self, items, dpi, bw=False, restore=False, note=""):
        """Put new pictures at the end of the page list and show the last
        one; returns the new pages."""
        new = []
        for img in items:
            page = Page(img, dpi, bw)
            page.adj["restore"] = bool(restore and img.mode == "RGB")
            self.pages.append(page)
            new.append(page)
        if not new:
            self.status.set("Nothing added." + note)
            return new
        self.zoom, self.pan = 1.0, (0.5, 0.5)
        self.current = len(self.pages) - 1
        self._load_adjust(self.pages[self.current])
        self.view = "page"
        self._mark_view()
        self._redraw()
        self._refresh_strip()
        n = len(new)
        deep = any(p.deep is not None for p in new)
        self.status.set(f"Added {n} page{'s' if n != 1 else ''} "
                        f"({len(self.pages)} in total)." + note + (
                            " 16-bit data kept: File > Save 16-bit "
                            "original." if deep else ""))
        if not self.demo:
            self._save_settings()
        return new

    def _scan(self, mode_name, dpi, area, split=False, straighten=False,
              clean=False, restore=False, after=None, book=False,
              frames=False):
        """Scan and add the result as pages; after(new pages) runs then.
        book: the scan is an open book, cut at its binding into two pages.
        frames: each item is a strip or sheet of pictures, cut into them."""
        mode = cs.MODES[mode_name]
        bw = mode == "Lineart"       # scanned in gray, thresholded per page
        self._live_bw = bw
        model = self.model
        skip = bool(self.cfg.get("skip_blank"))
        extra = self._extra(model)
        # ... unless the scanner is to decide black or white itself (it
        # cannot when the drop-out colour has to come from a colour scan)
        native = bw and extra["native_bw"] and cs.can(model, "native_bw") \
            and not (extra["filter"] and not cs.can(model, "filter"))
        if bw or split or book or frames:
            extra["depth"] = 8     # 16-bit data is kept for whole scans only

        def job(progress):
            img = self.backend(
                "Lineart" if native else "Gray" if bw else mode, dpi, area,
                progress, model=model, cancel=self._cancel,
                live=lambda pic, part: self._on_live(area, pic, part),
                extra=extra)
            if img.mode == "1":            # pages are kept in gray
                img = img.convert("L")
            deep = getattr(img, "deep", None)  # the scan as it came
            remark = ""
            if book:
                items, remark = self._book_pages(img, straighten)
            elif split:
                items = cs.split_items(img, straighten, dpi)
            elif straighten:
                items = [cs.straighten(img)[0]]
            else:
                items = [img]
            if frames and not book:
                whole = len(items)
                items = [f for i in items for f in cs.split_frames(i, dpi)]
                if len(items) == whole:
                    remark = " No separate pictures showed on it: kept whole."
            blank = 0
            if skip or clean:
                try:
                    import repair
                except ImportError:        # numpy missing: leave as scanned
                    repair = None
                if repair and skip:
                    kept = [i for i in items if not repair.is_blank(i, dpi)]
                    blank, items = len(items) - len(kept), kept
                if repair and clean:
                    items = [repair.clean_document(i, 50, dpi) for i in items]
            if deep is not None and len(items) == 1:
                items[0].deep = deep       # also after straightening
            return items, blank, remark

        def done(result):
            items, blank, remark = result
            skipped = (f" Skipped {blank} blank page"
                       f"{'s' if blank != 1 else ''}." if blank else "")
            new = self._add_pages(items, dpi, bw, restore, skipped + remark)
            if new and after:
                after(new)
        self.set_view("glass")             # the scan shows there as it comes
        note = self._extra_note(model)
        self._work(f"Scanning at {dpi} dpi" + (f" ({note})" if note else "")
                   + "...", job, done, timed=True,
                   eta=cs.estimate_time(model, mode, dpi, area))

    def split_book_page(self):
        """Cut the page that is showing, a scan of an open book, into its
        two pages."""
        page = self._need_page()
        if not page or self.busy:
            return
        at = self.current
        img, straighten = page.img, bool(self.straighten_v.get())

        def job(progress):
            return self._book_pages(img, straighten)

        def done(result):
            items, remark = result
            new = []
            for item in items:
                p = Page(item, page.dpi, page.bw)
                p.adj = dict(page.adj, angle=0.0)
                new.append(p)
            self.pages[at:at + 1] = new
            self.current = at
            self.view = "page"
            self._after_page_list_change()
            self.status.set(f"Page {at + 1} cut at the binding into pages "
                            f"{at + 1} and {at + 2}." + remark)
        self._work("Looking for the binding...", job, done,
                   failed="Could not split the page")

    def cut_frames_page(self):
        """Cut the page that is showing, a strip or sheet of pictures, into
        one page per picture."""
        page = self._need_page()
        if not page or self.busy:
            return
        at = self.current

        def job(progress):
            return cs.split_frames(page.img, page.dpi)

        def done(items):
            if len(items) < 2:
                self.status.set("No separate pictures showed on this page: "
                                "they need bare paper between them.")
                return
            new = []
            for item in items:
                p = Page(item, page.dpi, page.bw)
                p.adj = dict(page.adj)
                new.append(p)
            self.pages[at:at + 1] = new
            self.current = at
            self.view = "page"
            self._after_page_list_change()
            self.status.set(f"Page {at + 1} cut into {len(new)} pictures: "
                            f"pages {at + 1} to {at + len(new)}.")
        self._work("Looking for the pictures...", job, done,
                   failed="Could not cut the page")

    def scan_id_card(self, mode_name="Color", dpi=300):
        """Scan one side of a card, ask for it to be turned over, scan the
        other side, and put both on one page."""
        if self.busy:
            return
        title = "ID card"
        model = self.model
        strip = min(float(ID_STRIP_MM), self.bed_h)
        if not messagebox.askokcancel(
                title, "Both sides of the card go on one page.\n\n"
                "Put the card face down near the top of the glass, within "
                f"the first {strip / 10:.0f} cm, close the lid and press OK."):
            return
        mode = cs.MODES.get(mode_name, "Color")
        bw = mode == "Lineart"
        dpi = model.nearest_dpi(dpi)
        area = (0.0, 0.0, self.bed_w, strip)
        extra = dict(self._extra(model), depth=8, native_bw=False)
        self._live_bw = bw

        def side(number, then):
            def job(progress):
                import book
                img = self.backend(
                    "Gray" if bw else mode, dpi, area, progress, model=model,
                    cancel=self._cancel, extra=extra,
                    live=lambda pic, part: self._on_live(area, pic, part))
                return book.card_item(img, dpi)
            self.set_view("glass")
            self._work(f"Scanning side {number} of the card...", job, then,
                       timed=True,
                       eta=cs.estimate_time(model, mode, dpi, area))

        def first(front):
            if not messagebox.askokcancel(
                    title, "Side 1 is scanned.\n\nTurn the card over, put "
                    "it back in the same place, close the lid and press OK."):
                self.status.set("ID card: stopped after the first side; "
                                "nothing added.")
                return
            side(2, lambda back: both(front, back))

        def both(front, back):
            import book
            paper = (min(210.0, model.bed[0]), 297.0)
            if self._add_pages([book.id_page(front, back, dpi, paper)],
                               dpi, bw):
                self.status.set("ID card: both sides are on one page "
                                f"({len(self.pages)} in total).")
        side(1, first)

    # ---- scanner (driver) options ----
    def _extra(self, model=None):
        """The driver settings kept for a scanner (see cs.EXTRA_DEFAULT)."""
        model = model or self.model
        kept = self.cfg.get("driver", {}).get(model.key, {})
        return dict(cs.EXTRA_DEFAULT, **{k: v for k, v in kept.items()
                                         if k in cs.EXTRA_DEFAULT})

    def _apply_source(self, model):
        """Give `model` the area of the scan source kept for it: the glass,
        or a film window the driver told us about earlier."""
        source = self._extra(model)["source"]
        if source and (source not in cs.sources(model)
                       or (source != cs.sources(model)[0]
                           and source not in model.areas)):
            self.cfg["driver"][model.key]["source"] = source = ""
        cs.use_source(model, source, self.demo)

    def _extra_note(self, model=None):
        """The driver settings in use, in a few words."""
        model = model or self.model
        e, said = self._extra(model), []
        if e["depth"] > 8 and cs.can(model, "depth"):
            said.append("16-bit")
        if e["source"] in cs.sources(model)[1:]:
            said.append("film" if "ransparen" in e["source"]
                        else e["source"].lower())
        if e["filter"]:
            said.append(f"drops {e['filter'].lower()}")
        if any((e[k] and cs.can(model, k)) for k in ("brightness", "contrast")) \
                or (abs(e["gamma"] - 1) > 0.01 and cs.can(model, "gamma")):
            said.append("driver tone")
        if e["native_bw"] and cs.can(model, "native_bw"):
            said.append("scanner's B&W")
        if cs._icc["bytes"]:
            said.append("profile")
        return ", ".join(said)

    def _show_extra(self):
        """The Options button says how many settings are off standard."""
        if hasattr(self, "extra_v"):
            note = self._extra_note()
            self.extra_v.set(f"Options ({note.count(',') + 1})..." if note
                             else "Options...")

    def scanner_options(self):
        """The driver's settings beyond mode, resolution and area, for the
        chosen scanner; plus the colour profile for the files."""
        if self.busy:
            return
        model = self.model
        e = self._extra(model)
        px = self.root.winfo_fpixels("1i") / 96.0
        wrap = round(430 * px)
        win = tk.Toplevel(self.root)
        win.title(f"Scanner options - {model.name}")
        win.configure(bg=CARD)
        win.transient(self.root)
        win.resizable(False, False)
        box = ttk.Frame(win, style="Side.TFrame", padding=(16, 12))
        box.pack(fill="both", expand=True)

        def can(what):
            return cs.can(model, what)

        def on(ok):
            return "normal" if ok else "disabled"

        def head(text, top=10):
            ttk.Label(box, text=text.upper(), style="Head.TLabel").pack(
                anchor="w", pady=(top, 3))

        def note(text):
            ttk.Label(box, text=text, style="Muted.TLabel", wraplength=wrap,
                      justify="left").pack(anchor="w")

        def row():
            r = ttk.Frame(box, style="Side.TFrame")
            r.pack(fill="x", pady=1)
            return r

        def slider(label, lo, hi, value, ok, show):
            r = row()
            ttk.Label(r, text=label, style="Side.TLabel", width=11).pack(
                side="left")
            val = ttk.Label(r, text=show(value), style="Muted.TLabel",
                            width=6, anchor="e")
            val.pack(side="right")
            var = tk.DoubleVar(value=value)
            ttk.Scale(r, from_=lo, to=hi, variable=var, state=on(ok)).pack(
                side="left", fill="x", expand=True, padx=4)
            var.trace_add("write", lambda *_: val.winfo_exists()
                          and val.configure(text=show(var.get())))
            return var

        def signed(v):
            return f"{round(v):+d}" if round(v) else "0"

        missing = "Not offered by this scanner's driver."
        if model.options is None:
            note(f"The {model.name} has not been asked yet what its driver "
                 "offers. Connect it and press Ask the scanner; until then "
                 "only the settings that need no driver support can be set.")
        else:
            note("What this scanner's driver can do beyond mode, resolution "
                 "and area. Greyed-out settings are not offered by it.")

        head("Colour depth")
        depth_v = tk.IntVar(value=16 if e["depth"] > 8 and can("depth") else 8)
        r = row()
        ttk.Radiobutton(r, text="8-bit", value=8, variable=depth_v,
                        style="Side.TRadiobutton").pack(side="left")
        ttk.Radiobutton(r, text="16-bit (48-bit colour)", value=16,
                        variable=depth_v, style="Side.TRadiobutton",
                        state=on(can("depth"))).pack(side="left", padx=14)
        note("16-bit keeps the scanner's full data of each scan beside the "
             "page (not when a scan is split into items); save it with "
             "File > Save 16-bit original. The tools in this window work on "
             "the 8-bit picture." if can("depth") else missing)

        source_v = tk.StringVar(value=e["source"] if e["source"]
                                in cs.sources(model)
                                else (cs.sources(model) or ["Flatbed"])[0])
        if can("source"):
            head("Scan from")
            ttk.Combobox(box, textvariable=source_v, state="readonly",
                         values=cs.sources(model), width=30).pack(anchor="w")
            note("The transparency unit is for film and slides; its window "
                 "is smaller than the glass.")

        head("Drop-out colour")
        filter_v = tk.StringVar(value=e["filter"] or "None")
        r = row()
        for name in ("None", "Red", "Green", "Blue"):
            ttk.Radiobutton(r, text=name, value=name, variable=filter_v,
                            style="Side.TRadiobutton").pack(side="left",
                                                            padx=(0, 14))
        note("For gray and black & white scans: ink of this colour "
             "disappears, such as red stamps or blue form lines."
             + ("" if can("filter") else " This driver has no such setting; "
                "the app takes it from a colour scan instead."))

        head("Tone, by the driver")
        b_v = slider("Brightness", -100, 100,
                     e["brightness"] if can("brightness") else 0,
                     can("brightness"), signed)
        c_v = slider("Contrast", -100, 100,
                     e["contrast"] if can("contrast") else 0,
                     can("contrast"), signed)
        g_v = slider("Gamma", 0.5, 3.0, e["gamma"] if can("gamma") else 1.0,
                     can("gamma"), lambda v: f"{v:.1f}")
        note("Applied to the scanner's own data before it becomes the "
             "picture; the Adjust tab works on the picture afterwards."
             if can("brightness") or can("contrast") or can("gamma")
             else missing)

        head("Black & white")
        bw_v = tk.BooleanVar(value=e["native_bw"] and can("native_bw"))
        ttk.Checkbutton(box, text="Let the scanner decide black or white",
                        variable=bw_v, style="Side.TCheckbutton",
                        state=on(can("native_bw"))).pack(anchor="w")
        t_v = slider("Level", 0, 100, e["threshold"], can("threshold"),
                     lambda v: f"{round(v)}%")
        note("Off: the app cuts a gray scan itself, and the Threshold slider "
             "on the Adjust tab still works afterwards."
             if can("native_bw") else missing)

        head("Resolution")
        high_v = tk.BooleanVar(value=cs.HIGH_DPI["on"] and can("high_dpi"))
        ttk.Checkbutton(box, text="Offer 2400 and 4800 dpi", variable=high_v,
                        style="Side.TCheckbutton",
                        state=on(can("high_dpi"))).pack(anchor="w")
        note((f"This scanner goes up to {max(model.all_dpis)} dpi. "
              if can("high_dpi") else
              f"This scanner's driver stops at {max(model.all_dpis)} dpi. ")
             + f"One scan holds at most {cs.MAX_SCAN_BYTES / 1e6:.0f} MB: "
             "in colour about 160 x 160 mm at 2400 dpi.")

        head("Colour profile in the files")
        kept = cs._icc["name"]
        icc_v = tk.StringVar(value="None" if not kept else "sRGB"
                             if kept == "srgb" else "From a file")
        file_v = tk.StringVar(value="" if kept in ("", "srgb") else kept)
        conv_v = tk.BooleanVar(value=cs._icc["convert"])
        r = row()
        ttk.Combobox(r, textvariable=icc_v, state="readonly", width=14,
                     values=("None", "sRGB", "From a file")).pack(side="left")

        def browse():
            f = filedialog.askopenfilename(
                parent=win, title="Colour profile",
                filetypes=[("Colour profiles", "*.icc *.icm"),
                           ("All files", "*.*")])
            if f:
                file_v.set(f)
                icc_v.set("From a file")
        ttk.Button(r, text="File...", style="Small.TButton",
                   command=browse).pack(side="left", padx=8)
        ttk.Checkbutton(r, text="Translate colours to sRGB", variable=conv_v,
                        style="Side.TCheckbutton").pack(side="left")
        ttk.Label(box, textvariable=file_v, style="Muted.TLabel",
                  wraplength=wrap).pack(anchor="w")
        note("Tells other programs how to show the colours of PNG, JPEG and "
             "TIFF files. A file: a profile made for this scanner.")

        def values():
            return ({"depth": int(depth_v.get()),
                     "source": source_v.get()
                     if source_v.get() in cs.sources(model)[1:] else "",
                     "filter": "" if filter_v.get() == "None"
                     else filter_v.get(),
                     "brightness": round(b_v.get()),
                     "contrast": round(c_v.get()),
                     "gamma": round(g_v.get(), 1),
                     "native_bw": bool(bw_v.get()),
                     "threshold": round(t_v.get())},
                    bool(high_v.get()),
                    {"None": "", "sRGB": "srgb"}.get(icc_v.get(),
                                                     file_v.get()),
                    bool(conv_v.get()))

        def ok():
            extra, high, icc, convert = values()
            if icc_v.get() == "From a file" and not icc:
                messagebox.showinfo("Colour profile", "Choose the profile "
                                    "file first: press File...", parent=win)
                return
            problem = cs.set_icc(icc, convert)
            if problem:
                cs.set_icc(self.cfg.get("icc", ""),
                           self.cfg.get("icc_convert"))
                messagebox.showerror("Colour profile", problem, parent=win)
                return
            win.destroy()
            self._use_options(model, extra, high, icc, convert)

        def standard():
            depth_v.set(8)
            source_v.set((cs.sources(model) or ["Flatbed"])[0])
            filter_v.set("None")
            for var, v in ((b_v, 0), (c_v, 0), (g_v, 1.0), (t_v, 50)):
                var.set(v)
            bw_v.set(False)
            high_v.set(False)
            icc_v.set("None")
            conv_v.set(False)
            win.update_idletasks()

        def ask():
            win.destroy()
            self._learn(model, then=self.scanner_options)

        r = ttk.Frame(box, style="Side.TFrame")
        r.pack(fill="x", pady=(12, 0))
        ttk.Button(r, text="Ask the scanner", style="Small.TButton",
                   command=ask, state=on(not self.demo
                                         and cs.driver_installed())).pack(
            side="left")
        ttk.Button(r, text="Standard", style="Small.TButton",
                   command=standard).pack(side="left", padx=8)
        ttk.Button(r, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(r, text="OK", style="Accent.TButton", command=ok).pack(
            side="right", padx=(0, 8))
        win.bind("<Escape>", lambda ev: win.destroy())
        win.grab_set()
        self._options_win = {
            "win": win, "ok": ok, "standard": standard, "values": values,
            "depth": depth_v, "source": source_v, "filter": filter_v,
            "brightness": b_v, "contrast": c_v, "gamma": g_v, "bw": bw_v,
            "level": t_v, "high": high_v, "icc": icc_v, "file": file_v,
            "convert": conv_v}

    def _use_options(self, model, extra, high_dpi, icc, convert):
        """Keep and apply what the options dialog was left with."""
        old = self._extra(model)
        self.cfg.setdefault("driver", {})[model.key] = extra
        self.cfg.update(high_dpi=high_dpi, icc=icc, icc_convert=convert)
        cs.allow_high_dpi(high_dpi)

        def finish(ok=True):
            if not ok:                 # the driver did not name that area
                extra["source"] = ""
                cs.use_source(model, "", self.demo)
            if extra["source"] != old["source"] or not ok:
                self.preview = self.preview_raw = None   # another area
            self.set_model(model)      # resolutions and the size of the area
            self._show_preview()
            self._redraw()
            if not self.demo:
                self._save_settings()
            note = self._extra_note(model)
            self.status.set(
                "That scan source's area could not be read from the "
                "scanner; scanning from the glass." if not ok else
                f"Scanner options: {note}." if note else
                "Scanner options: standard.")
        if extra["source"] != old["source"]:
            self._work("Asking the scanner about that scan source...",
                       lambda progress: cs.use_source(
                           model, extra["source"], self.demo),
                       finish, failed="Could not set the scan source")
        else:
            finish()

    def save_deep(self):
        """Save the 16-bit data of the page (of every page that has some,
        when there are several) as it came from the scanner."""
        page = self._page()
        deep = [p for p in self.pages if p.deep is not None]
        if page is None or page.deep is None:
            if not deep:
                messagebox.showinfo(
                    "Save 16-bit original",
                    "No page here has 16-bit data.\n\nSwitch it on under "
                    "Options... on the Scan tab (colour depth: 16-bit), "
                    "then scan in colour or gray. Not every scanner offers "
                    "it: the LiDE 70 does not.")
                return
        elif len(deep) == 1 or not messagebox.askyesno(
                "Save 16-bit original",
                f"{len(deep)} pages have 16-bit data. Save them all?\n\n"
                "No saves only the page that is showing."):
            deep = [page]
        path = filedialog.asksaveasfilename(
            initialdir=self.cfg.get("save_dir") or None,
            initialfile="scan-16bit", defaultextension=".tif",
            filetypes=[("TIFF image, 16 bits per colour", "*.tif"),
                       ("PNG image, 16 bits per colour", "*.png")])
        if not path:
            return
        self.cfg["save_dir"] = os.path.dirname(path)
        path = Path(path)
        names = [path] if len(deep) == 1 else [
            path.with_name(f"{path.stem}_{n}{path.suffix}")
            for n in range(1, len(deep) + 1)]

        def job(progress):
            out = []
            for n, (p, name) in enumerate(zip(deep, names)):
                out.append(cs.save_deep(p.deep, p.dpi, name))
                progress(100 * (n + 1) / len(deep))
            return out

        def done(files):
            self.status.set(f"Saved {len(files)} 16-bit file"
                            f"{'s' if len(files) != 1 else ''}: {files[0]}")
        self._work("Saving the 16-bit original...", job, done,
                   failed="Save failed")

    # ---- one-click profiles ----
    def _quick_dir(self):
        return Path(self.cfg.get("quick_dir")
                    or Path.home() / "Documents" / "Scans")

    def choose_quick_dir(self):
        folder = filedialog.askdirectory(
            title="Folder for quick saves and one-click profiles",
            initialdir=str(self._quick_dir().parent
                           if not self._quick_dir().is_dir()
                           else self._quick_dir()))
        if folder:
            self.cfg["quick_dir"] = folder
            self.status.set(f"Quick saves go to {folder}")
            if not self.demo:
                self._save_settings()

    def run_profile(self, prof):
        """Scan as a profile says and then save, print or copy the result."""
        if self.busy:
            return
        if prof.get("kind") == "idcard":
            self.scan_id_card(prof.get("mode", "Color"),
                              int(prof.get("dpi", 300)))
            return
        area = prof.get("area", "selection")
        if area == "full":
            area = (0.0, 0.0, self.bed_w, self.bed_h)
        elif area == "a4":
            area = (0.0, 0.0, min(210.0, self.bed_w), min(297.0, self.bed_h))
        elif area == "selection":
            area = tuple(round(v, 1) for v in self.sel)
        else:
            l, t, w, h = (float(v) for v in area)
            area = (l, t, min(w, self.bed_w - l), min(h, self.bed_h - t))
        dpi = self.model.nearest_dpi(int(prof.get("dpi", 300)))
        mode = prof.get("mode", "Color")
        if mode not in cs.MODES:
            mode = "Color"
        then = prof.get("then", "pages")

        def after(new):
            if then == "save":
                self.quick_save(new, prof.get("format", "pdf"),
                                prof.get("folder"))
            elif then == "print":
                for page in new:
                    self._print(page)
            elif then == "clipboard":
                self.copy_page(new[-1])
        self._scan(mode, dpi, area, bool(prof.get("split")),
                   bool(prof.get("straighten")), bool(prof.get("clean")),
                   bool(prof.get("restore")), after,
                   book=bool(prof.get("book")),
                   frames=bool(prof.get("frames")))

    def quick_save(self, pages=None, fmt="pdf", folder=None):
        """Save pages (all, if none are given) without asking for a name:
        Scan_<date>_<number> in the quick-save folder. A PDF holds them
        all; pictures get one file per page."""
        pages = list(pages or self.pages)
        if not pages:
            messagebox.showinfo("Quick save", "Scan a page first.")
            return
        folder = Path(folder or self._quick_dir())
        searchable = bool(self.searchable_v.get())

        def job(progress):
            folder.mkdir(parents=True, exist_ok=True)
            made = [(p.render(), p.dpi) for p in pages]
            progress(40)
            if fmt == "pdf":
                return write_pages(made, auto_names(folder, "pdf")[0],
                                   searchable)
            files = []
            for item, name in zip(made, auto_names(folder, fmt, len(made))):
                files += cs.save_pages([item], name)
            return files, ""

        def done(result):
            files, note = result
            self.status.set(
                f"Saved {len(files)} file{'s' if len(files) != 1 else ''} "
                f"to {folder}: {files[0].name}"
                + (f" ... {files[-1].name}" if len(files) > 1 else "")
                + (f" ({note})" if note else ""))
        self._work("Saving...", job, done, failed="Save failed")

    def copy_page(self, page=None):
        page = page or self._need_page()
        if not page:
            return
        try:
            scan_extras.copy_image(page.render(), self.root.winfo_id())
            self.status.set("Page copied: paste it into another program "
                            "with Ctrl+V.")
        except scan_extras.ExtraError as e:
            messagebox.showerror("Copy", str(e))

    def profile_dialog(self):
        """Ask for a name and what to do after the scan, and keep the
        current scan settings as a one-click profile."""
        win = tk.Toplevel(self.root)
        win.title("New one-click profile")
        win.configure(bg=CARD)
        win.transient(self.root)
        win.resizable(False, False)
        box = ttk.Frame(win, style="Side.TFrame", padding=16)
        box.pack(fill="both", expand=True)
        area = [round(v, 1) for v in self.sel]
        ttk.Label(box, style="Muted.TLabel", justify="left", text=(
            f"Scans in {self.mode_v.get().lower()} at {self.dpi_v.get()} dpi, "
            f"the area {area[2]:g} x {area[3]:g} mm drawn on the glass"
            + (", split into separate items" if self.split_v.get() else "")
            + (", cut at the binding of a book" if self.book_v.get() else "")
            + (", each item cut into its pictures" if self.frames_v.get()
               else "")
            + (", straightened" if self.straighten_v.get() else "") + "."
        ), wraplength=380).pack(anchor="w", pady=(0, 10))
        ttk.Label(box, text="Name", style="Side.TLabel").pack(anchor="w")
        name_v = tk.StringVar(value=f"{self.mode_v.get()} {self.dpi_v.get()} dpi")
        entry = ttk.Entry(box, textvariable=name_v, width=44)
        entry.pack(fill="x", pady=(2, 10))
        ttk.Label(box, text="After scanning", style="Side.TLabel").pack(
            anchor="w")
        then_v = tk.StringVar(value="save")
        for key, text in THEN.items():
            ttk.Radiobutton(box, text=text, value=key, variable=then_v,
                            style="Side.TRadiobutton").pack(anchor="w")
        row = ttk.Frame(box, style="Side.TFrame")
        row.pack(fill="x", pady=(8, 0))
        ttk.Label(row, text="Save as", style="Side.TLabel").pack(side="left")
        fmt_v = tk.StringVar(value="pdf")
        ttk.Combobox(row, textvariable=fmt_v, values=("pdf", "jpg", "png"),
                     state="readonly", width=6).pack(side="left", padx=8)
        folder_v = tk.StringVar(value=str(self._quick_dir()))

        def browse():
            f = filedialog.askdirectory(parent=win,
                                        initialdir=folder_v.get() or None)
            if f:
                folder_v.set(f)
        ttk.Button(row, text="Folder...", style="Small.TButton",
                   command=browse).pack(side="left")
        ttk.Label(box, textvariable=folder_v, style="Muted.TLabel",
                  wraplength=380).pack(anchor="w", pady=(4, 12))
        fix_v = tk.BooleanVar(value=False)
        clean_v = tk.BooleanVar(value=False)
        ttk.Checkbutton(box, text="Fix faded or red-tinted colours",
                        variable=fix_v, style="Side.TCheckbutton").pack(
            anchor="w")
        ttk.Checkbutton(box, text="Whiten the paper (documents)",
                        variable=clean_v, style="Side.TCheckbutton").pack(
            anchor="w", pady=(0, 12))

        def ok():
            name = name_v.get().strip()
            if not name:
                entry.focus_set()
                return
            self.add_profile({
                "name": name, "mode": self.mode_v.get(),
                "dpi": int(self.dpi_v.get()), "area": area,
                "split": bool(self.split_v.get()),
                "book": bool(self.book_v.get()),
                "frames": bool(self.frames_v.get()),
                "straighten": bool(self.straighten_v.get()),
                "restore": bool(fix_v.get()), "clean": bool(clean_v.get()),
                "then": then_v.get(), "format": fmt_v.get(),
                "folder": folder_v.get()})
            win.destroy()
        row = ttk.Frame(box, style="Side.TFrame")
        row.pack(fill="x")
        ttk.Button(row, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(row, text="Save profile", style="Accent.TButton",
                   command=ok).pack(side="right", padx=(0, 8))
        entry.focus_set()
        entry.selection_range(0, "end")
        win.bind("<Return>", lambda e: ok())
        win.bind("<Escape>", lambda e: win.destroy())
        win.grab_set()
        self._profile_win = (win, name_v, then_v, fmt_v, folder_v, ok)

    def add_profile(self, prof):
        mine = [p for p in self.cfg.get("profiles", [])
                if p["name"] != prof["name"]]
        self.cfg["profiles"] = mine + [prof]
        self._fill_oneclick()
        self.status.set(f"Profile \"{prof['name']}\" is now on the One click "
                        "tab and in the menu.")
        if not self.demo:
            self._save_settings()

    def delete_profile(self, prof):
        if not messagebox.askyesno(
                "Delete a profile", f"Delete the profile \"{prof['name']}\"?"):
            return
        self.cfg["profiles"] = [p for p in self.cfg.get("profiles", [])
                                if p["name"] != prof["name"]]
        self._fill_oneclick()
        if not self.demo:
            self._save_settings()

    # ---- adjustments ----
    def _page(self):
        if self.pages and self.current is not None:
            return self.pages[self.current]
        return None

    def _need_page(self):
        if self._page() is None:
            messagebox.showinfo("Pages", "Scan a page first.")
            return None
        return self._page()

    def _load_adjust(self, page):
        """Show a page's adjustments on the sliders (None = no page)."""
        self._syncing = True
        adj = page.adj if page else cs.ADJ_DEFAULT
        for key, (var, val, sc) in self.adj_w.items():
            var.set(adj[key])
            val.configure(text=_fmt(adj[key]) if key == "angle"
                          else str(int(adj[key])))
            usable = page is not None
            if key == "threshold":
                usable = usable and page.bw
            if key in COLOUR_KEYS:
                usable = usable and page.img.mode == "RGB" and not page.bw
            sc.state(["!disabled"] if usable else ["disabled"])
        self.restore_v.set(bool(adj.get("restore")))
        self.restore_cb.state(
            ["!disabled"] if page and page.img.mode == "RGB" and not page.bw
            else ["disabled"])
        self.auto_v.set(bool(adj["auto"]))
        self.auto_cb.state(["!disabled"] if page else ["disabled"])
        self.invert_v.set(bool(adj.get("invert")))
        self.invert_cb.state(["!disabled"] if page else ["disabled"])
        self.adj_hint.set(
            f"Adjusting page {self.current + 1}. The scan itself is kept, so "
            "every change can be undone with Reset." if page else
            "Scan a page, then fine-tune it here.")
        self._syncing = False

    def _on_slider(self, key, value):
        page = self._page()
        if self._syncing or page is None:
            return
        value = round(value, 1) if key == "angle" else int(round(value))
        if page.adj[key] == value:
            return
        page.adj[key] = value
        self.adj_w[key][1].configure(text=_fmt(value) if key == "angle"
                                     else str(value))
        self._page_changed(page)

    def _on_auto(self):
        page = self._page()
        if page:
            page.adj["auto"] = bool(self.auto_v.get())
            self._page_changed(page)

    def _on_invert(self):
        page = self._page()
        if page:
            page.adj["invert"] = bool(self.invert_v.get())
            self._page_changed(page)

    def _on_restore(self):
        page = self._page()
        if page:
            page.adj["restore"] = bool(self.restore_v.get())
            self._page_changed(page)

    def remove_dust(self):
        page = self._need_page()
        if not page:
            return
        try:
            import repair
        except ImportError as e:           # numpy is not installed
            messagebox.showerror(
                "Dust and scratches", "Removing dust needs the numpy package "
                f"({e}).\n\nRun setup.bat, or: pip install numpy")
            return
        img = page.img
        strength = int(round(self.dust_w[0].get()))
        lines = bool(self.dust_lines_v.get())

        def job(progress):
            return repair.remove_dust(img, strength, page.dpi, progress, lines)

        def done(result):
            clean, count = result
            if page not in self.pages or page.img is not img:
                return                     # the page changed meanwhile
            if not count:
                self.status.set("No dust or scratches found. A higher "
                                "strength finds fainter ones.")
                return
            page.remember("image", img, page.adj["angle"])
            page.img = clean
            self._page_changed(page, pixels=True)
            self.status.set(f"Dust and scratches: {count:,} pixels repaired "
                            f"({100 * count / (img.width * img.height):.2f}% "
                            "of the page).")
        self._work("Looking for dust and scratches...", job, done,
                   failed="Dust removal failed")

    def _repair_job(self, title, message, work):
        """Run work(repair, image, page, progress) -> (new image or None,
        what to tell the user) in the background and put the result on the
        page, so that Undo takes it back."""
        page = self._need_page()
        if not page:
            return
        try:
            import repair
        except ImportError as e:           # numpy is not installed
            messagebox.showerror(title, f"This needs the numpy package ({e})."
                                 "\n\nRun setup.bat, or: pip install numpy")
            return
        if page.img.mode not in ("L", "RGB"):
            page.img = page.img.convert("L" if page.img.mode == "1" else "RGB")
        img = page.img

        def job(progress):
            return work(repair, img, page, progress)

        def done(result):
            new, note = result
            if page not in self.pages or page.img is not img:
                return                     # the page changed meanwhile
            if new is not None:
                page.remember("image", img, page.adj["angle"])
                page.img = new
                self._page_changed(page, pixels=True)
            self.status.set(note)
        self._work(message, job, done, failed=title + " failed")

    def descreen_page(self):
        def work(repair, img, page, progress):
            new, period = repair.descreen(img, progress=progress)
            if new is None:
                return None, ("No print dots found: this does not look like "
                              "a printed picture.")
            return new, (f"Print dots removed (they were {period:.1f} "
                         "pixels apart).")
        self._repair_job("Remove print dots", "Removing print dots...", work)

    def denoise_page(self):
        strength = int(round(self.noise_w[0].get()))

        def work(repair, img, page, progress):
            return repair.denoise(img, strength, progress), "Noise reduced."
        self._repair_job("Reduce noise", "Reducing noise...", work)

    def clean_page(self):
        strength = int(round(self.paper_w[0].get()))

        def work(repair, img, page, progress):
            return (repair.clean_document(img, strength, page.dpi, progress),
                    "Paper whitened.")
        self._repair_job("Whiten paper", "Whitening the paper...", work)

    def punch_page(self):
        def work(repair, img, page, progress):
            try:
                new, count = repair.remove_punch_holes(img, page.dpi)
            except repair.RepairError as e:
                return None, str(e).splitlines()[0]
            if not count:
                return None, "No punch holes found near the page edges."
            return new, (f"{count} punch hole{'s' if count != 1 else ''} "
                         "removed.")
        self._repair_job("Remove punch holes", "Looking for punch holes...",
                         work)

    def undo_repair(self):
        page = self._need_page()
        if not page:
            return
        if page.undo_last():
            self._load_adjust(page)
            self._page_changed(page, pixels=True)
            left = len(page.undo)
            self.status.set("Undone." + (f" {left} more step"
                            f"{'s' if left > 1 else ''} can be undone."
                                         if left else ""))
        else:
            self.status.set("Nothing to undo on this page.")

    def _page_changed(self, page, pixels=False):
        page.changed(pixels)
        if self.view != "page":
            self.view = "page"
            self._mark_view()
        self._later("page", 30, self._redraw)
        self._later("strip", 350, self._refresh_strip)

    def reset_adjust(self):
        page = self._need_page()
        if page:
            page.adj = dict(cs.ADJ_DEFAULT)
            self._load_adjust(page)
            self._page_changed(page)

    def adjust_all(self):
        page = self._need_page()
        if page:
            for other in self.pages:
                if other is not page:
                    angle = other.adj["angle"]      # tilt is per page
                    other.adj = dict(page.adj, angle=angle)
                    other.changed()
            self._refresh_strip()
            self.status.set("Adjustments copied to every page.")

    def straighten_page(self):
        page = self._need_page()
        if page:
            angle = cs.deskew_angle(page.img)
            if abs(angle) > cs.SMALL_TILT:
                # an item laid down askew: turn the picture itself and let
                # it grow, so that no corner of the item is lost. The Angle
                # slider stays free for a finer touch; Undo takes it back.
                page.remember("image", page.img, page.adj["angle"])
                page.img = cs.rotate_fine(page.img, angle, expand=True)
                page.adj["angle"] = 0.0
                self._load_adjust(page)
                self._page_changed(page, pixels=True)
                self.status.set(
                    f"Straightened by {_fmt(angle)}\u00b0. \"Crop to item\" "
                    "trims the empty border; Ctrl+Z undoes it.")
                return
            page.adj["angle"] = angle
            self._load_adjust(page)
            self._page_changed(page)
            self.status.set(f"Straightened by {_fmt(angle)}\u00b0." if angle
                            else "Already looks straight.")

    def crop_page(self):
        page = self._need_page()
        if page:
            page.remember("image", page.img, page.adj["angle"])
            img = cs.rotate_fine(page.img, page.adj["angle"])
            page.img = cs.crop_to_content(img)
            page.adj["angle"] = 0.0
            self._load_adjust(page)
            self._page_changed(page, pixels=True)

    def rotate_page(self, degrees):
        page = self._need_page()
        if page:
            page.remember("image", page.img, page.adj["angle"])
            page.img = page.img.rotate(degrees, expand=True)
            self._page_changed(page, pixels=True)

    def flip_page(self):
        page = self._need_page()
        if page:
            page.remember("image", page.img, page.adj["angle"])
            page.img = page.img.transpose(Image.FLIP_LEFT_RIGHT)
            self._page_changed(page, pixels=True)

    # ---- pages ----
    def _refresh_strip(self):
        c = self.strip
        c.delete("all")
        n = len(self.pages)
        self.pages_v.set("No pages scanned yet." if n == 0 else
                         f"{n} page{'s' if n != 1 else ''} ready to save.")
        x, top = 6, 6
        for i, page in enumerate(self.pages):
            if page.stale or page.thumb is None:
                t = page.render(max_side=self.thumb_h * 3)
                if t.mode == "1":
                    t = t.convert("L")
                t.thumbnail((self.thumb_h * 2, self.thumb_h))
                page.thumb = ImageTk.PhotoImage(t)
                page.stale = False
            tw, th = page.thumb.width(), page.thumb.height()
            tag = f"p{i}"
            sel = i == self.current
            c.create_rectangle(x - 3, top - 3, x + tw + 3, top + th + 3,
                               width=2, tags=tag, fill="white",
                               outline=ACCENT if sel else "#d1d5db")
            c.create_image(x, top, anchor="nw", image=page.thumb, tags=tag)
            c.create_text(x + tw / 2, top + self.thumb_h + 12,
                          text=str(i + 1), tags=tag,
                          fill=ACCENT if sel else MUTED,
                          font=("Segoe UI Semibold" if sel else "Segoe UI", 9))
            c.tag_bind(tag, "<Button-1>", lambda e, i=i: self.select_page(i))
            if sel:
                sel_x = (x, x + tw)
            x += tw + 16
        c.configure(scrollregion=(0, 0, max(x, 1), self.thumb_h + 30))
        if n and self.current is not None and x > c.winfo_width() > 1:
            c.xview_moveto(max(0.0, (sel_x[0] - 40) / x))

    def select_page(self, i):
        if i != self.current:
            self.zoom, self.pan = 1.0, (0.5, 0.5)
        self.current = i
        self._load_adjust(self.pages[i])
        self.view = "page"
        self._mark_view()
        self._redraw()
        self._refresh_strip()

    def _after_page_list_change(self):
        if not self.pages:
            self.current = None
            self.view = "glass"
        self._load_adjust(self._page())
        self._mark_view()
        self._redraw()
        self._refresh_strip()

    def move_page(self, step):
        page = self._need_page()
        j = (self.current or 0) + step
        if page and 0 <= j < len(self.pages):
            i = self.current
            self.pages[i], self.pages[j] = self.pages[j], self.pages[i]
            self.current = j
            self._after_page_list_change()

    def delete_page(self):
        if self._need_page():
            del self.pages[self.current]
            self.current = (min(self.current, len(self.pages) - 1)
                            if self.pages else None)
            self._after_page_list_change()

    def _on_delete_key(self, event):
        if not isinstance(event.widget, (ttk.Spinbox, ttk.Entry, tk.Entry)) \
                and self._page() and not self.busy:
            self.delete_page()

    def clear_pages(self):
        if self.pages and messagebox.askyesno(
                "Clear all", f"Remove all {len(self.pages)} scanned pages?"):
            self.pages.clear()
            self._after_page_list_change()

    def stitch_pages(self):
        """Join all pages (overlapping scans of one large original) into one."""
        n = len(self.pages)
        if n < 2:
            messagebox.showinfo(
                "Stitch pages",
                "Stitching joins several scans of something bigger than the "
                "glass into one picture.\n\n"
                "Scan the original in parts, moving it between scans so that "
                "each part overlaps the one before by a few centimetres. "
                "Then press this button.")
            return
        if len({p.dpi for p in self.pages}) > 1:
            messagebox.showerror(
                "Stitch pages", "The pages were scanned at different "
                "resolutions. Scan all parts at the same resolution.")
            return
        if not messagebox.askokcancel(
                "Stitch pages",
                f"Join all {n} pages into one picture?\n\n"
                "Each page has to overlap another by a few centimetres. "
                f"The {n} pages are replaced by the result; their "
                "adjustments are not carried over."):
            return
        try:
            import stitch
        except ImportError as e:           # numpy is not installed
            messagebox.showerror(
                "Stitch pages", f"Stitching needs the numpy package ({e}).\n\n"
                "Run setup.bat, or: pip install numpy")
            return
        parts = [p.img for p in self.pages]
        dpi, bw = self.pages[0].dpi, all(p.bw for p in self.pages)
        notes = []

        def job(progress):
            return stitch.stitch(parts, progress, notes.append)

        def done(img):
            for note in notes:
                cs._log("stitch " + note)
            self.pages[:] = [Page(img, dpi, bw)]
            self.current = 0
            self.view = "page"
            self._after_page_list_change()
            self.status.set(f"Stitched {n} pages into one picture of "
                            f"{img.width} x {img.height} px.")
        self._work(f"Stitching {n} pages...", job, done,
                   failed="Stitching failed")

    def save(self):
        if not self.pages:
            messagebox.showinfo("Save", "Scan a page first.")
            return
        path = filedialog.asksaveasfilename(
            initialdir=self.cfg.get("save_dir") or None, initialfile="scan",
            defaultextension=".pdf", filetypes=SAVE_TYPES)
        if not path:
            return
        self.cfg["save_dir"] = os.path.dirname(path)
        pages = list(self.pages)
        searchable = bool(self.searchable_v.get())

        def job(progress):
            out = []
            for n, p in enumerate(pages):
                out.append((p.render(), p.dpi))
                progress(50 * (n + 1) / len(pages))
            return write_pages(out, path, searchable,
                               lambda v: progress(50 + v / 2))

        def done(result):
            files, note = result
            self.status.set(f"Saved {len(files)} file"
                            f"{'s' if len(files) != 1 else ''}: {files[0]}"
                            + (f" ({note})" if note else ""))
            if not self.demo:
                self._save_settings()
        self._work("Saving...", job, done, failed="Save failed")

    def print_page(self):
        """Send the current page to Windows' print dialog (a 'copy')."""
        page = self._need_page()
        if page:
            self._print(page)

    def _print(self, page):
        try:
            fd, tmp = tempfile.mkstemp(prefix="canoscan-print-", suffix=".png")
            os.close(fd)
            page.render().save(tmp, "PNG", dpi=(page.dpi, page.dpi))
            os.startfile(tmp, "print")
            self.status.set("Sent to the Windows print dialog.")
        except OSError as e:
            messagebox.showerror("Print failed", str(e))

    # ---- extras, after Canon's CanoScan Toolbox: OCR, Mail, open in app ----
    def read_text(self):
        """Read the text on the current page with Windows' own OCR."""
        page = self._need_page()
        if not page:
            return
        img = page.render()
        self._work("Reading the text on the page...",
                   lambda progress: scan_extras.ocr_text(img),
                   self._show_text, failed="Could not read the text")

    def _show_text(self, text):
        if not text:
            self.status.set("No text found on this page.")
            messagebox.showinfo(
                "Read text", "No text was found on this page.\n\nText reads "
                "best from an upright page scanned at 300 dpi.")
            return
        n = len(text.split())
        self.status.set(f"Found {n} word{'s' if n != 1 else ''} on the page.")
        win = tk.Toplevel(self.root)
        win.title("Text on the page")
        win.geometry("620x460")
        win.transient(self.root)
        bar = ttk.Frame(win, padding=8)
        bar.pack(side="bottom", fill="x")
        box = tk.Text(win, wrap="word", font=("Segoe UI", 10), relief="flat",
                      padx=10, pady=8)
        box.pack(fill="both", expand=True)
        box.insert("1.0", text)

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(box.get("1.0", "end-1c"))
            self.status.set("Text copied to the clipboard.")

        def save():
            path = filedialog.asksaveasfilename(
                parent=win, initialdir=self.cfg.get("save_dir") or None,
                initialfile="scan", defaultextension=".txt",
                filetypes=[("Text file", "*.txt")])
            if path:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(box.get("1.0", "end-1c") + "\n")
                self.status.set(f"Text saved: {path}")
        ttk.Button(bar, text="Copy all", command=copy).pack(side="left")
        ttk.Button(bar, text="Save as text...", command=save).pack(
            side="left", padx=6)
        ttk.Button(bar, text="Close", command=win.destroy).pack(side="right")

    def mail_pages(self):
        """Put all pages, as one PDF, into a new message of the default mail
        program. The user writes and sends it there."""
        if not self.pages:
            messagebox.showinfo("E-mail", "Scan a page first.")
            return
        pages = list(self.pages)
        path = os.path.join(tempfile.mkdtemp(prefix="canoscan-mail-"),
                            time.strftime("scan-%Y%m%d-%H%M%S.pdf"))
        searchable = bool(self.searchable_v.get())

        def job(progress):
            out = []
            for n, p in enumerate(pages):
                out.append((p.render(), p.dpi))
                progress(100 * (n + 1) / (len(pages) + 1))
            write_pages(out, path, searchable)

        def failed(err):
            self.status.set("Could not open a new e-mail; the PDF is ready.")
            messagebox.showinfo(
                "E-mail", f"{err}\n\nThe pages are saved as a PDF instead. "
                "Its folder opens now: attach the file to a message "
                "yourself.")
            subprocess.Popen(["explorer", "/select,", path])

        def send():                    # returns when the message is closed
            try:
                scan_extras.mail_file(path, "Scan")
            except scan_extras.ExtraError as e:
                self.root.after(0, failed, e)

        def done(_):
            self.status.set("New e-mail opened with the pages attached as a "
                            "PDF.")
            threading.Thread(target=send, daemon=True).start()
        self._work("Making a PDF for the e-mail...", job, done,
                   failed="Could not make the PDF")

    def open_page(self):
        """Open the current page in Windows' default picture program."""
        page = self._need_page()
        if not page:
            return
        try:
            scan_extras.open_in_app(page.render(), page.dpi)
            self.status.set("Page opened in your picture program.")
        except OSError as e:
            messagebox.showerror("Open failed", str(e))


def run(demo=False):
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # sharp on HiDPI
        # Its own taskbar button with the app's icon, not Python's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "CanoScan.LiDE.ScanWindow")
    except Exception:
        pass
    root = tk.Tk()
    ScannerApp(root, demo=demo)
    root.mainloop()
