#!/usr/bin/env python3
"""
bee_manager.py - GUI to manage Bee AI suggested todos and Bee facts

PURPOSE:
    Two tabs, both driven by the same `bee` CLI as the morning report tooling.

    Suggested Todos: lists Bee's suggested todos (`bee todos suggestions`) in a
    sortable table (text, due, priority, project, alarm, created); selecting a row shows its
    details. Double-click the Due, Priority or Project cell to set them (due via
    calendar popup; priority P1-P4 as in Todoist, blank = P4; project from a dropdown
    of your Todoist projects, prefilled with default_project). "New project..." in
    that dropdown, or the New Project button, creates a Todoist project (optionally
    under a parent). Accept adds each checked suggestion to Todoist in its project
    with that due date and priority, then accepts it in Bee. Dismiss dismisses it in Bee.

    Facts: lists every Bee fact (confirmed and, if facts_include_unconfirmed,
    unconfirmed) with sortable Text / Tags / Confirmed / Created / ID columns, a
    search box, a tag filter and a Confirmed/Unconfirmed filter. Add..., Edit...
    (or double-click a row) and Delete manage facts; Confirm / Unconfirm change the
    confirmed flag of the checked facts. The app opens on the Suggested Todos tab and
    loads facts in the background at startup; each tab title shows its count.

    Selecting rows (both tabs): click the checkbox, Ctrl-click a row to toggle it,
    Shift-click to check a range, Space toggles the highlighted rows, and the
    checkbox header checks/unchecks every visible row. Actions apply to the checked
    rows that are visible (or to the highlighted rows if none are checked).
    Click a column heading to sort; click again to reverse.

USAGE:
    python3 bee_manager.py [OPTIONS]

EXAMPLES:
    python3 bee_manager.py
    python3 bee_manager.py --verbose
    python3 bee_manager.py --debug
    python3 bee_manager.py --config custom_bee_manager.yml
    python3 bee_manager.py --logfolder ~/logs

EXIT CODES:
    0 = Success
    1 = Configuration error
    2 = Execution error

REQUIREMENTS:
    - PyYAML, tkinter (python3-tk), todoist-api-python
    - credvault (secret todoist/api_token)
    - bee CLI (logged in; see `bee status`)

VERSION: 1.4.0
REVISION HISTORY:
    1.0.0 - Initial implementation (2026-10-12)
    1.1.0 - Project column (dropdown of Todoist projects, default_project prefill),
            create projects from the app; --logfolder, logs named <script>_YYMMDD.log
            (2026-10-26)
    1.2.0 - Hovering over a truncated table cell shows its full text in a tooltip
            (2026-11-09)
    1.3.0 - Facts tab: list/search/filter Bee facts; add, edit, delete, confirm and
            unconfirm. Ctrl-click / Shift-click / Space to check rows on both tabs;
            sort arrows on column headings; window remembers the last tab.
            New yml keys facts_page_size, facts_include_unconfirmed (2026-11-14)
    1.3.1 - Renamed from bee_todo_manager.py: config is now bee_manager.yml, logs are
            bee_manager_YYMMDD.log, window state in ~/.config/bee_manager/ (2026-11-14)
    1.4.0 - Cleaner look: clam theme, row height from the real font metrics (rows no
            longer clip on HiDPI), striped rows, bold headings, padded tabs/buttons,
            labelled details pane, counts in tab titles. Always opens on Suggested
            Todos; facts load in the background at startup. Dropped the Suggested
            Todos Status column (always "Pending") (2026-11-18)
"""
import argparse
import calendar
import json
import os
import subprocess
import sys
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from tkinter import font as tkfont, messagebox, ttk

import yaml

SCRIPT = os.path.basename(sys.argv[0])
SCRIPT_NAME = os.path.splitext(SCRIPT)[0]

DEFAULT_LOG_FOLDER = "/usr/local/logs"
FALLBACK_LOG_FOLDER = "~/logs"
_log_cfg = {"logfolder": None, "verbose": False, "debug": False}


def log_path(folder):
    """Today's logfile in folder; falls back to ~/logs if the folder can't be created."""
    folder = os.path.expanduser(folder or DEFAULT_LOG_FOLDER)
    try:
        os.makedirs(folder, exist_ok=True)
        if not os.access(folder, os.W_OK):
            raise PermissionError(f"{folder} is not writable")
    except OSError as exc:
        fallback = os.path.expanduser(FALLBACK_LOG_FOLDER)
        print(f"WARNING: cannot use log folder {folder} ({exc}); logging to {fallback}", file=sys.stderr)
        os.makedirs(fallback, exist_ok=True)
        folder = fallback
    _log_cfg["logfolder"] = folder
    return os.path.join(folder, f"{SCRIPT_NAME}_{datetime.now().strftime('%y%m%d')}.log")


def logit(msg, status="INFO", logFolder=None, debug=None, verbose=None, clearlog=False):
    """Write a timestamped line to <logfolder>/<script>_YYMMDD.log; echo to stdout if verbose/debug."""
    debug = _log_cfg["debug"] if debug is None else debug
    verbose = _log_cfg["verbose"] if verbose is None else verbose
    if debug:
        status = "DEBUG"
    elif verbose:
        status = "INFO"
    line = f"{datetime.now().strftime('%Y%m%d:%H%M%S')} {status} {msg}\n"
    with open(log_path(logFolder or _log_cfg["logfolder"]), "w" if clearlog else "a") as fh:
        fh.write(line)
    if debug or verbose:
        print(line, end="")


def find_config(cli_path):
    candidates = [cli_path] if cli_path else [f"./{SCRIPT_NAME}.yml", f"/usr/local/etc/{SCRIPT_NAME}.yml"]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    print(f"ERROR: config not found. Searched: {', '.join(c for c in candidates if c)}", file=sys.stderr)
    sys.exit(1)


def fmt_date(value):
    if not value:
        return ""
    return datetime.fromtimestamp(int(value) / 1000).strftime("%Y-%m-%d")


def fetch_suggestions(bee_binary, limit):
    cmd = [bee_binary, "todos", "suggestions", "--limit", str(limit), "--json"]
    logit(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"bee exited {result.returncode}: {result.stderr.strip() or result.stdout.strip()}")
    return json.loads(result.stdout).get("todoSuggestions", [])


def run_suggestion_action(bee_binary, action, todo_id):
    """Run accept-suggestion or dismiss-suggestion; return an error string or None."""
    cmd = [bee_binary, "todos", f"{action}-suggestion", str(todo_id), "--json"]
    logit(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False)
    if result.returncode != 0:
        return result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
    return None


