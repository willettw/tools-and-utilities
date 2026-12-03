#!/usr/bin/env python3
"""
meeting_notes.py - Save (and optionally email) notes from your weekly meetings, built from Bee conversations

PURPOSE:
    For each meeting defined in the yml (weekday + start time), finds the Bee AI conversation
    captured at that time in the local Bee knowledgebase (populated by sync_bee_ai.py) and writes
    a notes file, <YYYYMMDD>.md, into that meeting's output_dir (e.g. a folder in your knowledgebase).
    The notes use a fixed template: who was there (as far as Bee could identify), topics and what was
    discussed, takeaways and action items. A meeting that Bee split into several back-to-back
    conversations is merged into one set of notes. Notes are emailed only when the meeting's
    send_email is true (or --email is passed). Schedule several meetings by adding entries to
    `meeting:` and running the script per meeting from cron with --meeting NAME.
    An existing notes file is never overwritten unless --force (or the meeting's overwrite) is set.
    Use --list to see every conversation for the day, and --conversation to pick exact ones
    when the automatic time-window match is wrong.

    Matching: a conversation is the meeting when it starts near `start` (early_minutes /
    start_slack_minutes) and overlaps the scheduled start-end span; later conversations that
    start before `end` are merged in, so back-to-back meetings with the same people (e.g.
    Weekly Sr IT running into PR Core Systems) become one set of notes. Without --date, each
    meeting uses its most recent occurrence that has already ended, so one cron line can run
    every meeting several times a day; a note that already exists is skipped quietly.

    Archiving: after each run the meeting's output_dir keeps its newest `keep_recent` notes
    (default 5) at the top level and moves older ones into <output_dir>/<YYYY>/. A note's date
    comes from its file name, its "# ... - Weekday, Month D, YYYY" heading, or its year folder.
    --archive-only tidies the configured meetings' folders; --archive-dir tidies any folder.

    Pre-meeting briefs (--brief): run from cron shortly before meetings; for each meeting that
    starts brief.minutes_before (default 30) minutes from now (+/- brief.window_minutes, on its
    every_weeks cycle) it emails a brief built from the meeting's last brief.recent_notes notes
    and open Todoist tasks in brief.todoist_projects: a recap of last time, open action items
    (yours first) and suggested follow-ups. With summarizer: claude the Claude Code CLI writes
    it; otherwise (or if Claude fails) it is pulled straight from the notes. Each brief is sent
    once (brief.state_file); --force resends. --brief --meeting NAME [--date D] sends that
    meeting's brief now (next occurrence, or D); --dry-run prints it instead.
    Resolving items: the saved <YYYYMMDD>_Brief.md lists open items and follow-ups as Obsidian
    checkboxes. Tick one (- [x]) in any earlier brief and later briefs leave it out (text after
    the item, e.g. "- done 12/3", is passed along as context).

USAGE:
    python3 meeting_notes.py [OPTIONS]

EXAMPLES:
    python3 meeting_notes.py                        # every configured meeting, most recent occurrence
    python3 meeting_notes.py --meeting "Weekly Sr IT"
    python3 meeting_notes.py --date 2026-10-15
    python3 meeting_notes.py --date 2026-10-15 --list
    python3 meeting_notes.py --meeting "Weekly Sr IT" --date 2026-10-15 --conversation 11290808
    python3 meeting_notes.py --date 2026-10-15 --dry-run    # print, don't save or send
    python3 meeting_notes.py --date 2026-10-15 --email      # save, and email too
    python3 meeting_notes.py --sync --verbose
    python3 meeting_notes.py --debug
    python3 meeting_notes.py --config custom_meeting_notes.yml
    python3 meeting_notes.py --archive-only --dry-run
    python3 meeting_notes.py --brief                           # from cron: briefs for meetings starting in ~30 min
    python3 meeting_notes.py --brief --meeting "Weekly Sr IT" --dry-run
    python3 meeting_notes.py --archive-dir "/home/wwillett/knowledgebase/Work/Meeting Notes/Neil Call"

EXIT CODES:
    0 = Success (including "no conversation matched", which is logged as WARN)
    1 = Configuration error
    2 = Execution error (sync/send failure, conversation not found, etc.)

REQUIREMENTS:
    - PyYAML
    - Bee conversations synced to bee.knowledgebase_dir (sync_bee_ai.py, or use --sync with the Bee CLI)
    - Reachable SMTP relay (email block in the yml), for briefs and meetings that send email
    - Claude Code CLI (briefs with summarizer: claude); credvault + Todoist token (briefs with todoist_projects)

VERSION: 1.5.0
REVISION HISTORY:
    1.0.0 - Initial implementation (2026-10-22)
    1.1.0 - Multiple meetings, per-meeting output_dir, notes saved as markdown, email only on request (2026-10-22)
    1.2.0 - Per-meeting `end` and overlap-based matching (merges back-to-back meetings, ignores chatter
            just before the start); default run picks each meeting's latest finished occurrence and
            skips notes that already exist; archiving of all but the newest keep_recent notes into
            year folders (--archive-only, --archive-dir); logging standard: --logfile replaced by
            --logfolder, log is <logfolder>/<script>_YYMMDD.log (default /usr/local/logs) (2026-11-19)
    1.3.0 - --brief: email a pre-meeting brief (recap, open action items, follow-ups, related
            Todoist tasks) brief.minutes_before each meeting (2026-11-19)
    1.4.0 - Briefs are also saved as <YYYYMMDD>_Brief.md in the meeting's output_dir (brief.save);
            brief files are never read as notes and are archived separately from the notes (2026-11-25)
    1.5.0 - Saved briefs list open items and follow-ups as checkboxes; items ticked (- [x]) in
            earlier briefs are left out of later briefs (2026-12-03)
"""

import argparse
import fnmatch
import getpass
import html
import json
import shutil
import urllib.request
import re
import smtplib
import socket
import subprocess
import sys
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

SCRIPT_NAME = Path(__file__).stem
CONFIG_FILENAME = f"{SCRIPT_NAME}.yml"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

DEFAULT_LOGFOLDER = "/usr/local/logs"
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]

LOGFOLDER: Optional[str] = None
VERBOSE = False
DEBUG = False


class ConfigError(Exception):
    pass


class MeetingError(Exception):
    pass


# --------------------------------------------------------------------------
# Logging
# --------------------------------------------------------------------------
def log_path(logFolder: Optional[str] = None) -> Path:
    folder = Path(logFolder or LOGFOLDER or DEFAULT_LOGFOLDER).expanduser()
    return folder / f"{SCRIPT_NAME}_{datetime.now().strftime('%y%m%d')}.log"


def logit(msg: str, status: str = "INFO", logFolder: Optional[str] = None,
          debug: Optional[bool] = None, verbose: Optional[bool] = None,
          clearlog: bool = False) -> None:
    """Append '<YYYYMMDD:HHMMSS> <status> <msg>' to <logFolder>/<script>_YYMMDD.log; debug/verbose also echo to stdout."""
    debug = DEBUG if debug is None else debug
    verbose = VERBOSE if verbose is None else verbose
    status = (status or "INFO").upper()
    if debug:
        status = "DEBUG"
    elif verbose and status == "DEBUG":
        status = "INFO"
    line = f"{datetime.now().strftime('%Y%m%d:%H%M%S')} {status} {msg}"
    path = log_path(logFolder)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w" if clearlog else "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    if debug or verbose:
        print(line)


def exit_script(code: int) -> None:
    if code == 0:
        logit(f"{SCRIPT_NAME} Completed")
    else:
        logit(f"{SCRIPT_NAME} Exiting with errors (exit code {code})", "ERROR")
    with open(log_path(), "a", encoding="utf-8") as fh:
        fh.write("\n\n")
    sys.exit(code)


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
def find_config_path(cli_path: Optional[str]) -> Path:
    if cli_path:
        p = Path(cli_path).expanduser()
        if not p.is_file():
            raise ConfigError(f"Config file not found: {p}")
        return p
    candidates = [Path.cwd() / CONFIG_FILENAME, Path("/usr/local/etc") / CONFIG_FILENAME]
    for p in candidates:
        if p.is_file():
            return p
    raise ConfigError("Config file not found. Searched: " + ", ".join(str(c) for c in candidates))


def load_config(path: Path) -> Dict[str, Any]:
    try:
        cfg = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as ex:
        raise ConfigError(f"Cannot parse {path}: {ex}")
    for section in ("bee", "email"):
        cfg.setdefault(section, {})
        if not isinstance(cfg[section], dict):
            raise ConfigError(f"'{section}' must be a mapping in {path}")
    if not cfg["bee"].get("knowledgebase_dir"):
        raise ConfigError("bee.knowledgebase_dir is required")
    meetings = cfg.get("meeting") or {}
    if isinstance(meetings, dict):
        meetings = [meetings]
    if not meetings or not all(isinstance(m, dict) for m in meetings):
        raise ConfigError(f"'meeting' must be a mapping or a list of mappings in {path}")
    seen = set()
    for m in meetings:
        m.setdefault("weekday", "thursday")
        m.setdefault("start", "10:00")
        m.setdefault("name", f"{m['weekday']} {m['start']}")
        label = f"meeting '{m['name']}'"
        if str(m["weekday"]).lower() not in WEEKDAYS:
            raise ConfigError(f"{label}: weekday must be one of {WEEKDAYS}")
        try:
            st = datetime.strptime(str(m["start"]), "%H:%M")
        except ValueError:
            raise ConfigError(f"{label}: start must look like HH:MM")
        m.setdefault("end", (st + timedelta(hours=1)).strftime("%H:%M"))
        try:
            if datetime.strptime(str(m["end"]), "%H:%M") <= st:
                raise ConfigError(f"{label}: end must be after start")
        except ValueError:
            raise ConfigError(f"{label}: end must look like HH:MM")
        if not m.get("output_dir"):
            raise ConfigError(f"{label}: output_dir is required")
        m["every_weeks"] = int(m.get("every_weeks") or 1)
        if m["every_weeks"] > 1:
            try:
                anchor = m.get("anchor_date")
                m["anchor_date"] = anchor if isinstance(anchor, date) else datetime.strptime(str(anchor), "%Y-%m-%d").date()
            except ValueError:
                raise ConfigError(f"{label}: anchor_date (YYYY-MM-DD) is required when every_weeks > 1")
            if m["anchor_date"].weekday() != WEEKDAYS.index(str(m["weekday"]).lower()):
                raise ConfigError(f"{label}: anchor_date {m['anchor_date']} is not a {m['weekday']}")
        if m["name"] in seen:
            raise ConfigError(f"Duplicate meeting name '{m['name']}'")
        seen.add(m["name"])
    cfg["meeting"] = meetings
    return cfg


# --------------------------------------------------------------------------
# Bee conversation parsing
# --------------------------------------------------------------------------
def parse_iso(value: str) -> datetime:
    """Bee timestamps are UTC (...Z); return an aware datetime in local time."""
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone()


def sections(text: str) -> Dict[str, str]:
    """Split a conversation markdown file into {'## heading': body} (Transcriptions excluded)."""
    out: Dict[str, str] = {}
    current = None
    for line in text.splitlines():
        m = re.match(r"^## (.+?)\s*$", line)
        if m:
            current = m.group(1)
            out[current] = ""
        elif current:
            out[current] += line + "\n"
    return out


def bullets(body: str) -> List[str]:
    items = [re.sub(r"^\s*[-*]\s+", "", ln).strip() for ln in body.splitlines() if re.match(r"^\s*[-*]\s+", ln)]
    return [i for i in items if i and i != "(none)"]