def run_bee(bee_binary, args, timeout=60):
    """Run `bee <args> --json` and return the parsed JSON ({} if none).
    Raises RuntimeError with bee's first error line on a non-zero exit."""
    cmd = [bee_binary, *args, "--json"]
    logit(f"Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        # bee prints the error, then its usage text; keep just the error
        msg = (result.stderr.strip() or result.stdout.strip()).splitlines()
        raise RuntimeError(msg[0] if msg else f"bee exited {result.returncode}")
    try:
        return json.loads(result.stdout) if result.stdout.strip() else {}
    except ValueError:
        return {}


def fetch_facts(bee_binary, page_size=100, include_unconfirmed=True, on_page=None):
    """All Bee facts as {id: fact}, following next_cursor. `bee facts list` returns only
    confirmed facts; --unconfirmed returns only unconfirmed ones, so that is a second pass,
    run in parallel with the first. on_page(count) is called after each page."""
    facts, lock = {}, threading.Lock()

    def pages(flags):
        cursor = None
        while True:
            args = ["facts", "list", "--limit", str(page_size), *flags] + (["--cursor", cursor] if cursor else [])
            data = run_bee(bee_binary, args, timeout=120)
            if not isinstance(data, dict) or "facts" not in data:
                raise RuntimeError(f"unexpected reply from bee facts list: {str(data)[:200]}")
            with lock:
                for f in data["facts"]:
                    facts[f["id"]] = f
                count = len(facts)
            if on_page:
                on_page(count)
            cursor = data.get("next_cursor")
            if not cursor or not data["facts"]:
                return

    passes = [[], ["--unconfirmed"]] if include_unconfirmed else [[]]
    with ThreadPoolExecutor(max_workers=len(passes)) as pool:
        for future in [pool.submit(pages, flags) for flags in passes]:
            future.result()   # re-raises a failed pass
    return facts


def fact_action(bee_binary, action, fact_id=None, text=None):
    """Run one bee facts command; returns bee's JSON reply (the bee CLI rejects the
    `--opt=value` form, but takes text starting with '-' as a separate argument)."""
    args = {"create": lambda: ["facts", "create", "--text", text],
            "update": lambda: ["facts", "update", str(fact_id), "--text", text],
            "confirm": lambda: ["facts", "confirm", str(fact_id)],
            "unconfirm": lambda: ["facts", "update", str(fact_id), "--confirmed", "false"],
            "delete": lambda: ["facts", "delete", str(fact_id)]}[action]()
    return run_bee(bee_binary, args)


def fact_from_reply(data):
    """The fact dict in a create/update reply ({...} or {"fact": {...}}), or None."""
    if isinstance(data, dict):
        f = data.get("fact", data)
        if isinstance(f, dict) and "id" in f:
            return f
    return None


PRIORITIES = {"": 1, "P1": 4, "P2": 3, "P3": 2, "P4": 1}  # label -> Todoist API value


def parse_due(text):
    """Return a date for YYYY-MM-DD or YYYYMMDD, None if blank; ValueError if invalid."""
    text = text.strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"invalid due date '{text}' (use YYYY-MM-DD)")


_api = None


def todoist_api(cfg):
    """One TodoistAPI client per run, token from credvault."""
    global _api
    if _api is None:
        sys.path.insert(0, "/usr/local/bin")
        from credvault import get_secret
        from todoist_api_python.api import TodoistAPI
        _api = TodoistAPI(get_secret(cfg.get("todoist_secret", "todoist/api_token")))
    return _api


def fetch_projects(cfg):
    """Active Todoist projects as [(id, label, depth)]: Inbox first, then each project
    followed by its sub-projects in Todoist's order. label is 'Parent / Child'."""
    projects = [p for page in todoist_api(cfg).get_projects() for p in page if not p.is_archived]
    children = {}
    for p in projects:
        children.setdefault(p.parent_id, []).append(p)
    out = []

    def walk(parent_id, prefix, depth):
        for p in sorted(children.get(parent_id, []), key=lambda x: (not x.is_inbox_project, x.order)):
            label = f"{prefix}{p.name}"
            out.append((p.id, label, depth))
            walk(p.id, f"{label} / ", depth + 1)
    walk(None, "", 0)
    return out


def create_project(cfg, name, parent_id=None):
    return todoist_api(cfg).add_project(name=name[:120], parent_id=parent_id)


def add_to_todoist(cfg, content, description, due, priority, project_id=None):
    """Create a Todoist task in project_id (None = Inbox)."""
    return todoist_api(cfg).add_task(content=content[:500], description=(description or "")[:16000] or None,
                                     due_date=due, priority=PRIORITIES[priority], project_id=project_id)


STATE_FILE = os.path.expanduser(f"~/.config/{SCRIPT_NAME}/state.json")


def load_state():
    try:
        with open(STATE_FILE) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


class DatePicker(tk.Toplevel):
    """Modal month calendar; calls on_pick('YYYY-MM-DD' or '') when a day/Clear is chosen."""

    def __init__(self, parent, start, on_pick):
        super().__init__(parent)
        self.title("Choose due date")
        self.resizable(False, False)
        self.on_pick = on_pick
        today = date.today()
        self.year, self.month = (start or today).year, (start or today).month
        self.selected = start
        head = ttk.Frame(self, padding=4)
        head.pack(fill="x")
        ttk.Button(head, text="<", width=3, command=lambda: self.shift(-1)).pack(side="left")
        self.title_var = tk.StringVar()
        ttk.Label(head, textvariable=self.title_var, anchor="center").pack(side="left", expand=True, fill="x")
        ttk.Button(head, text=">", width=3, command=lambda: self.shift(1)).pack(side="right")
        self.grid_frame = ttk.Frame(self, padding=4)
        self.grid_frame.pack()
        foot = ttk.Frame(self, padding=4)
        foot.pack(fill="x")
        ttk.Button(foot, text="Today", command=lambda: self.pick(today)).pack(side="left")
        ttk.Button(foot, text="Clear", command=lambda: self.pick(None)).pack(side="left", padx=4)
        ttk.Button(foot, text="Cancel", command=self.destroy).pack(side="right")
        self.draw()
        self.transient(parent)
        self.wait_visibility()
        self.grab_set()

    def shift(self, delta):
        m = self.month - 1 + delta
        self.year, self.month = self.year + m // 12, m % 12 + 1
        self.draw()

    def draw(self):
        for w in self.grid_frame.winfo_children():
            w.destroy()
        self.title_var.set(f"{calendar.month_name[self.month]} {self.year}")
        for c, name in enumerate(calendar.day_abbr):
            ttk.Label(self.grid_frame, text=name[:2], anchor="center").grid(row=0, column=c)
        for r, week in enumerate(calendar.Calendar(firstweekday=0).monthdayscalendar(self.year, self.month), 1):
            for c, day in enumerate(week):
                if day:
                    d = date(self.year, self.month, day)
                    tk.Button(self.grid_frame, text=str(day), width=3, relief="flat",
                              font=("TkDefaultFont", 9, "bold") if d == date.today() else "TkDefaultFont",
                              bg="#bcd" if d == self.selected else self.cget("bg"),
                              command=lambda d=d: self.pick(d)).grid(row=r, column=c)

    def pick(self, d):
        self.on_pick(d.strftime("%Y-%m-%d") if d else "")
        self.destroy()