def parse_conversation(path: Path) -> Optional[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    meta = dict(re.findall(r"^- (start_time|end_time|state): (\S+)", text, re.M))
    if "start_time" not in meta:
        return None
    secs = sections(text)
    summary = re.sub(r"^## Summary\s*", "", secs.get("Summary", "").strip()).strip()
    speakers: Dict[str, int] = {}
    for name in re.findall(r"^- ([^:\n]{1,40}): ", text.split("## Transcriptions", 1)[-1], re.M):
        speakers[name.strip()] = speakers.get(name.strip(), 0) + 1
    start = parse_iso(meta["start_time"])
    end = parse_iso(meta["end_time"]) if meta.get("end_time", "n/a").strip().lower() != "n/a" else start
    return {
        "id": path.stem,
        "path": path,
        "start": start,
        "end": end,
        "title": secs.get("Short Summary", "").strip() or f"Conversation {path.stem}",
        "summary": summary,
        "atmosphere": secs.get("Atmosphere", "").strip(),
        "takeaways": bullets(secs.get("Key Take aways", secs.get("Key Takeaways", ""))),
        "actions": bullets(secs.get("Action Items", "")),
        "speakers": speakers,
    }


def load_day(kb_dir: Path, day: date) -> List[Dict[str, Any]]:
    """Conversations that start on `day` in local time (Bee's folders are by UTC date, so check neighbours)."""
    convs: Dict[str, Dict[str, Any]] = {}
    for offset in (-1, 0, 1):
        folder = kb_dir / "conversations" / (day + timedelta(days=offset)).isoformat()
        if not folder.is_dir():
            continue
        for f in folder.glob("*.md"):
            c = parse_conversation(f)
            if c and c["start"].date() == day:
                convs[c["id"]] = c
    return sorted(convs.values(), key=lambda c: c["start"])


def at(day: date, hhmm: str) -> datetime:
    h, m = map(int, str(hhmm).split(":"))
    return datetime.combine(day, time(h, m)).astimezone()


def meeting_window(day: date, mcfg: Dict[str, Any]) -> tuple:
    """(earliest start, latest start, scheduled start, scheduled end), local, for matching conversations."""
    start, end = at(day, mcfg.get("start", "10:00")), at(day, mcfg["end"])
    return (start - timedelta(minutes=int(mcfg.get("early_minutes", 15))),
            start + timedelta(minutes=int(mcfg.get("start_slack_minutes", 20))), start, end)


def overlap_minutes(c: Dict[str, Any], start: datetime, end: datetime) -> float:
    return max(0.0, (min(c["end"], end) - max(c["start"], start)).total_seconds() / 60)


def select_meeting(convs: List[Dict[str, Any]], window: tuple, merge_gap_minutes: int = 3,
                   min_overlap_minutes: int = 10) -> List[Dict[str, Any]]:
    """The conversation(s) that make up the meeting.

    First: one starting inside [earliest, latest] that overlaps the scheduled span by
    min_overlap_minutes, or for at least half its own length (skips chatter just before the start).
    Then: each later conversation that starts within merge_gap_minutes of the previous one's end
    and at least 5 minutes before the scheduled end (Bee splits long meetings; a longer gap means
    the meeting is over).
    """
    lo, hi, start, end = window
    first = None
    for c in convs:
        dur = max((c["end"] - c["start"]).total_seconds() / 60, 1)
        ov = overlap_minutes(c, start, end)
        if lo <= c["start"] <= hi and (ov >= min_overlap_minutes or ov >= dur / 2):
            first = c
            break
    if not first:
        return []
    chosen, running_end = [first], first["end"]
    for c in convs:
        if c["start"] <= first["start"]:
            continue
        if c["start"] - running_end <= timedelta(minutes=merge_gap_minutes) and c["start"] <= end - timedelta(minutes=5):
            chosen.append(c)
            running_end = max(running_end, c["end"])
    return sorted(chosen, key=lambda c: c["start"])


# --------------------------------------------------------------------------
# Notes
# --------------------------------------------------------------------------
def attendees(convs: List[Dict[str, Any]], mcfg: Dict[str, Any]) -> Dict[str, Any]:
    """Names from transcript speaker labels and 'Name:' owners in action items; Bee often can't name others."""
    ignore = {s.lower() for s in mcfg.get("ignore_speakers", ["Unknown"])}
    me = str(mcfg.get("my_name", "")).lower()
    names: List[str] = []
    unknown = False
    for c in convs:
        found = list(c["speakers"])
        for a in c["actions"]:
            m = re.match(r"^([A-Z][\w' .-]*?):\s", a)
            if m:
                found += re.split(r"\s+and\s+|,\s*", m.group(1))
        for n in found:
            n = n.strip()
            if n.lower() == "unknown":
                unknown = True
            if not n or n.lower() in ignore or n.lower() == me or not n[0].isupper():
                continue
            if n not in names:
                names.append(n)
    return {"names": names, "unidentified": unknown or not names}


def build_notes(day: date, convs: List[Dict[str, Any]], mcfg: Dict[str, Any]) -> Dict[str, Any]:
    start, end = convs[0]["start"], max(c["end"] for c in convs)
    minutes = round((end - start).total_seconds() / 60)
    takeaways, actions = [], []
    for c in convs:
        takeaways += [t for t in c["takeaways"] if t not in takeaways]
        actions += [a for a in c["actions"] if a not in actions]
    me = str(mcfg.get("my_name", "")).lower()
    mine = [a for a in actions if me and re.match(rf"^[^:]*\b{re.escape(me)}\b[^:]*:", a, re.I)]
    return {
        "name": mcfg.get("name", "Meeting"),
        "day": day, "start": start, "end": end, "minutes": minutes, "convs": convs,
        "attendees": attendees(convs, mcfg), "takeaways": takeaways,
        "actions": actions, "my_actions": mine, "my_name": mcfg.get("my_name", "You"),
    }


def fmt_time(dt: datetime) -> str:
    return dt.strftime("%I:%M %p").lstrip("0")


def fmt_day(day: date) -> str:
    return day.strftime("%A, %B %d, %Y").replace(" 0", " ")


def render_text(n: Dict[str, Any]) -> str:
    L = [f"{n['name']} - {fmt_day(n['day'])}",
         f"Time: {fmt_time(n['start'])} - {fmt_time(n['end'])} ({n['minutes']} min)",
         f"Source: Bee conversation(s) {', '.join(c['id'] for c in n['convs'])}", "", "WHO WAS THERE"]
    a = n["attendees"]
    L.append(f"  - {n['my_name']} (you)")
    L += [f"  - {x}" for x in a["names"]]
    if a["unidentified"]:
        L.append("  - Other participants Bee could not identify")
    L += ["", "TOPICS DISCUSSED"]
    for i, c in enumerate(n["convs"], 1):
        L += [f"  {i}. {c['title']} ({fmt_time(c['start'])} - {fmt_time(c['end'])})"]
        L += [f"     {ln}" if ln else "" for ln in (c["summary"] or "(no summary available)").splitlines()]
        L.append("")
    L.append("TAKEAWAYS")
    L += [f"  - {t}" for t in n["takeaways"]] or ["  (none recorded)"]
    L += ["", "ACTION ITEMS"]
    L += [f"  - {t}" for t in n["actions"]] or ["  (none recorded)"]
    if n["my_actions"]:
        L += ["", f"ACTION ITEMS FOR YOU ({n['my_name']})"] + [f"  - {t}" for t in n["my_actions"]]
    return "\n".join(L) + "\n"


def render_html(n: Dict[str, Any]) -> str:
    e = html.escape

    def ul(items: List[str]) -> str:
        return "<ul>" + "".join(f"<li>{e(i)}</li>" for i in items) + "</ul>" if items else "<p><i>None recorded</i></p>"

    a = n["attendees"]
    people = [f"{n['my_name']} (you)"] + a["names"] + (["Other participants Bee could not identify"] if a["unidentified"] else [])
    topics = "".join(
        f"<h3>{i}. {e(c['title'])} <small>({fmt_time(c['start'])} - {fmt_time(c['end'])})</small></h3>"
        + "".join(f"<p>{e(p)}</p>" for p in re.split(r"\n\s*\n", c["summary"] or "(no summary available)") if p.strip())
        for i, c in enumerate(n["convs"], 1))
    mine = f"<h2>Action items for you ({e(str(n['my_name']))})</h2>{ul(n['my_actions'])}" if n["my_actions"] else ""
    return (
        "<html><body style=\"font-family:Arial,sans-serif;font-size:14px;max-width:760px\">"
        f"<h1>{e(n['name'])} - {e(fmt_day(n['day']))}</h1>"
        f"<p><b>Time:</b> {fmt_time(n['start'])} - {fmt_time(n['end'])} ({n['minutes']} min)<br>"
        f"<b>Source:</b> Bee conversation(s) {e(', '.join(c['id'] for c in n['convs']))}</p>"
        f"<h2>Who was there</h2>{ul(people)}<h2>Topics discussed</h2>{topics}"
        f"<h2>Takeaways</h2>{ul(n['takeaways'])}<h2>Action items</h2>{ul(n['actions'])}{mine}"
        "</body></html>")


def render_markdown(n: Dict[str, Any]) -> str:
    a = n["attendees"]
    L = [f"# {n['name']} - {fmt_day(n['day'])}", "",
         f"**Time:** {fmt_time(n['start'])} - {fmt_time(n['end'])} ({n['minutes']} min)  ",
         f"**Source:** Bee conversation(s) {', '.join(c['id'] for c in n['convs'])}", "",
         "## Who was there", "", f"- {n['my_name']} (you)"]
    L += [f"- {x}" for x in a["names"]]
    if a["unidentified"]:
        L.append("- Other participants Bee could not identify")
    L += ["", "## Topics discussed", ""]
    for i, c in enumerate(n["convs"], 1):
        L += [f"### {i}. {c['title']} ({fmt_time(c['start'])} - {fmt_time(c['end'])})", "",
              c["summary"] or "(no summary available)", ""]
    L += ["## Takeaways", ""] + ([f"- {t}" for t in n["takeaways"]] or ["_None recorded_"])
    L += ["", "## Action items", ""] + ([f"- {t}" for t in n["actions"]] or ["_None recorded_"])
    if n["my_actions"]:
        L += ["", f"## Action items for you ({n['my_name']})", ""] + [f"- {t}" for t in n["my_actions"]]
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------
# Actions
# --------------------------------------------------------------------------
def default_meeting_day(weekday: str, today: Optional[date] = None) -> date:
    today = today or date.today()
    return today - timedelta(days=(today.weekday() - WEEKDAYS.index(weekday.lower())) % 7)


def latest_finished_day(m: Dict[str, Any], now: Optional[datetime] = None) -> date:
    """Most recent on-cycle occurrence whose scheduled end (+ ready_after_minutes for Bee) has passed."""
    now = now or datetime.now().astimezone()
    day = default_meeting_day(str(m["weekday"]), now.date())
    ready = timedelta(minutes=int(m.get("ready_after_minutes", 30)))
    while not off_cycle_ok(m, day) or at(day, m["end"]) + ready > now:
        day -= timedelta(days=7)
    return day


# --------------------------------------------------------------------------
# Archiving
# --------------------------------------------------------------------------
BRIEF_SUFFIX = "_Brief"


def is_brief(path: Path) -> bool:
    """Pre-meeting brief files (<YYYYMMDD>_Brief.md) live beside the notes but aren't notes."""
    return path.stem.endswith(BRIEF_SUFFIX)


def note_date(path: Path) -> date:
    """Best guess at a note's meeting date: file name, then heading, then year folder, then mtime."""
    name = path.stem
    m = re.search(r"(20\d{2}|19\d{2})[ _.-]?(\d{1,2})[ _.-]?(\d{1,2})(?!\d)", name)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:600]
        m = re.search(r"(" + "|".join(MONTHS) + r")\s+(\d{1,2}),\s+(\d{4})", head, re.I)
        if m:
            return date(int(m.group(3)), MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
    except OSError:
        pass
    folder_year = int(path.parent.name) if re.fullmatch(r"\d{4}", path.parent.name) else None
    m = re.search(r"(?<!\d)(\d{1,2})_(\d{1,2})_(\d{2})(?!\d)", name)  # 2_17_14
    if m:
        try:
            return date(2000 + int(m.group(3)), int(m.group(1)), int(m.group(2)))
        except ValueError:
            pass
    mtime = date.fromtimestamp(path.stat().st_mtime)
    if folder_year:
        m = re.search(r"(" + "|".join(MONTHS) + r")\s+(\d{1,2})", name, re.I)
        if m:
            try:
                return date(folder_year, MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
            except ValueError:
                pass
        return mtime if mtime.year == folder_year else date(folder_year, 1, 1)
    return mtime


def archive_notes(folder: Path, keep: int = 5, exclude: Optional[List[str]] = None, dry_run: bool = False) -> int:
    """Keep the newest `keep` notes in `folder`, move the rest to <folder>/<YYYY>/. Returns files moved."""
    if not folder.is_dir():
        return 0
    exclude = exclude if exclude is not None else ["*Template*"]
    notes = [p for p in folder.glob("*.md")]
    notes += [p for d in folder.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}", d.name) for p in d.glob("*.md")]
    notes = [p for p in notes if not any(fnmatch.fnmatch(p.name, pat) for pat in exclude)]
    # Notes and briefs each keep their own newest `keep`, so briefs don't push notes out.
    ranked = [(i, p) for group in (False, True)
              for i, p in enumerate(sorted((p for p in notes if is_brief(p) == group),
                                           key=lambda p: (note_date(p), p.name), reverse=True))]
    moved = 0
    for i, p in ranked:
        dest_dir = folder if i < keep else folder / str(note_date(p).year)
        if p.parent == dest_dir:
            continue
        dest = dest_dir / p.name
        if dest.exists():
            logit(f"Archive: {dest} already exists; left {p} where it is", "WARN")
            continue
        logit(f"Archive: {'would move' if dry_run else 'moved'} {p.relative_to(folder)} -> {dest.relative_to(folder)}")
        if not dry_run:
            dest_dir.mkdir(parents=True, exist_ok=True)
            p.rename(dest)
        moved += 1
    if not dry_run:
        for d in folder.iterdir():
            if d.is_dir() and re.fullmatch(r"\d{4}", d.name) and not any(d.iterdir()):
                d.rmdir()
    return moved


def off_cycle_ok(m: Dict[str, Any], day: date) -> bool:
    """True if `day` falls on the meeting's every_weeks cycle counted from anchor_date."""
    if m["every_weeks"] <= 1:
        return True
    return (day - m["anchor_date"]).days % (7 * m["every_weeks"]) == 0


def run_sync(bcfg: Dict[str, Any]) -> None:
    cmd = [bcfg.get("binary", "bee"), "sync", "--output", str(Path(bcfg["knowledgebase_dir"]).expanduser()),
           "--only", "conversations", "--recent-days", str(int(bcfg.get("sync_recent_days", 3)))]
    logit(f"Running: {' '.join(cmd)}")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=int(bcfg.get("sync_timeout_seconds", 600)))
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise MeetingError(f"bee sync failed: {ex}")
    if r.returncode != 0:
        raise MeetingError(f"bee sync exited {r.returncode}: {(r.stderr or r.stdout).strip()[:300]}")


def send_email(ecfg: Dict[str, Any], subject: str, text: str, body_html: str) -> None:
    if not ecfg.get("to"):
        raise ConfigError("email.to is required (or pass --to)")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = ecfg.get("from") or f"{getpass.getuser()}@{socket.getfqdn()}"
    msg["To"] = ecfg["to"] if isinstance(ecfg["to"], str) else ", ".join(ecfg["to"])
    msg.set_content(text)
    msg.add_alternative(body_html, subtype="html")
    try:
        with smtplib.SMTP(ecfg.get("smtp_host", "smtp.iufh.local"), int(ecfg.get("smtp_port", 25)), timeout=30) as s:
            s.send_message(msg)
    except (OSError, smtplib.SMTPException) as ex:
        raise MeetingError(f"Send failed: {ex}")


def save_notes(mcfg: Dict[str, Any], day: date, text: str, force: bool = False) -> Optional[Path]:
    """Write <YYYYMMDD>.md to the meeting's output_dir; None (file untouched) if it exists and overwriting isn't allowed."""
    folder = Path(str(mcfg["output_dir"])).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day.strftime('%Y%m%d')}.md"
    if path.exists() and not (force or mcfg.get("overwrite", False)):
        return None
    path.write_text(text, encoding="utf-8")
    return path