class NewProjectDialog(tk.Toplevel):
    """Modal dialog: project name and optional parent; calls on_ok(name, parent_id)."""

    def __init__(self, parent, projects, on_ok):
        super().__init__(parent)
        self.title("New Todoist project")
        self.resizable(False, False)
        self.on_ok = on_ok
        self.parents = {"(none - top level)": None}
        self.parents.update({label: pid for pid, label, _ in projects})
        body = ttk.Frame(self, padding=10)
        body.pack(fill="both")
        ttk.Label(body, text="Name:").grid(row=0, column=0, sticky="w")
        self.name_var = tk.StringVar()
        entry = ttk.Entry(body, textvariable=self.name_var, width=40)
        entry.grid(row=0, column=1, sticky="we", pady=2)
        ttk.Label(body, text="Parent:").grid(row=1, column=0, sticky="w")
        self.parent_var = tk.StringVar(value="(none - top level)")
        ttk.Combobox(body, textvariable=self.parent_var, values=list(self.parents), state="readonly",
                     width=38).grid(row=1, column=1, sticky="we", pady=2)
        foot = ttk.Frame(body)
        foot.grid(row=2, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(foot, text="Create", command=self.ok).pack(side="left")
        ttk.Button(foot, text="Cancel", command=self.destroy).pack(side="left", padx=(4, 0))
        self.bind("<Return>", lambda _e: self.ok())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.transient(parent)
        self.wait_visibility()
        self.grab_set()
        entry.focus_set()

    def ok(self):
        name = self.name_var.get().strip()
        if not name:
            messagebox.showerror("New project", "Enter a project name.", parent=self)
            return
        self.on_ok(name, self.parents.get(self.parent_var.get()))
        self.destroy()


class FactDialog(tk.Toplevel):
    """Modal multi-line editor for a fact's text; calls on_ok(text) on Save (Ctrl+Enter)."""

    def __init__(self, parent, title, text, on_ok, font_size=12):
        super().__init__(parent)
        self.title(title)
        self.on_ok = on_ok
        body = ttk.Frame(self, padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="Fact text:").pack(anchor="w")
        self.text = tk.Text(body, width=70, height=6, wrap="word", font=("TkDefaultFont", font_size))
        self.text.pack(fill="both", expand=True, pady=(2, 8))
        self.text.insert("1.0", text or "")
        foot = ttk.Frame(body)
        foot.pack(fill="x")
        ttk.Label(foot, text="Ctrl+Enter to save", foreground="gray").pack(side="left")
        ttk.Button(foot, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(foot, text="Save", command=self.ok).pack(side="right", padx=(0, 4))
        self.bind("<Control-Return>", lambda _e: self.ok() or "break")
        self.bind("<Escape>", lambda _e: self.destroy())
        self.transient(parent)
        self.wait_visibility()
        self.grab_set()
        self.text.focus_set()
        self.text.mark_set("insert", "end-1c")

    def ok(self):
        text = " ".join(self.text.get("1.0", "end").split())
        if not text:
            messagebox.showerror("Fact", "Enter the fact text.", parent=self)
            return
        self.on_ok(text)
        self.destroy()


class CellTooltip:
    """Shows a cell's full text in a popup when the mouse rests on a Treeview cell
    whose text is wider than its column (i.e. displayed truncated)."""
    DELAY_MS = 400
    PAD = 14  # Treeview's own left/right cell padding, so near-fits still count as truncated

    def __init__(self, tree, cell_font):
        self.tree, self.font = tree, cell_font
        self.key = None      # (row, column) under the mouse
        self.pending = None  # after() id while waiting to show
        self.tip = None      # the popup Toplevel
        tree.bind("<Motion>", self.on_motion, add="+")
        for seq in ("<Leave>", "<ButtonPress>", "<MouseWheel>", "<Button-4>", "<Button-5>", "<KeyPress>"):
            tree.bind(seq, self.hide, add="+")

    def on_motion(self, event):
        tree = self.tree
        row, col = tree.identify_row(event.y), tree.identify_column(event.x)
        key = (row, col) if row and tree.identify_region(event.x, event.y) == "cell" else None
        if key == self.key:
            return
        self.hide()
        self.key = key
        if not key:
            return
        column = tree["columns"][int(col[1:]) - 1]
        text = str(tree.set(row, column))
        if text and self.font.measure(text) + self.PAD > tree.column(column, "width"):
            self.pending = tree.after(self.DELAY_MS, self.show, text, event.x_root, event.y_root)

    def show(self, text, x, y):
        self.pending = None
        tip = self.tip = tk.Toplevel(self.tree)
        tip.wm_overrideredirect(True)
        tk.Label(tip, text=text, justify="left", wraplength=700, font=self.font, background="#ffffe0",
                 relief="solid", borderwidth=1, padx=6, pady=3).pack()
        tip.update_idletasks()
        # keep the popup on screen
        x = min(x + 12, tip.winfo_screenwidth() - tip.winfo_reqwidth() - 4)
        y = y + 18 if y + 18 + tip.winfo_reqheight() < tip.winfo_screenheight() else y - tip.winfo_reqheight() - 8
        tip.wm_geometry(f"+{max(0, x)}+{max(0, y)}")

    def hide(self, _event=None):
        self.key = None
        if self.pending:
            self.tree.after_cancel(self.pending)
            self.pending = None
        if self.tip:
            self.tip.destroy()
            self.tip = None


# Colours
BG, SURFACE, STRIPE = "#f4f5f7", "#ffffff", "#f3f6fa"
TEXT, MUTED, BORDER = "#1f2328", "#6a737d", "#d0d7de"
ACCENT, ACCENT_DARK, SELECT, HEADING = "#2f6fb3", "#245a93", "#cfe1f7", "#e8ebef"

CHECKED, UNCHECKED = "☑", "☐"
SHIFT_MASK, CONTROL_MASK = 0x0001, 0x0004


class CheckTable(ttk.Frame):
    """A notebook tab: toolbar, sortable Treeview whose first column is a checkbox,
    details pane, progress bar and status line. Subclasses set COLUMNS (first is
    "check"; "text" stretches) and implement rows(), show_details(), edit_cell().

    Checking rows: click the box; Ctrl-click toggles a row; Shift-click checks the
    range from the last clicked row; Space toggles the highlighted rows; the box
    header checks/unchecks all visible rows."""
    COLUMNS = ()
    COLUMN_CHARS = {}   # fixed-column widths in characters (default 12)
    NOUN = "rows"

    def __init__(self, master, app):
        super().__init__(master)
        self.app, self.cfg = app, app.cfg
        self.bee_binary = app.bee_binary
        self.items = {}       # id -> record from bee
        self.checked = set()  # ids ticked in the checkbox column
        self.anchor = None    # last plainly/ctrl-clicked row, start of a Shift-click range
        self.sort_col, self.sort_rev = "created", True
        self.action_btns = []  # disabled while a bulk action runs

        self.toolbar = ttk.Frame(self, padding=(10, 10, 10, 8))
        self.toolbar.pack(fill="x")
        frame = ttk.Frame(self, style="Card.TFrame", padding=1)
        frame.pack(fill="both", expand=True, padx=10)
        cell_font = app.cell_font
        self.tree = ttk.Treeview(frame, columns=[c[0] for c in self.COLUMNS], show="headings")
        self.tree.tag_configure("odd", background=STRIPE)
        for key, label, width in self.COLUMNS:
            self.tree.heading(key, text=label, anchor="w" if key == "text" else "center",
                              command=self.toggle_all if key == "check" else lambda k=key: self.sort_by(k))
            if key not in ("check", "text"):
                width = self.COLUMN_CHARS.get(key, 12) * cell_font.measure("0")
            self.tree.column(key, width=width, minwidth=width if key != "text" else 200,
                             stretch=(key == "text"), anchor="w" if key == "text" else "center")
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Configure>", self.fit_text_column)
        self.tree.bind("<<TreeviewSelect>>", self.show_details)
        self.tree.bind("<Double-1>", self._double_click)
        self.tree.bind("<Button-1>", self.on_click)
        self.tree.bind("<space>", self.toggle_selected)
        self.tooltip = CellTooltip(self.tree, cell_font)

        ttk.Label(self, text="Details", style="Section.TLabel").pack(anchor="w", padx=12, pady=(10, 2))
        self.details = tk.Text(self, height=6, wrap="word", state="disabled", font=cell_font,
                               bg=SURFACE, fg=TEXT, relief="flat", padx=10, pady=8,
                               highlightthickness=1, highlightbackground=BORDER, highlightcolor=BORDER)
        self.details.pack(fill="x", padx=10)
        self.progress = ttk.Progressbar(self, mode="determinate", style="Thin.Horizontal.TProgressbar")
        self.progress.pack(fill="x", padx=10, pady=(8, 0))
        self.status_var = tk.StringVar()
        ttk.Label(self, textvariable=self.status_var, anchor="w", style="Status.TLabel",
                  padding=(12, 4, 12, 6)).pack(fill="x")

    # --- subclass hooks -------------------------------------------------------
    def rows(self):
        """Visible rows: dicts with "id", a value per column, optional "_<col>" sort keys."""
        return []

    def show_details(self, _event=None):
        pass

    def edit_cell(self, event, row, key):
        pass

    def status_text(self):
        shown, checked = len(self.tree.get_children()), len(self.targets(fallback=False))
        return f"{shown} {self.NOUN}" + (f", {checked} checked" if checked else "")

    # --- table ----------------------------------------------------------------
    def populate(self):
        col = self.sort_col

        def sort_key(r):
            v = r.get("_" + col, r.get(col))
            return (v is None, "" if v is None else (v.lower() if isinstance(v, str) else v))
        rows = sorted(self.rows(), key=sort_key, reverse=self.sort_rev)
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for n, r in enumerate(rows):
            self.tree.insert("", "end", iid=str(r["id"]), tags=("odd",) if n % 2 else (),
                             values=[CHECKED if r["id"] in self.checked else UNCHECKED]
                             + [r[c[0]] for c in self.COLUMNS[1:]])
        for key, label, _ in self.COLUMNS[1:]:
            arrow = (" ▼" if self.sort_rev else " ▲") if key == col else ""
            self.tree.heading(key, text=label + arrow)
        keep = [s for s in selected if self.tree.exists(s)]
        if keep:
            self.tree.selection_set(keep)
            self.tree.see(keep[0])
        self.update_status()

    def update_status(self):
        self.status_var.set(self.status_text())
        self.app.set_tab_title(self, len(self.items))

    def sort_by(self, col):
        self.sort_rev = not self.sort_rev if col == self.sort_col else False
        self.sort_col = col
        self.populate()

    def fit_text_column(self, event):
        # Treeview only grows stretch columns, never shrinks them, so size it explicitly.
        others = sum(self.tree.column(c[0], "width") for c in self.COLUMNS if c[0] != "text")
        self.tree.column("text", width=max(200, event.width - others - 2))

    # --- checking rows ----------------------------------------------------------
    def set_checked(self, rows, on):
        for row in rows:
            (self.checked.add if on else self.checked.discard)(int(row))
            self.tree.set(row, "check", CHECKED if on else UNCHECKED)
        self.update_status()

    def on_click(self, event):
        self.tooltip.hide()
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        row = self.tree.identify_row(event.y)
        if not row:
            return None
        if self.tree.identify_column(event.x) == "#1":
            self.set_checked([row], int(row) not in self.checked)
            self.anchor = row
            return "break"   # don't move the highlight when ticking a box
        if event.state & SHIFT_MASK and self.anchor and self.tree.exists(self.anchor):
            kids = self.tree.get_children()
            a, b = sorted((kids.index(self.anchor), kids.index(row)))
            self.set_checked(kids[a:b + 1], True)
        elif event.state & CONTROL_MASK:
            self.set_checked([row], int(row) not in self.checked)
            self.anchor = row
        else:
            self.anchor = row
        return None   # let Treeview update the highlight too

    def toggle_selected(self, _event=None):
        self.tooltip.hide()
        rows = self.tree.selection()
        if rows:
            self.set_checked(rows, not all(int(r) in self.checked for r in rows))
        return "break"

    def toggle_all(self):
        visible = self.tree.get_children()
        self.set_checked(visible, not all(int(r) in self.checked for r in visible))

    def targets(self, fallback=True):
        """Checked ids among the visible rows; if none are checked (and fallback),
        the highlighted rows."""
        ids = [int(r) for r in self.tree.get_children() if int(r) in self.checked]
        if not ids and fallback:
            ids = [int(r) for r in self.tree.selection()]
        return ids

    def _double_click(self, event):
        self.tooltip.hide()
        if self.tree.identify_region(event.x, event.y) != "cell":
            return
        row = self.tree.identify_row(event.y)
        key = self.COLUMNS[int(self.tree.identify_column(event.x)[1:]) - 1][0]
        if row and key != "check":
            self.edit_cell(event, row, key)

    # --- background work -----------------------------------------------------
    def run_bulk(self, verb, ids, worker, done):
        """Run worker(id) -> error string or None for each id on a thread, with progress;
        then on the UI thread show any errors and call done(ok_ids)."""
        self.progress.configure(maximum=len(ids), value=0)
        for b in self.action_btns:
            b.state(["disabled"])
        self.status_var.set(f"{verb}: 0 of {len(ids)}")

        def work():
            ok, errors = [], []
            for n, item_id in enumerate(ids, 1):
                try:
                    err = worker(item_id)
                except Exception as exc:
                    err = str(exc)
                if err:
                    logit(f"{verb} {item_id} failed: {err}", "ERROR")
                    errors.append(f"{item_id}: {err}")
                else:
                    logit(f"{verb} {item_id} ok")
                    ok.append(item_id)
                self.after(0, self._progress, verb, n, len(ids))
            self.after(0, self._bulk_done, ok, errors, done)
        threading.Thread(target=work, daemon=True).start()

    def _progress(self, verb, n, total):
        self.progress.configure(value=n)
        self.status_var.set(f"{verb}: {n} of {total}")

    def _bulk_done(self, ok, errors, done):
        for b in self.action_btns:
            b.state(["!disabled"])
        self.progress.configure(value=0)
        if errors:
            more = f"\n...and {len(errors) - 5} more (see log)" if len(errors) > 5 else ""
            messagebox.showerror("Bee CLI error", "\n".join(errors[:5]) + more)
        done(ok)

    def background(self, desc, func, done):
        """Run func() on a thread; done(result) on the UI thread, or an error box."""
        self.status_var.set(f"{desc}...")

        def work():
            try:
                result = func()
                self.after(0, done, result)
            except Exception as exc:
                logit(f"{desc} failed: {exc}", "ERROR")
                self.after(0, lambda: (messagebox.showerror("Bee CLI error", f"{desc} failed: {exc}"),
                                       self.update_status()))
        threading.Thread(target=work, daemon=True).start()


class TodosTab(CheckTable):
    COLUMNS = (("check", CHECKED, 40), ("text", "Suggested Todo", 520), ("due", "Due", 110), ("priority", "Priority", 70), ("project", "Project", 160),
               ("alarm", "Alarm", 80), ("created", "Created", 80))
    COLUMN_CHARS = {"project": 22}
    NOUN = "suggested todos"

    def __init__(self, master, app):
        super().__init__(master, app)
        self.edits = {}  # todo id -> {"due": str, "priority": str, "project": (id, label)}
        self.projects = []  # [(id, label, depth)] from Todoist
        self.default_project = self.cfg.get("default_project", "Inbox")
        self.limit = int(self.cfg.get("limit", 200))

        ttk.Button(self.toolbar, text="Refresh", command=self.refresh).pack(side="left")
        self.action_btns = [
            ttk.Button(self.toolbar, text="Accept", style="Accent.TButton", command=lambda: self.act("accept")),
            ttk.Button(self.toolbar, text="Dismiss", command=lambda: self.act("dismiss")),
        ]
        self.action_btns[0].pack(side="left", padx=(12, 0))
        self.action_btns[1].pack(side="left", padx=6)
        ttk.Button(self.toolbar, text="New Project...", command=self.new_project).pack(side="right")
        self.refresh()
        self.load_projects()

    def refresh(self):
        self.status_var.set("Loading suggestions...")
        threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try:
            todos = fetch_suggestions(self.bee_binary, self.limit)
            self.after(0, self._loaded, todos)
        except Exception as exc:
            logit(f"Fetch failed: {exc}", "ERROR")
            self.after(0, self._failed, exc)

    def _loaded(self, todos):
        self.items = {t["id"]: t for t in todos}
        self.checked &= set(self.items)
        logit(f"Fetched {len(todos)} suggestions")
        self.populate()

    def _failed(self, exc):
        self.status_var.set("Load failed")
        messagebox.showerror("Bee CLI error", str(exc))

    def load_projects(self, then=None):
        """Fetch Todoist projects in the background; then(projects) runs afterwards."""
        def work():
            try:
                projects = fetch_projects(self.cfg)
                logit(f"Fetched {len(projects)} Todoist projects")
                self.after(0, self._projects_loaded, projects, then)
            except Exception as exc:
                logit(f"Todoist project fetch failed: {exc}", "ERROR")
                self.after(0, lambda: messagebox.showerror("Todoist", f"Could not load projects: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    def _projects_loaded(self, projects, then):
        self.projects = projects
        if self.items:
            self.populate()
        if then:
            then(projects)

    def project_default(self):
        """(id, label) for default_project; id None = Inbox."""
        for pid, label, _ in self.projects:
            if label.lower() == str(self.default_project).lower():
                return (pid, label)
        return (None, "Inbox")

    def row_project(self, todo_id):
        return self.edits.get(todo_id, {}).get("project") or self.project_default()

    def new_project(self, row=None):
        """Ask for a name/parent, create it in Todoist, reload the list; set it on row if given."""
        def created(name, parent_id):
            self.status_var.set(f"Creating project {name}...")

            def work():
                try:
                    p = create_project(self.cfg, name, parent_id)
                    logit(f"Created Todoist project {p.name} ({p.id})")
                    self.after(0, lambda: self.load_projects(then=lambda projects: self._project_created(p.id, row)))
                except Exception as exc:
                    logit(f"Create project {name} failed: {exc}", "ERROR")
                    self.after(0, lambda: messagebox.showerror("Todoist", f"Could not create project: {exc}"))
            threading.Thread(target=work, daemon=True).start()
        NewProjectDialog(self.winfo_toplevel(), self.projects, created)

    def _project_created(self, project_id, row):
        label = next((lbl for pid, lbl, _ in self.projects if pid == project_id), None)
        self.status_var.set(f"Created project {label}")
        if row and label:
            self._set_project(row, (project_id, label))

    def _set_project(self, row, project):
        self.edits.setdefault(int(row), {})["project"] = project
        self.tree.set(row, "project", project[1])

    def act(self, action):
        ids = self.targets()
        if not ids:
            return
        if action == "accept":
            try:
                for i in ids:
                    parse_due(self.edits.get(i, {}).get("due", ""))
            except ValueError as exc:
                messagebox.showerror("Due date", str(exc))
                return
        label = "Add to Todoist and accept" if action == "accept" else "Dismiss"
        if not messagebox.askyesno(action.title(), f"{label} {len(ids)} suggestion(s)?"):
            return
        self.run_bulk(action.title(), ids, lambda i: self._do(action, i), lambda _ok: self.refresh())

    def _do(self, action, todo_id):
        """Worker for one suggestion (runs on the bulk thread); returns an error or None."""
        if action == "accept":
            t, e = self.items[todo_id], self.edits.get(todo_id, {})
            try:
                project_id, project_label = self.row_project(todo_id)
                add_to_todoist(self.cfg, t.get("text") or "", t.get("details"),
                               parse_due(e.get("due", "")), e.get("priority", ""), project_id)
                logit(f"Todoist task added for {todo_id} in {project_label}")
            except Exception as exc:
                return f"Todoist: {exc}"
        return run_suggestion_action(self.bee_binary, action, todo_id)

    def rows(self):
        out = []
        for t in self.items.values():
            e = self.edits.get(t["id"], {})
            out.append({"id": t["id"], "text": (t.get("text") or "").strip(),
                        "alarm": fmt_date(t.get("alarm_at")), "_alarm": t.get("alarm_at") or 0,
                        "due": e.get("due", ""), "priority": e.get("priority", ""),
                        "project": self.row_project(t["id"])[1],
                        "created": fmt_date(t.get("created_at")), "_created": t.get("created_at") or 0})
        return out

    def _set_edit(self, row, key, value):
        self.edits.setdefault(int(row), {})[key] = value
        self.tree.set(row, key, value)

    def edit_cell(self, event, row, key):
        if key == "text":
            self.set_checked([row], int(row) not in self.checked)
        elif key == "priority":
            menu = tk.Menu(self, tearoff=0)
            for label, text in (("P1", "P1 - Urgent"), ("P2", "P2 - High"), ("P3", "P3 - Medium"),
                                ("P4", "P4 - Normal"), ("", "(none)")):
                menu.add_command(label=text, command=lambda v=label: self._set_edit(row, "priority", v))
            menu.tk_popup(event.x_root, event.y_root)
        elif key == "project":
            menu = tk.Menu(self, tearoff=0)
            if not self.projects:
                menu.add_command(label="(loading Todoist projects...)", state="disabled")
            for pid, label, depth in self.projects:
                name = label.rsplit(" / ", 1)[-1]
                menu.add_command(label=("    " * depth) + name,
                                 command=lambda p=(pid, label): self._set_project(row, p))
            menu.add_separator()
            menu.add_command(label="New project...", command=lambda: self.new_project(row))
            menu.tk_popup(event.x_root, event.y_root)
        elif key == "due":
            try:
                start = parse_due(self.tree.set(row, "due"))
            except ValueError:
                start = None
            DatePicker(self.winfo_toplevel(), start, lambda v: self._set_edit(row, "due", v))

    def show_details(self, _event=None):
        sel = self.tree.selection()
        t = self.items.get(int(sel[0])) if sel else None
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if t:
            self.details.insert("1.0", t.get("details") or "")
        self.details.configure(state="disabled")


ALL_TAGS = "(all tags)"
SHOW_CHOICES = ("All", "Confirmed", "Unconfirmed")


class FactsTab(CheckTable):
    COLUMNS = (("check", CHECKED, 40), ("text", "Fact", 520), ("tags", "Tags", 160),
               ("confirmed", "Confirmed", 90), ("created", "Created", 80), ("id", "ID", 80))
    COLUMN_CHARS = {"tags": 22, "confirmed": 10, "id": 10}
    NOUN = "facts"

    def __init__(self, master, app):
        super().__init__(master, app)
        self.page_size = max(1, min(100, int(self.cfg.get("facts_page_size", 100))))
        self.include_unconfirmed = bool(self.cfg.get("facts_include_unconfirmed", True))
        self.loaded = self.loading = False
        self._filter_job = None

        buttons = ttk.Frame(self.toolbar)
        buttons.pack(fill="x")
        self.refresh_btn = ttk.Button(buttons, text="Refresh", command=self.refresh)
        self.refresh_btn.pack(side="left")
        self.action_btns = []
        for text, cmd, gap in (("Add...", self.add_fact, 12), ("Edit...", self.edit_fact, 4),
                               ("Delete", self.delete_facts, 4), ("Confirm", lambda: self.set_confirmed(True), 12),
                               ("Unconfirm", lambda: self.set_confirmed(False), 4)):
            b = ttk.Button(buttons, text=text, command=cmd)
            b.pack(side="left", padx=(gap * 3 // 2, 0))
            self.action_btns.append(b)

        filters = ttk.Frame(self.toolbar)
        filters.pack(fill="x", pady=(10, 0))
        ttk.Label(filters, text="Search:").pack(side="left")
        self.search_var = tk.StringVar()
        search = ttk.Entry(filters, textvariable=self.search_var, width=40)
        search.pack(side="left", padx=(4, 0))
        search.bind("<Escape>", lambda _e: self.search_var.set(""))
        self.search_var.trace_add("write", lambda *_: self._schedule_filter())
        ttk.Label(filters, text="Tag:").pack(side="left", padx=(12, 0))
        self.tag_var = tk.StringVar(value=ALL_TAGS)
        self.tag_box = ttk.Combobox(filters, textvariable=self.tag_var, values=[ALL_TAGS], state="readonly", width=20)
        self.tag_box.pack(side="left", padx=(4, 0))
        self.tag_box.bind("<<ComboboxSelected>>", lambda _e: self.populate())
        ttk.Label(filters, text="Show:").pack(side="left", padx=(12, 0))
        self.show_var = tk.StringVar(value="All")
        show = ttk.Combobox(filters, textvariable=self.show_var, values=SHOW_CHOICES, state="readonly", width=12)
        show.pack(side="left", padx=(4, 0))
        show.bind("<<ComboboxSelected>>", lambda _e: self.populate())

        self.tree.bind("<Delete>", lambda _e: self.delete_facts())
        self.status_var.set("Facts will load in the background")

    # --- loading -------------------------------------------------------------
    def ensure_loaded(self):
        if not self.loaded and not self.loading:
            self.refresh()

    def refresh(self):
        if self.loading:
            return
        self.loading = True
        self.refresh_btn.state(["disabled"])
        for b in self.action_btns:
            b.state(["disabled"])
        self.status_var.set("Loading facts...")

        def work():
            try:
                facts = fetch_facts(self.bee_binary, self.page_size, self.include_unconfirmed,
                                    on_page=lambda n: self.after(0, self.status_var.set, f"Loading facts... {n}"))
                self.after(0, self._loaded, facts, None)
            except Exception as exc:
                logit(f"Fact fetch failed: {exc}", "ERROR")
                self.after(0, self._loaded, None, exc)
        threading.Thread(target=work, daemon=True).start()

    def _loaded(self, facts, exc):
        self.loading = False
        self.refresh_btn.state(["!disabled"])
        for b in self.action_btns:
            b.state(["!disabled"])
        if exc:
            self.status_var.set("Load failed")
            messagebox.showerror("Bee CLI error", f"Could not load facts: {exc}")
            return
        self.loaded = True
        self.items = facts
        self.checked &= set(facts)
        logit(f"Fetched {len(facts)} facts")
        self.refresh_tags()
        self.populate()

    def refresh_tags(self):
        tags = sorted({t for f in self.items.values() for t in f.get("tags") or [] if t}, key=str.lower)
        self.tag_box.configure(values=[ALL_TAGS] + tags)
        if self.tag_var.get() not in tags:
            self.tag_var.set(ALL_TAGS)

    # --- table ----------------------------------------------------------------
    def _schedule_filter(self):
        if self._filter_job:
            self.after_cancel(self._filter_job)
        self._filter_job = self.after(250, self._apply_filter)

    def _apply_filter(self):
        self._filter_job = None
        self.populate()

    def rows(self):
        show, tag = self.show_var.get(), self.tag_var.get()
        query = self.search_var.get().strip().lower()
        out = []
        for f in self.items.values():
            confirmed = bool(f.get("confirmed"))
            tags = [t for t in f.get("tags") or [] if t]
            if (show == "Confirmed" and not confirmed) or (show == "Unconfirmed" and confirmed):
                continue
            if tag != ALL_TAGS and tag not in tags:
                continue
            text, tag_text = (f.get("text") or "").strip(), ", ".join(tags)
            if query and query not in text.lower() and query not in tag_text.lower():
                continue
            out.append({"id": f["id"], "text": text, "tags": tag_text, "confirmed": "Yes" if confirmed else "No",
                        "created": fmt_date(f.get("created_at")), "_created": f.get("created_at") or 0})
        return out

    def status_text(self):
        shown, total = len(self.tree.get_children()), len(self.items)
        unconfirmed = sum(1 for f in self.items.values() if not f.get("confirmed"))
        checked = len(self.targets(fallback=False))
        hidden = len(self.checked) - checked
        return (f"{shown} of {total} facts shown ({unconfirmed} unconfirmed)"
                + (f", {checked} checked" if checked else "")
                + (f" (+{hidden} checked but hidden by filter)" if hidden else ""))

    def show_details(self, _event=None):
        sel = self.tree.selection()
        f = self.items.get(int(sel[0])) if sel else None
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if f:
            self.details.insert("1.0", f"{f.get('text') or ''}\n\nTags: {', '.join(f.get('tags') or []) or '-'}"
                                       f"    Confirmed: {'yes' if f.get('confirmed') else 'no'}"
                                       f"    Created: {fmt_date(f.get('created_at'))}    ID: {f['id']}")
        self.details.configure(state="disabled")

    def edit_cell(self, event, row, key):
        self.edit_fact(int(row))

    def select_fact(self, fact_id):
        row = str(fact_id)
        if self.tree.exists(row):
            self.tree.selection_set(row)
            self.tree.see(row)

    # --- actions ----------------------------------------------------------------
    def add_fact(self):
        if not self.loaded:
            return

        def save(text):
            self.background("Adding fact", lambda: fact_action(self.bee_binary, "create", text=text),
                            lambda reply: self._added(reply, text))
        FactDialog(self.winfo_toplevel(), "Add fact", "", save, self.app.font_size)

    def _added(self, reply, text):
        fact = fact_from_reply(reply)
        if not fact:   # unexpected reply shape: reload to pick it up
            logit(f"Fact created ({text[:60]}); reply had no fact, reloading")
            self.refresh()
            return
        fact.setdefault("text", text)
        fact.setdefault("tags", [])
        fact.setdefault("confirmed", True)
        fact.setdefault("created_at", int(datetime.now().timestamp() * 1000))
        self.items[fact["id"]] = fact
        logit(f"Created fact {fact['id']}")
        self.refresh_tags()
        self.populate()
        self.select_fact(fact["id"])

    def edit_fact(self, fact_id=None):
        if fact_id is None:
            sel = self.tree.selection()
            ids = [int(sel[0])] if len(sel) == 1 else self.targets(fallback=False)
            if len(ids) != 1:
                messagebox.showinfo("Edit fact", "Highlight or check exactly one fact to edit.")
                return
            fact_id = ids[0]
        old = self.items[fact_id].get("text") or ""

        def save(text):
            if text == old:
                return
            self.background(f"Updating fact {fact_id}",
                            lambda: fact_action(self.bee_binary, "update", fact_id, text=text),
                            lambda reply: self._updated(fact_id, text, reply))
        FactDialog(self.winfo_toplevel(), f"Edit fact {fact_id}", old, save, self.app.font_size)

    def _updated(self, fact_id, text, reply):
        fact = fact_from_reply(reply)
        if fact_id in self.items:
            self.items[fact_id].update(fact or {"text": text})
        logit(f"Updated fact {fact_id}")
        self.populate()
        self.show_details()

    def delete_facts(self):
        ids = self.targets() if self.loaded else []
        if not ids:
            return
        preview = "\n".join(f"- {(self.items[i].get('text') or '')[:80]}" for i in ids[:5])
        more = f"\n...and {len(ids) - 5} more" if len(ids) > 5 else ""
        if not messagebox.askyesno("Delete facts", f"Permanently delete {len(ids)} fact(s) from Bee?\n\n"
                                                   f"{preview}{more}", icon="warning"):
            return
        self.run_bulk("Delete fact", ids, lambda i: fact_action(self.bee_binary, "delete", i) and None,
                      self._deleted)

    def _deleted(self, ok):
        for i in ok:
            self.items.pop(i, None)
            self.checked.discard(i)
        self.refresh_tags()
        self.populate()
        self.show_details()

    def set_confirmed(self, value):
        ids = [i for i in (self.targets() if self.loaded else []) if bool(self.items[i].get("confirmed")) != value]
        if not ids:
            self.status_var.set(f"Nothing to {'confirm' if value else 'unconfirm'} in the checked facts")
            return
        verb = "Confirm" if value else "Unconfirm"
        if not messagebox.askyesno(f"{verb} facts", f"{verb} {len(ids)} fact(s)?"):
            return
        self.run_bulk(f"{verb} fact", ids,
                      lambda i: fact_action(self.bee_binary, verb.lower(), i) and None,
                      lambda ok: self._confirmed(ok, value))

    def _confirmed(self, ok, value):
        for i in ok:
            if i in self.items:
                self.items[i]["confirmed"] = value
        self.populate()
        self.show_details()


class BeeManagerApp(tk.Tk):
    TABS = ("todos", "facts")

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        state = load_state()
        self.bee_binary = cfg.get("bee_binary", "bee")
        self.font_size = int(cfg.get("font_size", 12))
        self.title("Bee Todos & Facts")
        self.geometry(state.get("geometry") or cfg.get("window_size", "1000x700"))
        self.apply_style()

        self.tab_titles = {}
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, pady=(6, 0))
        self.todos_tab = TodosTab(self.notebook, self)
        self.facts_tab = FactsTab(self.notebook, self)
        for tab, title in ((self.todos_tab, "Suggested Todos"), (self.facts_tab, "Facts")):
            self.tab_titles[str(tab)] = title
            self.notebook.add(tab, text=title)
        self.notebook.select(self.todos_tab)
        self.notebook.bind("<<NotebookTabChanged>>", self.tab_changed)
        self.after(300, self.facts_tab.ensure_loaded)   # load facts in the background
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def apply_style(self):
        """Clam-based light theme; fonts sized from font_size, row height from real font metrics."""
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            tkfont.nametofont(name).configure(size=self.font_size)
        self.cell_font = tkfont.nametofont("TkDefaultFont")
        bold = tkfont.Font(font=self.cell_font)
        bold.configure(weight="bold")
        self.bold_font = bold
        self.configure(bg=BG)
        self.option_add("*Menu.activeBackground", SELECT)
        self.option_add("*Menu.activeForeground", TEXT)

        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(".", background=BG, foreground=TEXT, bordercolor=BORDER, focuscolor=BG)
        style.configure("Card.TFrame", background=BORDER)
        style.configure("Section.TLabel", foreground=MUTED, font=bold)
        style.configure("Status.TLabel", foreground=MUTED)
        style.configure("TButton", padding=(12, 4), background="#ffffff", bordercolor=BORDER,
                        lightcolor="#ffffff", darkcolor="#ffffff")
        style.map("TButton", background=[("disabled", BG), ("pressed", HEADING), ("active", "#eef1f4")],
                  lightcolor=[("active", "#eef1f4")], darkcolor=[("active", "#eef1f4")])
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff", bordercolor=ACCENT_DARK,
                        lightcolor=ACCENT, darkcolor=ACCENT, font=bold)
        style.map("Accent.TButton", background=[("disabled", "#9db8d6"), ("pressed", ACCENT_DARK),
                                                ("active", ACCENT_DARK)],
                  lightcolor=[("active", ACCENT_DARK)], darkcolor=[("active", ACCENT_DARK)],
                  foreground=[("disabled", "#eef3f9")])
        style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(10, 4, 10, 0))
        style.configure("TNotebook.Tab", padding=(18, 6), background=HEADING, bordercolor=BORDER,
                        lightcolor=HEADING)
        style.map("TNotebook.Tab", background=[("selected", BG)], lightcolor=[("selected", BG)],
                  font=[("selected", bold)], foreground=[("!selected", MUTED)])
        style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=TEXT,
                        font=self.cell_font, borderwidth=0,
                        rowheight=self.cell_font.metrics("linespace") + max(8, self.font_size // 2 * 2))
        style.map("Treeview", background=[("selected", SELECT)], foreground=[("selected", TEXT)])
        style.configure("Treeview.Heading", font=bold, background=HEADING, foreground=TEXT,
                        relief="flat", padding=(6, 6), bordercolor=BORDER, lightcolor=HEADING)
        style.map("Treeview.Heading", background=[("active", "#dde2e7")])
        style.configure("Thin.Horizontal.TProgressbar", thickness=4, background=ACCENT,
                        troughcolor=BG, bordercolor=BG, lightcolor=ACCENT, darkcolor=ACCENT)
        style.configure("TEntry", fieldbackground=SURFACE, padding=4)
        style.configure("TCombobox", fieldbackground=SURFACE, padding=4)
        style.map("TCombobox", fieldbackground=[("readonly", SURFACE)])

    def set_tab_title(self, tab, count):
        title = self.tab_titles.get(str(tab))
        if title:
            self.notebook.tab(tab, text=f"{title}  ({count})" if count else title)

    def tab_changed(self, _event=None):
        if self.notebook.select() == str(self.facts_tab):
            self.facts_tab.ensure_loaded()

    def on_close(self):
        state = {"geometry": self.geometry()}
        try:
            os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
            with open(STATE_FILE, "w") as fh:
                json.dump(state, fh)
        except OSError as exc:
            logit(f"Could not save window state: {exc}", "WARN")
        self.destroy()


def main():
    parser = argparse.ArgumentParser(description="GUI to manage Bee AI suggested todos and facts")
    parser.add_argument("--config", help="Path to config yml")
    parser.add_argument("--logfolder", help=f"Folder for logs; file is {SCRIPT_NAME}_YYMMDD.log "
                                            f"(default: {DEFAULT_LOG_FOLDER})")
    parser.add_argument("--verbose", action="store_true", help="Enable verbose output")
    parser.add_argument("--debug", action="store_true", help="Enable debug output")
    args = parser.parse_args()

    cfg_path = find_config(args.config)
    with open(cfg_path) as fh:
        cfg = yaml.safe_load(fh) or {}
    log = cfg.get("logging", {})
    _log_cfg["logfolder"] = args.logfolder or log.get("logfolder") or DEFAULT_LOG_FOLDER
    _log_cfg["verbose"] = args.verbose or bool(log.get("verbose", False))
    _log_cfg["debug"] = args.debug or bool(log.get("debug", False))

    logit(f"Starting {SCRIPT}")
    logit(f"config={cfg_path} logfolder={_log_cfg['logfolder']} verbose={_log_cfg['verbose']} "
          f"debug={_log_cfg['debug']} facts_page_size={cfg.get('facts_page_size', 100)} "
          f"facts_include_unconfirmed={cfg.get('facts_include_unconfirmed', True)}",
          "DEBUG") if (_log_cfg["verbose"] or _log_cfg["debug"]) else None
    try:
        BeeManagerApp(cfg).mainloop()
    except Exception as exc:
        logit(f"Fatal: {exc}", "ERROR")
        sys.exit(2)
    finally:
        logit(f"{SCRIPT} Completed\n\n")


if __name__ == "__main__":
    main()