# --------------------------------------------------------------------------
# Pre-meeting briefs
# --------------------------------------------------------------------------
def meeting_notes_before(mcfg: Dict[str, Any], day: date, count: int, exclude: List[str]) -> List[Dict[str, Any]]:
    """The `count` most recent notes dated before `day` (top level and year folders)."""
    folder = Path(str(mcfg["output_dir"])).expanduser()
    if not folder.is_dir():
        return []
    files = list(folder.glob("*.md")) + [p for d in folder.iterdir()
                                          if d.is_dir() and re.fullmatch(r"\d{4}", d.name) for p in d.glob("*.md")]
    files = [p for p in files if not is_brief(p) and not any(fnmatch.fnmatch(p.name, pat) for pat in exclude)]
    dated = sorted(((note_date(p), p) for p in files if note_date(p) < day), reverse=True)[:count]
    out = []
    for d, p in dated:
        text = p.read_text(encoding="utf-8", errors="replace")
        secs = sections(text)
        out.append({"date": d, "path": p, "text": text,
                    "takeaways": bullets(secs.get("Takeaways", "")),
                    "actions": bullets(secs.get("Action items", "")),
                    "topics": re.findall(r"^### \d+\. (.+?)(?: \(\d.*)?$", text, re.M)})
    return out


RESOLVED_RE = re.compile(r"^\s*[-*] \[[xX]\]\s+(.+?)\s*$", re.M)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def resolved_items(mcfg: Dict[str, Any], day: date) -> List[str]:
    """Items ticked (- [x]) in this meeting's briefs up to `day` (top level and year folders), oldest first."""
    folder = Path(str(mcfg["output_dir"])).expanduser()
    if not folder.is_dir():
        return []
    files = list(folder.glob(f"*{BRIEF_SUFFIX}.md")) + [
        p for d in folder.iterdir() if d.is_dir() and re.fullmatch(r"\d{4}", d.name)
        for p in d.glob(f"*{BRIEF_SUFFIX}.md")]
    out: List[str] = []
    for p in sorted(files, key=note_date):
        if note_date(p) > day:   # the brief being rebuilt (--force) counts too
            continue
        for m in RESOLVED_RE.finditer(p.read_text(encoding="utf-8", errors="replace")):
            item = re.sub(r"\s*\*{0,2}\[[^\]]*\]\*{0,2}", "", m.group(1))   # owner tag "**[Weston]**"
            item = re.sub(r"\s*\(\d{4}-\d{2}-\d{2}\)", "", item).replace("**", "").strip()
            if item and _norm(item) not in {_norm(x) for x in out}:
                out.append(item)
    return out


def todoist_tasks(bcfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Open tasks in the configured Todoist projects (empty list on any failure)."""
    projects = [str(x).lower() for x in (bcfg.get("todoist_projects") or [])]
    if not projects:
        return []
    try:
        sys.path.append("/usr/local/bin")
        from credvault import resolve_secrets
        token = resolve_secrets({"t": bcfg.get("todoist_token", "vault:todoist/api_token")})["t"]
        hdr = {"Authorization": f"Bearer {token}"}
        api = "https://api.todoist.com/api/v1"

        def get_all(path: str) -> List[Dict[str, Any]]:
            items, cursor = [], None
            while True:
                url = f"{api}/{path}?limit=200" + (f"&cursor={cursor}" if cursor else "")
                with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=30) as r:
                    page = json.load(r)
                items += page.get("results", [])
                cursor = page.get("next_cursor")
                if not cursor:
                    return items
        pids = {p["id"]: p["name"] for p in get_all("projects") if p["name"].lower() in projects}
        return [{"content": t["content"], "due": (t.get("due") or {}).get("date", ""), "project": pids[t["project_id"]]}
                for t in get_all("tasks") if t["project_id"] in pids]
    except Exception as ex:
        logit(f"Todoist tasks not loaded for the brief ({ex})", "WARN")
        return []


def claude_brief(mcfg: Dict[str, Any], day: date, notes: List[Dict[str, Any]], tasks: List[Dict[str, Any]],
                 bcfg: Dict[str, Any], resolved: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    cmd = bcfg.get("claude_command") or "claude"
    if not shutil.which(cmd):
        logit(f"brief summarizer: claude but '{cmd}' was not found; using the notes as-is", "WARN")
        return None
    me = mcfg.get("my_name", "Weston")
    payload = {
        "meeting": mcfg["name"], "date": day.isoformat(), "start": mcfg["start"],
        "previous_notes": [{"date": n["date"].isoformat(), "notes": n["text"][:7000]} for n in notes],
        "open_todoist_tasks": tasks[:150],
        "already_resolved": resolved or [],
    }
    prompt = (
        f"You are preparing {me}, an Epic/IT systems administrator, for a recurring meeting "
        f"('{mcfg['name']}') that starts in about 30 minutes. Using the previous meetings' notes and "
        f"{me}'s open Todoist tasks below, write a short pre-meeting brief. Only use facts from the input; "
        "do not invent status. already_resolved lists items (and any note added after them) that "
        f"{me} has marked done: never list those, or anything that is the same task in other words, as "
        "open items or follow-ups. Reply with ONLY a JSON object with these keys:\n"
        '  "recap": 2-4 sentences on what was discussed last time and where things stood;\n'
        '  "open_items": list of {"item": str, "owner": str or "", "from": "YYYY-MM-DD"} - action items from '
        "the notes that may still be open (most recent first, at most 12; " f"owner '{me}' for his own);\n"
        '  "follow_ups": list of short questions or topics worth raising this time (at most 6);\n'
        '  "related_tasks": list of Todoist task titles (copied exactly) relevant to this meeting (at most 8).\n\n'
        + json.dumps(payload, indent=1, default=str))
    args = [cmd, "-p", "--output-format", "text"]
    if bcfg.get("claude_model"):
        args += ["--model", str(bcfg["claude_model"])]
    try:
        res = subprocess.run(args, input=prompt, capture_output=True, text=True,
                             timeout=int(bcfg.get("claude_timeout_seconds", 300)))
        m = re.search(r"\{.*\}", res.stdout, re.S)
        if res.returncode != 0 or not m:
            raise ValueError(f"rc={res.returncode} {(res.stderr or res.stdout).strip()[:200]}")
        out = json.loads(m.group(0))
        return {"recap": str(out.get("recap", "")).strip(),
                "open_items": [i for i in out.get("open_items", []) if isinstance(i, dict) and i.get("item")],
                "follow_ups": [str(x) for x in out.get("follow_ups", []) if str(x).strip()],
                "related_tasks": [str(x) for x in out.get("related_tasks", []) if str(x).strip()]}
    except Exception as ex:
        logit(f"Claude brief failed ({ex}); using the notes as-is", "WARN")
        return None


def build_brief(mcfg: Dict[str, Any], day: date, cfg: Dict[str, Any]) -> Dict[str, Any]:
    bcfg = cfg.get("brief") or {}
    exclude = (cfg.get("archive") or {}).get("exclude", ["*Template*"])
    notes = meeting_notes_before(mcfg, day, int(bcfg.get("recent_notes", 3)), exclude)
    tasks = todoist_tasks(bcfg)
    resolved = resolved_items(mcfg, day)
    if resolved:
        logit(f"[{mcfg['name']}] {len(resolved)} item(s) marked resolved in earlier briefs")
    me = str(mcfg.get("my_name", "")).lower()
    brief = None
    if str(bcfg.get("summarizer", "claude")).lower() == "claude" and (notes or tasks):
        brief = claude_brief(mcfg, day, notes, tasks, bcfg, resolved)
    if brief is None:  # straight from the notes
        last = notes[0] if notes else None
        recap = ""
        if last:
            recap = ("Topics: " + "; ".join(last["topics"]) + ". ") if last["topics"] else ""
            recap += " ".join(last["takeaways"][:4]) if last["takeaways"] else "(see the notes for details)"
        items = []
        for n in notes:
            for a in n["actions"]:
                a = a.replace("**", "").strip()  # notes bold the owner ("**Weston:** ...")
                owner = a.split(":", 1)[0] if ":" in a[:40] else ""
                items.append({"item": a.split(":", 1)[1].strip() if owner else a, "owner": owner,
                              "from": n["date"].isoformat()})
        brief = {"recap": recap, "open_items": items, "follow_ups": [], "related_tasks": []}
    done = {_norm(x) for x in resolved}
    brief["open_items"] = [i for i in brief["open_items"] if _norm(str(i["item"])) not in done][:12]
    brief["follow_ups"] = [x for x in brief["follow_ups"] if _norm(x) not in done]
    mine = [i for i in brief["open_items"] if me and me in str(i.get("owner", "")).lower()]
    brief["open_items"] = mine + [i for i in brief["open_items"] if i not in mine]
    brief.update({"name": mcfg["name"], "day": day, "start": at(day, mcfg["start"]), "end": at(day, mcfg["end"]),
                  "notes": notes, "my_name": mcfg.get("my_name", "You"),
                  "summarized": bool(brief.get("follow_ups") or brief.get("related_tasks"))})
    return brief


def render_brief_text(b: Dict[str, Any]) -> str:
    L = [f"Pre-meeting brief: {b['name']}", f"{fmt_day(b['day'])}, {fmt_time(b['start'])} - {fmt_time(b['end'])}", ""]
    last = b["notes"][0]["date"] if b["notes"] else None
    L += [f"LAST TIME ({fmt_day(last)})" if last else "LAST TIME", "  " + (b["recap"] or "No previous notes found."), ""]
    L.append("OPEN ACTION ITEMS")
    L += [f"  - {i['item']}" + (f" [{i['owner']}]" if i.get("owner") else "") + (f" ({i['from']})" if i.get("from") else "")
          for i in b["open_items"]] or ["  (none recorded)"]
    if b["follow_ups"]:
        L += ["", "WORTH RAISING"] + [f"  - {x}" for x in b["follow_ups"]]
    if b["related_tasks"]:
        L += ["", "YOUR RELATED TODOIST TASKS"] + [f"  - {x}" for x in b["related_tasks"]]
    if b["notes"]:
        L += ["", "Based on notes from: " + ", ".join(n["date"].isoformat() for n in b["notes"])]
    return "\n".join(L) + "\n"


def render_brief_html(b: Dict[str, Any]) -> str:
    e = html.escape
    me = str(b["my_name"]).lower()

    def ul(items: List[str]) -> str:
        return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>" if items else "<p><i>None recorded</i></p>"

    last = b["notes"][0]["date"] if b["notes"] else None
    items = []
    for i in b["open_items"]:
        owner = str(i.get("owner", ""))
        tag = f" <b>[{e(owner)}]</b>" if owner and me in owner.lower() else (f" [{e(owner)}]" if owner else "")
        items.append(f"{e(str(i['item']))}{tag}" + (f" <span style=\"color:#777\">({e(str(i['from']))})</span>" if i.get("from") else ""))
    parts = [
        "<html><body style=\"font-family:Segoe UI,Arial,sans-serif;font-size:15px;color:#222;max-width:760px\">",
        f"<h2 style=\"margin-bottom:2px\">{e(b['name'])}</h2>",
        f"<p style=\"margin-top:0;color:#555\">{e(fmt_day(b['day']))}, {fmt_time(b['start'])} - {fmt_time(b['end'])}</p>",
        f"<h3>Last time{' (' + e(fmt_day(last)) + ')' if last else ''}</h3><p>{e(b['recap'] or 'No previous notes found.')}</p>",
        f"<h3>Open action items</h3>{ul(items)}",
    ]
    if b["follow_ups"]:
        parts.append(f"<h3>Worth raising</h3>{ul([e(x) for x in b['follow_ups']])}")
    if b["related_tasks"]:
        parts.append(f"<h3>Your related Todoist tasks</h3>{ul([e(x) for x in b['related_tasks']])}")
    if b["notes"]:
        parts.append("<p style=\"color:#777;font-size:12px\">Based on notes from "
                     + ", ".join(e(n["date"].isoformat()) for n in b["notes"]) + "</p>")
    return "".join(parts) + "</body></html>"


def render_brief_markdown(b: Dict[str, Any]) -> str:
    """Obsidian copy of the brief, in the same style as the saved notes."""
    me = str(b["my_name"]).lower()
    last = b["notes"][0]["date"] if b["notes"] else None
    L = [f"# {b['name']} - Brief for {b['day'].strftime('%A, %B %-d, %Y')}", "",
         f"**Time:** {fmt_time(b['start'])} - {fmt_time(b['end'])}  ",
         f"**Built:** {datetime.now().strftime('%Y-%m-%d %-I:%M %p')} "
         f"({'Claude' if b['summarized'] else 'from the notes'})", "",
         f"## Last time{' (' + fmt_day(last) + ')' if last else ''}", "", b["recap"] or "No previous notes found.", "",
         "## Open action items", ""]
    for i in b["open_items"]:
        owner = str(i.get("owner", ""))
        tag = (f" **[{owner}]**" if me and me in owner.lower() else f" [{owner}]") if owner else ""
        L.append(f"- [ ] {i['item']}{tag}" + (f" ({i['from']})" if i.get("from") else ""))
    if not b["open_items"]:
        L.append("_None recorded_")
    if b["follow_ups"]:
        L += ["", "## Worth raising", ""] + [f"- [ ] {x}" for x in b["follow_ups"]]
    if b["related_tasks"]:
        L += ["", "## Your related Todoist tasks", ""] + [f"- {x}" for x in b["related_tasks"]]
    if b["notes"]:
        L += ["", "Based on notes from: " + ", ".join(f"[[{n['path'].stem}]]" for n in b["notes"])]
    L += ["", "_Tick an item (- [x]) once it's resolved; later briefs leave it out._"]
    return "\n".join(L) + "\n"


def save_brief(mcfg: Dict[str, Any], day: date, text: str) -> Path:
    """Write <YYYYMMDD>_Brief.md to the meeting's output_dir (overwrites: --force rebuilds it)."""
    folder = Path(str(mcfg["output_dir"])).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{day.strftime('%Y%m%d')}{BRIEF_SUFFIX}.md"
    path.write_text(text, encoding="utf-8")
    return path


def next_occurrence(m: Dict[str, Any], today: Optional[date] = None) -> date:
    today = today or date.today()
    day = today + timedelta(days=(WEEKDAYS.index(str(m["weekday"]).lower()) - today.weekday()) % 7)
    while not off_cycle_ok(m, day):
        day += timedelta(days=7)
    return day


def run_briefs(cfg: Dict[str, Any], selected: List[Dict[str, Any]], args: argparse.Namespace,
               fixed_day: Optional[date], ecfg: Dict[str, Any]) -> int:
    """Send briefs for meetings starting ~minutes_before from now (or the named meetings). Returns an exit code."""
    bcfg = cfg.get("brief") or {}
    before = int(bcfg.get("minutes_before", 30))
    slack = timedelta(minutes=int(bcfg.get("window_minutes", 10)))
    state_file = Path(str(bcfg.get("state_file", "~/.config/meeting_notes/briefs_sent.json"))).expanduser()
    try:
        sent = json.loads(state_file.read_text()) if state_file.is_file() else {}
    except (OSError, ValueError):
        sent = {}
    now = datetime.now().astimezone()
    code = 0
    for m in selected:
        if m.get("brief", True) is False:
            continue
        if args.meeting or fixed_day:
            day = fixed_day or next_occurrence(m, now.date())
        else:
            day = now.date()
            due = at(day, m["start"]) - timedelta(minutes=before)
            if day.weekday() != WEEKDAYS.index(str(m["weekday"]).lower()) or not off_cycle_ok(m, day) \
                    or abs(now - due) > slack:
                continue
        key = f"{m['name']}|{day.isoformat()}"
        if key in sent and not (args.force or args.dry_run):
            logit(f"[{m['name']}] brief for {day} already sent {sent[key]}")
            continue
        b = build_brief(m, day, cfg)
        logit(f"[{m['name']}] brief for {day}: {len(b['notes'])} previous note(s), {len(b['open_items'])} open item(s), "
              f"{'Claude' if b['summarized'] else 'from notes'}")
        if args.dry_run:
            print(render_brief_text(b))
            continue
        if bcfg.get("save", True):
            try:
                logit(f"[{m['name']}] Saved brief to {save_brief(m, day, render_brief_markdown(b))}")
            except OSError as ex:
                logit(f"[{m['name']}] brief not saved: {ex}", "ERROR")
                code = 2
        mail = dict(ecfg)
        mail["to"] = args.to or bcfg.get("to") or m.get("to") or ecfg.get("to")
        subject = str(bcfg.get("subject") or "Brief: {name} - {date} {time}")
        try:
            send_email(mail, subject.format(name=m["name"], date=day.strftime("%a %m/%d"), time=fmt_time(b["start"])),
                       render_brief_text(b), render_brief_html(b))
        except (MeetingError, ConfigError) as ex:
            logit(f"[{m['name']}] brief not sent: {ex}", "ERROR")
            code = 2
            continue
        logit(f"[{m['name']}] Emailed brief for {day} to {mail['to']}")
        print(f"[{m['name']}] Emailed brief for {day} to {mail['to']}")
        sent[key] = now.strftime("%Y-%m-%d %H:%M")
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(dict(sorted(sent.items())[-200:]), indent=1))
    return code


def print_candidates(convs: List[Dict[str, Any]], window: tuple, gap: int, min_ov: int) -> None:
    print(f"Meeting must start between {fmt_time(window[0])} and {fmt_time(window[1])} "
          f"(scheduled {fmt_time(window[2])} - {fmt_time(window[3])})")
    if not convs:
        print("No conversations found for that date.")
    picked = {c["id"] for c in select_meeting(convs, window, gap, min_ov)}
    for c in convs:
        hit = "*" if c["id"] in picked else " "
        print(f"{hit} {c['id']}  {fmt_time(c['start']):>8} - {fmt_time(c['end']):<8} {c['title']}")
    print("(* = selected as the meeting; use --conversation ID to choose explicitly)")


def run_meeting(mcfg: Dict[str, Any], day: date, args: argparse.Namespace, kb: Path, ecfg: Dict[str, Any],
                explicit_day: bool = False) -> None:
    """Find the meeting's conversations for `day`, save the notes, and email them if requested."""
    name = mcfg["name"]
    window = meeting_window(day, mcfg)
    gap = int(mcfg.get("merge_gap_minutes", 3))
    min_ov = int(mcfg.get("min_overlap_minutes", 10))
    existing = Path(str(mcfg["output_dir"])).expanduser() / f"{day.strftime('%Y%m%d')}.md"
    already = existing.exists() or any(existing.parent.glob(f"[0-9][0-9][0-9][0-9]/{existing.name}"))
    if already and not (args.force or args.list or args.dry_run or mcfg.get("overwrite", False)):
        if explicit_day:
            logit(f"[{name}] notes for {day} already exist; not overwritten (use --force)", "WARN")
            print(f"[{name}] WARNING: notes for {day} already exist; not overwritten (use --force)")
        else:
            logit(f"[{name}] notes for {day} already saved")
        return
    convs = load_day(kb, day)
    logit(f"[{name}] {len(convs)} conversation(s) on {day}")

    if args.list:
        print(f"== {name} ({day})")
        print_candidates(convs, window, gap, min_ov)
        return

    if args.conversation:
        chosen = [c for c in convs if c["id"] in set(args.conversation)]
        missing = set(args.conversation) - {c["id"] for c in chosen}
        if missing:
            raise MeetingError(f"[{name}] Conversation(s) not found on {day}: {', '.join(sorted(missing))} (try --list)")
    else:
        chosen = select_meeting(convs, window, gap, min_ov)
    if not chosen:
        hint = "" if convs else f" No synced conversations for that date in {kb} (try --sync)."
        logit(f"[{name}] No conversation matched the meeting window on {day}.{hint} Nothing written.", "WARN")
        print(f"[{name}] No conversation matched the meeting window on {day}.{hint} Use --list to review.")
        return

    notes = build_notes(day, chosen, mcfg)
    logit(f"[{name}] Using conversation(s): {', '.join(c['id'] for c in chosen)}")
    markdown = render_markdown(notes)
    if args.dry_run:
        print(markdown)
        return

    path = save_notes(mcfg, day, markdown, args.force)
    if path is None:
        existing = Path(str(mcfg["output_dir"])).expanduser() / f"{day.strftime('%Y%m%d')}.md"
        logit(f"[{name}] {existing} already exists; not overwritten (use --force)", "WARN")
        print(f"[{name}] WARNING: {existing} already exists; not overwritten (use --force)")
    else:
        logit(f"[{name}] Saved notes to {path}")
        print(f"[{name}] Saved notes to {path}")

    if (args.email or bool(mcfg.get("send_email", False))) and not args.no_email:
        mail = dict(ecfg)
        mail["to"] = args.to or mcfg.get("to") or ecfg.get("to")
        subject = str(mcfg.get("subject") or ecfg.get("subject") or "{name} Notes - {date}")
        send_email(mail, subject.format(name=name, date=day.isoformat()), render_text(notes), render_html(notes))
        logit(f"[{name}] Emailed notes to {mail['to']}")
        print(f"[{name}] Emailed notes for {day} to {mail['to']}")


def main() -> None:
    global LOGFOLDER, VERBOSE, DEBUG
    p = argparse.ArgumentParser(description="Save (and optionally email) notes from your weekly meetings using Bee conversations")
    p.add_argument("--meeting", action="append", help="Only run the named meeting(s) from the yml; repeatable (default: all)")
    p.add_argument("--date", help="Meeting date YYYY-MM-DD (default: most recent configured weekday)")
    p.add_argument("--conversation", action="append", help="Use this Bee conversation ID instead of the time-window match; repeatable (one meeting only)")
    p.add_argument("--list", action="store_true", help="List the day's conversations and exit (nothing is written or sent)")
    p.add_argument("--sync", action="store_true", help="Run `bee sync` for recent conversations first")
    p.add_argument("--dry-run", action="store_true", help="Print the notes instead of saving or emailing them")
    p.add_argument("--email", action="store_true", help="Email the notes even if the meeting's send_email is false")
    p.add_argument("--no-email", action="store_true", help="Save the notes but don't email them even if send_email is true")
    p.add_argument("--force", action="store_true", help="Overwrite an existing notes file for that date")
    p.add_argument("--to", help="Override the email recipient(s)")
    p.add_argument("--config", help="Path to yml config")
    p.add_argument("--brief", action="store_true", help="Email pre-meeting briefs for meetings starting in ~brief.minutes_before minutes "
                                                          "(with --meeting/--date: that meeting's brief now)")
    p.add_argument("--archive-only", action="store_true", help="Only archive old notes in the selected meetings' folders")
    p.add_argument("--archive-dir", action="append", help="Archive this folder (keep newest notes, rest into year folders) and exit; repeatable")
    p.add_argument("--logfolder", default=None, help="Folder for logs; file is <script>_YYMMDD.log (default: /usr/local/logs)")
    p.add_argument("--verbose", action="store_true", help="Enable verbose output")
    p.add_argument("--debug", action="store_true", help="Enable debug output")
    args = p.parse_args()

    try:
        cfg_path = find_config_path(args.config)
        cfg = load_config(cfg_path)
    except ConfigError as ex:
        print(f"ERROR: {ex}", file=sys.stderr)
        sys.exit(1)

    lc = cfg.get("logging") or {}
    VERBOSE = args.verbose or bool(lc.get("verbose", False))
    DEBUG = args.debug or bool(lc.get("debug", False))
    LOGFOLDER = args.logfolder or lc.get("logfolder") or DEFAULT_LOGFOLDER
    logit(f"Starting {SCRIPT_NAME}", clearlog=bool(lc.get("clearlog", False)))

    bcfg, ecfg = cfg["bee"], dict(cfg["email"])
    exit_code = 0
    try:
        selected = cfg["meeting"]
        if args.meeting:
            unknown = set(args.meeting) - {m["name"] for m in selected}
            if unknown:
                raise ConfigError(f"Unknown meeting(s): {', '.join(sorted(unknown))}. "
                                  f"Configured: {', '.join(m['name'] for m in selected)}")
            selected = [m for m in selected if m["name"] in args.meeting]
        if args.conversation and len(selected) != 1:
            raise ConfigError("--conversation needs exactly one meeting; add --meeting NAME")
        fixed_day = None
        if args.date:
            try:
                fixed_day = date.fromisoformat(args.date)
            except ValueError:
                raise ConfigError(f"--date must be YYYY-MM-DD, got '{args.date}'")
        if VERBOSE or DEBUG:
            logit(f"Finalized parameters: config={cfg_path} meetings={[m['name'] for m in selected]} date={fixed_day} "
                  f"conversation={args.conversation} list={args.list} sync={args.sync} dry_run={args.dry_run} "
                  f"email={args.email} no_email={args.no_email} to={args.to} logfolder={LOGFOLDER} "
                  f"archive_only={args.archive_only} archive_dir={args.archive_dir} brief={args.brief}")

        acfg = cfg.get("archive") or {}
        def keep_for(m: Optional[Dict[str, Any]] = None) -> int:
            return int((m or {}).get("keep_recent", acfg.get("keep_recent", 5)))
        exclude = acfg.get("exclude", ["*Template*"])
        if args.archive_dir:
            for d in args.archive_dir:
                n = archive_notes(Path(d).expanduser(), keep_for(), exclude, args.dry_run)
                logit(f"Archive: {d}: {n} file(s) {'would be ' if args.dry_run else ''}moved")
            exit_script(0)
        if args.archive_only:
            for m in selected:
                n = archive_notes(Path(str(m["output_dir"])).expanduser(), keep_for(m), exclude, args.dry_run)
                logit(f"[{m['name']}] Archive: {n} file(s) {'would be ' if args.dry_run else ''}moved")
            exit_script(0)

        if args.brief:
            exit_script(run_briefs(cfg, selected, args, fixed_day, ecfg))

        if args.sync:
            run_sync(bcfg)
        kb = Path(bcfg["knowledgebase_dir"]).expanduser()
        for m in selected:
            day = fixed_day or latest_finished_day(m)
            if fixed_day and not args.meeting and len(cfg["meeting"]) > 1 and day.weekday() != WEEKDAYS.index(str(m["weekday"]).lower()):
                logit(f"[{m['name']}] skipped: {day} is not a {m['weekday']} (use --meeting to force)")
                continue
            if not args.meeting and not off_cycle_ok(m, day):
                logit(f"[{m['name']}] skipped: {day} is not in its every-{m['every_weeks']}-week cycle (use --meeting to force)")
                continue
            try:
                run_meeting(m, day, args, kb, ecfg, explicit_day=bool(fixed_day))
            except MeetingError as ex:
                logit(str(ex), "ERROR")
                print(f"ERROR: {ex}", file=sys.stderr)
                exit_code = 2
            if not (args.list or args.dry_run):
                n = archive_notes(Path(str(m["output_dir"])).expanduser(), keep_for(m), exclude)
                if n:
                    logit(f"[{m['name']}] Archive: moved {n} older note(s) into year folders")
    except ConfigError as ex:
        logit(str(ex), "ERROR")
        print(f"ERROR: {ex}", file=sys.stderr)
        exit_script(1)
    except MeetingError as ex:
        logit(str(ex), "ERROR")
        print(f"ERROR: {ex}", file=sys.stderr)
        exit_script(2)
    exit_script(exit_code)


if __name__ == "__main__":
    main()
