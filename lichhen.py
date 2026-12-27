#!/usr/bin/python3
"""Lịch hẹn: nhập lịch hẹn trên Linux, nhắc trên Linux và trên iPhone.

Cài đặt:         python3 lichhen.py install
Kết nối iPhone:  lichhen icloud        (ngắt: lichhen icloud --off)
Mở danh sách:    lichhen               (dùng phím vim, bấm ? để xem)
Mở ô thêm:       lichhen add           (gọi từ rofi thì tự mở terminal)
Thêm nhanh:      lichhen add "Họp nhóm" "15:30"
                 lichhen add "Khám răng" "28/12 9:00" --before 30
Lặp lại:         lichhen add "Học đàn" "19:00" --repeat "T2 T4 T6"
Nhiều lần một ngày: lichhen add "Uống thuốc" "8:00" --times "12:00 20:00" --repeat ngày
Kèm link:        lichhen add "Họp" "mai 9:00" --link https://example.com/anh
Đính kèm file:   lichhen attach 3 note.txt photo.jpg
Xem / xóa:       lichhen list          lichhen delete 3
Báo thức:        lichhen add "Ra sân bay" "4:30" --alarm
                 lichhen sound nhac.mp3       lichhen stop
Thử thông báo:   lichhen test
Gỡ cài đặt:      lichhen uninstall

Lịch hẹn được lưu vào Lịch iCloud nên iPhone tự báo khi đến giờ.
"""
import argparse
import base64
import calendar
import curses
import datetime as dt
import fcntl
import getpass
import itertools
import json
import locale
import logging
import math
import mimetypes
import os
import re
import secrets
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

HOME = Path.home()
DATA = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local/share") / "lichhen"
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")
DB = DATA / "lichhen.db"
FILES = DATA / "files"
SETTINGS = CONFIG / "lichhen/config.json"
AUTOSTART = CONFIG / "autostart/lichhen.desktop"
LAUNCHER = HOME / ".local/share/applications/lichhen.desktop"
INSTALLED = HOME / ".local/bin/lichhen"
I3_MARK = "# Lịch hẹn (lichhen)"

LATE = 120  # trễ quá số giây này thì ghi là "đã lỡ"
MAX_TEXT = 1000
MAX_LINKS = 4000
MAX_TIMES = 24  # số lần báo trong một ngày
MAX_FILES = 20  # giới hạn của iCloud cho mỗi sự kiện
MAX_FILE_BYTES = 19 * 1024 * 1024  # iCloud cho 20 MB, chừa chỗ cho phần còn lại
MAX_NOTE = 8000  # số ký tự của file text được chép vào ghi chú trên iPhone

log = logging.getLogger("lichhen")


# ---------------------------------------------------------------- cấu hình

def settings():
    try:
        return json.loads(SETTINGS.read_text())
    except FileNotFoundError:
        return {}


def save_settings(cfg):
    # File này có thể chứa mật khẩu ứng dụng nên chỉ chủ máy được đọc.
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(cfg, indent=2) + "\n")
    tmp.replace(SETTINGS)


# ---------------------------------------------------------------- dữ liệu

SCHEMA = """
CREATE TABLE IF NOT EXISTS appt (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    at INTEGER NOT NULL,
    before INTEGER NOT NULL DEFAULT 0,
    link TEXT NOT NULL DEFAULT '',  -- các link, cách nhau bằng dấu cách
    -- repeat là quy tắc lặp, viết như RRULE của iCalendar. times là các giờ báo thêm
    -- trong ngày, ví dụ "12:00 20:00". Khi có một trong hai, at là lần kế tiếp và
    -- start là lần đầu tiên.
    repeat TEXT NOT NULL DEFAULT '',
    times TEXT NOT NULL DEFAULT '',
    start INTEGER NOT NULL DEFAULT 0,
    alarm INTEGER NOT NULL DEFAULT 0  -- 1: chuông reo tới khi tắt
);
-- Mỗi lần nhắc trên Linux là một dòng.
CREATE TABLE IF NOT EXISTS alert (
    id TEXT PRIMARY KEY,
    appt_id INTEGER NOT NULL,
    text TEXT NOT NULL,
    at INTEGER NOT NULL,
    appt_at INTEGER NOT NULL,
    desktop_done INTEGER NOT NULL DEFAULT 0
);
-- Sự kiện trên Lịch iCloud. Cần đồng bộ khi rev khác synced. Mỗi giờ báo trong ngày
-- là một sự kiện riêng, parts là số sự kiện có thể đang nằm trên iCloud.
CREATE TABLE IF NOT EXISTS event (
    uid TEXT PRIMARY KEY,
    appt_id INTEGER NOT NULL UNIQUE,
    rev INTEGER NOT NULL DEFAULT 1,
    synced INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    parts INTEGER NOT NULL DEFAULT 1
);
-- File đính kèm. managed là dòng ATTACH do iCloud cấp sau khi nhận file,
-- refused là lý do iCloud không nhận. Gỡ xong một ngày mới xóa file để còn hoàn tác.
CREATE TABLE IF NOT EXISTS attachment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    appt_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    type TEXT NOT NULL,
    size INTEGER NOT NULL,
    managed TEXT,
    refused TEXT,
    removed_at INTEGER,
    removed_with_appt INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS status (key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self):
        DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(DB, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        # Bản cũ đánh dấu lời nhắc đã hủy thay vì xóa hẳn.
        columns = [c["name"] for c in self.db.execute("PRAGMA table_info(alert)")]
        if "cancelled" in columns:
            with self.db:
                self.db.execute("DELETE FROM alert WHERE cancelled=1")
        for table, name, kind in (("appt", "link", "TEXT NOT NULL DEFAULT ''"),
                                  ("appt", "repeat", "TEXT NOT NULL DEFAULT ''"),
                                  ("appt", "times", "TEXT NOT NULL DEFAULT ''"),
                                  ("appt", "start", "INTEGER NOT NULL DEFAULT 0"),
                                  ("appt", "alarm", "INTEGER NOT NULL DEFAULT 0"),
                                  ("event", "parts", "INTEGER NOT NULL DEFAULT 1")):
            if name in [c["name"] for c in self.db.execute(f"PRAGMA table_info({table})")]:
                continue
            try:
                self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e):  # tiến trình khác vừa thêm xong
                    raise

    def close(self):
        self.db.close()

    def appointments(self):
        return self.db.execute(
            "SELECT *, (SELECT count(*) FROM attachment WHERE appt_id=appt.id "
            "AND removed_at IS NULL) AS files FROM appt ORDER BY at").fetchall()

    def is_synced(self, appt_id):
        return self.db.execute("SELECT 1 FROM event WHERE appt_id=? AND rev=synced",
                               (appt_id,)).fetchone() is not None

    # ---- file đính kèm

    def attachments(self, appt_id):
        return self.db.execute("SELECT * FROM attachment WHERE appt_id=? AND removed_at IS NULL "
                               "ORDER BY id", (appt_id,)).fetchall()

    def attach(self, appt_id, path):
        """Chép file vào kho riêng rồi gắn với lịch hẹn."""
        source = find_file(path)
        size = source.stat().st_size
        others = self.attachments(appt_id)
        if len(others) >= MAX_FILES:
            raise ValueError(f"mỗi lịch hẹn chỉ được {MAX_FILES} file")
        if size + sum(f["size"] for f in others) > MAX_FILE_BYTES:
            raise ValueError("các file của một lịch hẹn không được quá 19 MB")
        # iCloud không nhận các ký tự này trong tên file.
        name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]', "_", source.name)
        folder = FILES / secrets.token_hex(8)
        folder.mkdir(parents=True, mode=0o700)
        shutil.copyfile(source, folder / name)
        kind = mimetypes.guess_type(name)[0] or ""
        if not kind.startswith("image/") and read_text(source, 65536) is not None:
            kind = "text/plain"
        with self.db:
            new_id = self.db.execute(
                "INSERT INTO attachment (appt_id, name, path, type, size) VALUES (?,?,?,?,?)",
                (appt_id, name, f"{folder.name}/{name}", kind or "application/octet-stream",
                 size)).lastrowid
            self._touch_event(appt_id)
        return new_id

    def detach(self, attachment_id, undo=False):
        with self.db:
            self.db.execute("UPDATE attachment SET removed_at=?, managed=NULL, refused=NULL "
                            "WHERE id=?", (None if undo else int(time.time()), attachment_id))
            row = self.db.execute("SELECT appt.id FROM attachment JOIN appt ON appt.id=appt_id "
                                  "WHERE attachment.id=?", (attachment_id,)).fetchone()
            if row:
                self._touch_event(row["id"])

    def purge_files(self):
        """Xóa hẳn các file đã gỡ hơn một ngày."""
        for f in self.db.execute("SELECT * FROM attachment WHERE removed_at<?",
                                 (time.time() - 86400,)).fetchall():
            (FILES / f["path"]).unlink(missing_ok=True)
            try:
                (FILES / f["path"]).parent.rmdir()
            except OSError:
                pass
            with self.db:
                self.db.execute("DELETE FROM attachment WHERE id=?", (f["id"],))

    def save(self, text, at, before=0, appt_id=None, restore_id=None, link=None,
             repeat=None, times=None, start=None, alarm=None):
        """Thêm lịch hẹn, hoặc sửa nếu có appt_id. restore_id: thêm lại với số cũ.

        at là giờ đầu tiên trong ngày. Khi sửa mà không đưa link, repeat, times hoặc
        alarm thì giữ giá trị cũ.
        """
        now = time.time()
        with self.db:
            old = self.db.execute("SELECT * FROM appt WHERE id=?", (appt_id,)).fetchone()
            if link is None:
                link = old["link"] if old else ""
            if repeat is None:
                repeat = old["repeat"] if old else ""
            if times is None:
                times = old["times"] if old else ""
            if alarm is None:
                alarm = old["alarm"] if old else 0
            if start is None:
                same = old and (base_time(old), old["repeat"]) == (at, repeat)
                start = old["start"] if same and old["start"] else at
            if (repeat or times) and at <= now:
                last, following = around(at, repeat, times, now)
                at = following or last
            if appt_id is None:
                appt_id = self.db.execute(
                    "INSERT INTO appt (id, text, at, before, link, repeat, times, start, "
                    "alarm) VALUES (?,?,?,?,?,?,?,?,?)",
                    (restore_id, text, at, before, link, repeat, times, start, alarm)).lastrowid
                self.db.execute("UPDATE attachment SET removed_at=NULL, removed_with_appt=0 "
                                "WHERE appt_id=? AND removed_with_appt=1", (appt_id,))
            else:
                self.db.execute("UPDATE appt SET text=?, at=?, before=?, link=?, repeat=?, "
                                "times=?, start=?, alarm=? WHERE id=?",
                                (text, at, before, link, repeat, times, start, alarm,
                                 appt_id))
                self._delete_alerts(appt_id)
            # Không nhắc lại lịch đã qua khi chỉ sửa nội dung hoặc hoàn tác.
            alerts = {at} if at > now - LATE else set()
            if at - before * 60 > now and early_reminder(at, start, times, before):
                alerts.add(at - before * 60)
            self._add_alerts(appt_id, text, at, alerts)
            self._touch_event(appt_id)
        return appt_id

    def _add_alerts(self, appt_id, text, at, alerts):
        for t in alerts:
            self.db.execute(
                "INSERT INTO alert (id, appt_id, text, at, appt_at) VALUES (?,?,?,?,?)",
                ("h" + secrets.token_hex(8), appt_id, text, t, at))

    def advance_repeats(self, now):
        """Chuyển các lịch lặp vừa đến giờ sang lần kế tiếp."""
        for r in self.db.execute("SELECT * FROM appt WHERE (repeat!='' OR times!='') "
                                 "AND at<=?", (now,)).fetchall():
            last, following = around(base_time(r), r["repeat"], r["times"], now)
            at = following or last
            if at == r["at"]:
                continue  # đã hết các lần lặp
            with self.db:
                # Bỏ qua nếu lịch hẹn vừa bị sửa ở cửa sổ khác.
                if not self.db.execute("UPDATE appt SET at=? WHERE id=? AND at=? "
                                       "AND repeat=? AND times=?",
                                       (at, r["id"], r["at"], r["repeat"], r["times"])).rowcount:
                    continue
                if last > r["at"]:  # máy đã tắt qua nhiều lần: chỉ báo lần gần nhất
                    self._delete_alerts(r["id"])
                    self._add_alerts(r["id"], r["text"], last, {last})
                if following:
                    alerts = {at}
                    if (at - r["before"] * 60 > now - LATE
                            and early_reminder(at, r["start"], r["times"], r["before"])):
                        alerts.add(at - r["before"] * 60)
                    self._add_alerts(r["id"], r["text"], at, alerts)

    def toggle_alarm(self, appt_id):
        with self.db:
            self.db.execute("UPDATE appt SET alarm=1-alarm WHERE id=?", (appt_id,))

    def _touch_event(self, appt_id):
        self.db.execute(
            "INSERT INTO event (uid, appt_id) VALUES (?,?) "
            "ON CONFLICT (appt_id) DO UPDATE SET rev=rev+1, deleted=0",
            ("lichhen-" + secrets.token_hex(12), appt_id))

    def queue_all_events(self):
        """Đưa mọi lịch hẹn sắp tới vào hàng chờ đồng bộ lên iCloud."""
        with self.db:
            for r in self.appointments():
                if r["at"] > time.time():
                    self.db.execute("UPDATE attachment SET managed=NULL, refused=NULL "
                                    "WHERE appt_id=?", (r["id"],))
                    self._touch_event(r["id"])

    def delete(self, appt_id):
        with self.db:
            self._delete_alerts(appt_id)
            self.db.execute("UPDATE event SET deleted=1 WHERE appt_id=?", (appt_id,))
            self.db.execute("UPDATE attachment SET removed_at=?, removed_with_appt=1, "
                            "managed=NULL, refused=NULL WHERE appt_id=? AND removed_at IS NULL",
                            (int(time.time()), appt_id))
            return self.db.execute("DELETE FROM appt WHERE id=?", (appt_id,)).rowcount

    def _delete_alerts(self, appt_id):
        self.db.execute("DELETE FROM alert WHERE appt_id=?", (appt_id,))

    def set_status(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO status VALUES (?,?)", (key, value))

    def get_status(self, key):
        row = self.db.execute("SELECT value FROM status WHERE key=?", (key,)).fetchone()
        return row[0] if row else ""


# ---------------------------------------------------------------- thời gian

CLOCK = r"(\d{1,2})(?:[:hg](\d{2})?|(\d{2}))"  # 15:30, 15h30, 15h hoặc 1530


def parse_time(s, now=None):
    """'15:30', '1530', '28/12 9:00', '28/12/2026 9h', 'mai 8:00', '+30' (phút)."""
    now = now or dt.datetime.now()
    s = s.strip().lower()
    m = re.fullmatch(r"\+\s*(\d{1,6})\s*(p|phút|h|giờ)?", s)
    if m:
        unit = 3600 if m[2] in ("h", "giờ") else 60
        return int(now.timestamp()) + int(m[1]) * unit

    m = re.fullmatch(r"(?:(.+?)\s+)?" + CLOCK, s)
    if not m:
        raise ValueError("Giờ hẹn chưa đúng. Ví dụ: 15:30, 28/12 9:00, mai 8:00, +30")
    day_s, hour, minute = m[1], int(m[2]), int(m[3] or m[4] or 0)
    if hour > 23 or minute > 59:
        raise ValueError("Giờ phải từ 0:00 đến 23:59")
    clock = dt.time(hour, minute)

    today = now.date()
    roll = None  # cách dời tới lần kế tiếp nếu giờ đã qua
    if day_s is None:
        day, roll = today, "day"
    elif day_s in ("nay", "hôm nay"):
        day = today
    elif day_s in ("mai", "ngày mai"):
        day = today + dt.timedelta(days=1)
    else:
        d = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{4}))?", day_s)
        if not d:
            raise ValueError("Ngày chưa đúng. Ví dụ: 28/12 hoặc 28/12/2026")
        try:
            day = dt.date(int(d[3] or today.year), int(d[2]), int(d[1]))
        except ValueError:
            raise ValueError(f"Không có ngày {day_s}") from None
        if not d[3]:
            roll = "year"

    when = dt.datetime.combine(day, clock)
    if when <= now and roll == "day":
        when += dt.timedelta(days=1)
    elif when.date() < today and roll == "year":
        try:
            when = when.replace(year=when.year + 1)
        except ValueError:
            raise ValueError("Hãy ghi rõ năm cho ngày 29/2") from None
    if when <= now:
        raise ValueError("Giờ hẹn này đã qua")
    return int(when.timestamp())


DAY_CODES = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
DAY_NAMES = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")
UNITS = {"ngay": ("DAILY", "ngày"), "tuan": ("WEEKLY", "tuần"),
         "thang": ("MONTHLY", "tháng"), "nam": ("YEARLY", "năm")}
REPEAT_HELP = "Lặp lại chưa đúng. Ví dụ: ngày, tuần, 2 tuần, T2 T4 T6, tháng, năm"


def rule_parts(rule):
    return dict(part.split("=") for part in rule.split(";"))


def plain(s):
    """Chữ thường không dấu, để người dùng không cần gõ dấu."""
    s = unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).split())


def parse_times(s, at):
    """Các giờ báo thêm trong ngày: '12:00 20:00', hoặc '3 +15' (3 lần nữa, cách 15 phút)."""
    s, first = plain(s), dt.datetime.fromtimestamp(at).replace(second=0)
    if not s:
        return ""
    found = []
    m = re.fullmatch(r"(?:them )?(\d{1,2}) ?(?:\+|lan(?: nua)?,? (?:cach|moi)(?: nhau)? ) ?"
                     r"(?:(\d{1,2}) ?(?:h|gio) ?)?(?:(\d{1,3}) ?(?:p|phut|')?)?", s)
    if m and (m[2] or m[3]):
        gap = dt.timedelta(hours=int(m[2] or 0), minutes=int(m[3] or 0))
        found = [first + gap * i for i in range(1, int(m[1]) + 1)]
    else:
        for word in s.replace(",", " ").split():
            m = re.fullmatch(CLOCK, word)
            if not m or int(m[1]) > 23 or int(m[2] or m[3] or 0) > 59:
                raise ValueError("Giờ báo thêm chưa đúng. Ví dụ: 12:00 20:00, "
                                 "hoặc 3 +15 (3 lần nữa, cách 15 phút)")
            found.append(first.replace(hour=int(m[1]), minute=int(m[2] or m[3] or 0)))
    if any(t <= first for t in found):
        raise ValueError(f"Giờ báo thêm phải sau giờ hẹn đầu tiên ({first:%H:%M})")
    if any(t.date() != first.date() for t in found):
        raise ValueError("Các lần báo thêm phải nằm trong cùng một ngày")
    clocks = sorted({f"{t:%H:%M}" for t in found})
    if len(clocks) >= MAX_TIMES:
        raise ValueError(f"Mỗi ngày chỉ báo được tối đa {MAX_TIMES} lần")
    return " ".join(clocks)


def day_times(at, times):
    """Mọi lần báo trong ngày của at, at là lần đầu tiên."""
    first = dt.datetime.fromtimestamp(at)
    return [at] + [int(first.replace(hour=int(clock[:2]), minute=int(clock[3:]), second=0)
                       .timestamp()) for clock in times.split()]


def early_reminder(at, start, times, before):
    """Lần báo này có nhắc trước không. Các lần quá sát nhau thì chỉ lần đầu có."""
    if not before or not times:
        return bool(before)
    clocks = [f"{dt.datetime.fromtimestamp(start):%H:%M}", *times.split()]
    i = clocks.index(f"{dt.datetime.fromtimestamp(at):%H:%M}")
    minutes = [int(c[:2]) * 60 + int(c[3:]) for c in clocks]
    return i == 0 or minutes[i] - minutes[i - 1] > before


def base_time(appt):
    """Lần báo đầu tiên trong ngày của lần kế tiếp."""
    if not appt["times"]:
        return appt["at"]
    day = dt.datetime.fromtimestamp(appt["at"]).date()
    clock = dt.datetime.fromtimestamp(appt["start"]).time()
    return int(dt.datetime.combine(day, clock).timestamp())


def parse_repeat(s):
    """'tuần', '2 tuần', 'T2 T4 T6', 'tháng đến 30/6' thành quy tắc lặp."""
    s = plain(s)
    if not s:
        return ""
    s, _, end = s.partition(" den ")
    s = re.sub(r"^(lap lai )?(hang|moi) ", "", s)
    s = re.sub(r"\bthu (?=[2-7])", "t", s).replace("chu nhat", "cn")
    m = re.fullmatch(r"(?:(?:([1-9]\d?) ?)?(ngay|tuan|thang|nam)\b)?,? ?(.*)", s)
    if not m or not (m[2] or m[3]):
        raise ValueError(REPEAT_HELP)
    unit, rest = m[2] or "tuan", m[3]
    rule = [f"FREQ={UNITS[unit][0]}"]
    if m[1] and m[1] != "1":
        rule.append(f"INTERVAL={m[1]}")
    if unit == "thang" and rest == "ngay cuoi":
        rule.append("BYMONTHDAY=-1")
    elif rest:
        days = set()
        names = [name.lower() for name in DAY_NAMES]
        for word in re.sub(r" ?- ?", "-", rest).replace(",", " ").split():
            first, _, last = word.partition("-")
            if unit != "tuan" or first not in names or (last or first) not in names:
                raise ValueError(REPEAT_HELP)
            first, last = names.index(first), names.index(last or first)
            if last < first:
                raise ValueError(REPEAT_HELP)
            days.update(range(first, last + 1))
        rule.append("BYDAY=" + ",".join(DAY_CODES[d] for d in sorted(days)))
    if end:
        d = re.fullmatch(r"(?:ngay )?(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{4}))?", end)
        if not d:
            raise ValueError("Ngày kết thúc chưa đúng. Ví dụ: tuần đến 30/6/2027")
        today = dt.date.today()
        try:
            day = dt.date(int(d[3] or today.year), int(d[2]), int(d[1]))
            if not d[3] and day < today:
                day = day.replace(year=day.year + 1)
        except ValueError:
            raise ValueError(f"Không có ngày {end}") from None
        rule.append(f"UNTIL={day:%Y%m%d}")
    return ";".join(rule)


def repeat_text(rule):
    """Viết quy tắc lặp bằng tiếng Việt, theo cách mà parse_repeat đọc lại được."""
    if not rule:
        return ""
    parts = rule_parts(rule)
    unit = next(name for freq, name in UNITS.values() if freq == parts["FREQ"])
    n = parts.get("INTERVAL")
    days = " ".join(DAY_NAMES[DAY_CODES.index(d)] for d in parts.get("BYDAY", "").split(",") if d)
    text = days if days and not n else " ".join(
        filter(None, [f"mỗi {n} {unit}" if n else f"hằng {unit}", days]))
    if "BYMONTHDAY" in parts:
        text += " ngày cuối"
    if "UNTIL" in parts:
        text += f" đến {dt.datetime.strptime(parts['UNTIL'], '%Y%m%d'):%d/%m/%Y}"
    return text


def occurrences(at, rule, times=""):
    """Lần lượt trả về các lần báo. at phải là lần đầu trong một ngày của chuỗi."""
    for day in occurrence_days(at, rule):
        yield from day_times(day, times)


def occurrence_days(at, rule):
    if not rule:
        yield at
        return
    parts, first = rule_parts(rule), dt.datetime.fromtimestamp(at)
    step, freq = int(parts.get("INTERVAL", 1)), parts["FREQ"]
    until = parts.get("UNTIL", "21991231")
    codes = parts.get("BYDAY")
    days = [DAY_CODES.index(d) for d in codes.split(",")] if codes else [first.weekday()]
    monday = first - dt.timedelta(days=first.weekday())
    for i in itertools.count(0, step):
        if freq == "DAILY":
            found = [first + dt.timedelta(days=i)]
        elif freq == "WEEKLY":
            found = [monday + dt.timedelta(days=i * 7 + d) for d in days]
        else:
            months = first.month - 1 + (i if freq == "MONTHLY" else i * 12)
            year, month = first.year + months // 12, months % 12 + 1
            last = calendar.monthrange(year, month)[1]
            day = last if "BYMONTHDAY" in parts else first.day
            if day > last:  # như lịch iPhone: bỏ qua tháng không có ngày này
                continue
            found = [first.replace(year=year, month=month, day=day)]
        for when in found:
            if f"{when:%Y%m%d}" > until:
                return
            if when >= first:
                yield int(when.timestamp())


def around(at, rule, times, now):
    """Trả về (lần gần nhất đã qua, lần kế tiếp hoặc None)."""
    last = at
    for t in occurrences(at, rule, times):
        if t > now:
            return last, t
        last = t
    return last, None


def first_time(at, rule):
    """Dời at tới ngày đầu tiên khớp với quy tắc lặp, trả về (at, quy tắc)."""
    if not rule:
        return at, rule
    parts, when = rule_parts(rule), dt.datetime.fromtimestamp(at)
    if "BYDAY" in parts:
        while DAY_CODES[when.weekday()] not in parts["BYDAY"].split(","):
            when += dt.timedelta(days=1)
    elif parts["FREQ"] == "MONTHLY":
        if when.day == 31 and "BYMONTHDAY" not in parts:
            rule = rule.replace("FREQ=MONTHLY", "FREQ=MONTHLY;BYMONTHDAY=-1")
        elif "BYMONTHDAY" in parts:
            when = when.replace(day=calendar.monthrange(when.year, when.month)[1])
    at = int(when.timestamp())
    if next(occurrences(at, rule), None) is None:
        raise ValueError("Ngày kết thúc phải sau lần hẹn đầu tiên")
    return at, rule


def check_before(at, rule, times, before):
    days = [day_times(day, times) for day in itertools.islice(occurrence_days(at, rule), 8)]
    if any(b[0] - a[-1] < before * 60 for a, b in zip(days, days[1:])):
        raise ValueError("Nhắc trước không được dài hơn khoảng cách giữa hai ngày hẹn")


def fmt(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%d/%m/%Y %H:%M")


def find_file(path):
    """Tìm file theo đường dẫn người dùng gõ, dán hoặc kéo thả vào terminal."""
    path = str(path).strip()
    choices = [path]
    if path.startswith("file://"):
        choices.append(urllib.parse.unquote(path[7:]))
    try:
        choices += shlex.split(path)[:1]
    except ValueError:
        pass
    for choice in choices:
        found = Path(os.path.expanduser(choice))
        if found.is_file():
            return found
    raise ValueError(f"không có file {path}")


def read_text(path, limit):
    """Đọc phần đầu của file text, None nếu không phải text."""
    with open(path, "rb") as f:
        data = f.read(limit)
    if b"\0" in data:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        if e.start < len(data) - 3 or len(data) < limit:  # không chỉ là ký tự bị cắt đôi
            return None
        text = data[:e.start].decode("utf-8-sig")
    text = text.replace("\r\n", "\n").expandtabs(4)
    return "".join(c for c in text if c == "\n" or c.isprintable())


def clean_links(s):
    """Kiểm tra các link cách nhau bằng dấu cách, thêm https:// nếu thiếu."""
    links = []
    for link in s.split():
        if re.match(r"[\w-]+(\.[\w-]+)+([/:?#]|$)", link):
            link = "https://" + link
        parts = urllib.parse.urlsplit(link)
        if parts.scheme not in ("http", "https") or not parts.netloc or not link.isprintable():
            raise ValueError(f"Link chưa đúng: {link}. Ví dụ: https://example.com/anh")
        links.append(link)
    if sum(map(len, links)) > MAX_LINKS:
        raise ValueError(f"Link dài quá {MAX_LINKS} ký tự")
    return " ".join(links)


def clean_text(s):
    s = s.strip()
    if not s:
        raise ValueError("Bạn chưa nhập nội dung lịch hẹn")
    if len(s) > MAX_TEXT:
        raise ValueError(f"Nội dung dài quá {MAX_TEXT} ký tự")
    return s


def alert_title(alert, now):
    clock = dt.datetime.fromtimestamp(alert["appt_at"]).strftime("%H:%M")
    if now > alert["appt_at"] + LATE:
        return f"Đã lỡ lịch hẹn lúc {fmt(alert['appt_at'])}"
    minutes = round((alert["appt_at"] - now) / 60)
    if minutes >= 1:
        if minutes % 1440 == 0:
            left = f"{minutes // 1440} ngày"
        elif minutes % 60 == 0:
            left = f"{minutes // 60} giờ"
        else:
            left = f"{minutes} phút"
        return f"Còn {left}: hẹn lúc {clock}"
    return f"Đến giờ hẹn {clock}"


# ---------------------------------------------------------------- gửi thông báo

SOUND = "/usr/share/sounds/freedesktop/stereo/alarm-clock-elapsed.oga"


def notify_desktop(title, text):
    # dunst hiểu phần nội dung là mã đánh dấu nên phải thoát ký tự đặc biệt.
    body = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    subprocess.run(
        ["notify-send", "-u", "critical", "-a", "Lịch hẹn",
         "-i", "appointment-soon", "--", title, body],
        check=True, timeout=10, capture_output=True, text=True)
    player = shutil.which("paplay") or shutil.which("pw-play")
    if player and os.path.exists(SOUND):
        subprocess.Popen([player, SOUND], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- báo thức

RING_SECONDS = 300  # không ai tắt thì tự ngừng
RINGING = "ringing"  # nội dung đang reo, nằm trong bảng status
PLAYERS = (["pw-play"], ["paplay"], ["mpv", "--no-video", "--really-quiet", "--no-terminal"],
           ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet"], ["mpg123", "-q"],
           ["aplay", "-q"])


def alarm_sound():
    """File nhạc người dùng chọn, hoặc tiếng chuông tự tạo."""
    chosen = settings().get("sound")
    if chosen and Path(chosen).is_file():
        return chosen
    path = DATA / "alarm.wav"
    if not path.exists():
        rate, samples = 22050, bytearray()
        for beep in (1, 1, 1, 1, 0, 0, 0, 0):  # bốn tiếng bíp rồi nghỉ
            for i in range(rate // 8):
                fade = min(1, i / 200, (rate // 8 - i) / 200)
                tone = beep * (i < rate // 11) * fade * math.sin(2 * math.pi * 1000 * i / rate)
                samples += int(tone * 20000).to_bytes(2, "little", signed=True)
        tmp = path.with_suffix(f".{os.getpid()}")
        with wave.open(str(tmp), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(rate)
            f.writeframes(bytes(samples))
        tmp.replace(path)
    return str(path)


def play_loop(path, seconds, keep_going=lambda: True):
    """Phát lặp lại một file. Trả về False nếu không chương trình nào phát được."""
    players = [p for p in PLAYERS if shutil.which(p[0])]
    end, process, worked, began = time.time() + seconds, None, False, 0
    try:
        while time.time() < end and keep_going():
            code = process.poll() if process else 0
            # ffplay báo thành công cả khi file hỏng, nhưng thoát ngay lập tức.
            if code or (process and code == 0 and time.time() - began < 0.3):
                players.pop(0)  # không phát được loại file này, thử chương trình khác
            elif process and code == 0:
                worked = True
            if players and (process is None or code is not None):
                began = time.time()
                process = subprocess.Popen([*players[0], path], stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif not players:
                process = None
                if seconds < RING_SECONDS:
                    break
            time.sleep(0.2)
        return worked or bool(process and process.poll() in (None, 0))
    finally:
        if process and process.poll() is None:
            process.terminate()


def cmd_ring(args):
    """Hiện thông báo và reo chuông tới khi thông báo bị đóng hoặc có lệnh stop."""
    logging.basicConfig(filename=DATA / "lichhen.log", level=logging.INFO,
                        format="%(asctime)s %(message)s")
    store = Store()
    mine = f"{secrets.token_hex(4)} {args.text}"
    store.set_status(RINGING, mine)  # báo thức đang reo trước đó sẽ tự ngừng
    popup = None
    try:
        can_wait = "--wait" in subprocess.run(["notify-send", "--help"], capture_output=True,
                                              text=True, timeout=10).stdout
        how = "Đóng thông báo này để tắt chuông." if can_wait else "Tắt chuông: lichhen stop"
        body = f"{args.text}\n{how}"
        body = body.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        popup = subprocess.Popen(
            ["notify-send", "-u", "critical", "-t", "0", "-a", "Lịch hẹn", "-i",
             "appointment-soon", *(["--wait"] if can_wait else []), "--", args.title, body],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("Không hiện được thông báo báo thức: %s", error_text(e))
        can_wait = False

    def keep_going():
        closed = can_wait and popup.poll() == 0
        return not closed and store.get_status(RINGING) == mine

    if not play_loop(alarm_sound(), RING_SECONDS, keep_going):
        log.warning("Không phát được tiếng báo thức")
    current = store.get_status(RINGING)
    if current == mine:
        store.set_status(RINGING, "")
    elif not current and popup and popup.poll() is None:
        popup.send_signal(signal.SIGINT)  # tắt bằng lệnh stop: đóng luôn thông báo


def cmd_stop(_args):
    Store().set_status(RINGING, "")
    print("Đã tắt chuông.")


def cmd_sound(args):
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    cfg = settings()
    if args.default:
        cfg.pop("sound", None)
        save_settings(cfg)
    elif args.file:
        source = find_file(args.file)
        if not play_loop(str(source), 1.5):
            raise ValueError(f"Không phát được {source.name}. Hãy thử file khác, "
                             "hoặc cài mpv: sudo apt install mpv")
        # Giữ bản sao riêng để không mất chuông khi file gốc bị xóa.
        copy = DATA / f"sound{source.suffix}"
        if source.resolve() != copy.resolve():
            shutil.copyfile(source, copy)
        save_settings({**cfg, "sound": str(copy)})
    print("Đang phát thử 5 giây...")
    if not play_loop(alarm_sound(), 5):
        raise ValueError("Không phát được âm thanh. Hãy chạy: sudo apt install pulseaudio-utils")


# ---------------------------------------------------------------- Lịch iCloud

ICLOUD = "https://caldav.icloud.com/"
CALENDAR_NAME = "Lịch hẹn"
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}


def dav(acc, method, url, body=None, headers=None, timeout=20):
    """Gửi một yêu cầu, trả về (nội dung, header)."""
    # Chỉ gửi mật khẩu tới đúng máy chủ đã cấu hình hoặc máy chủ con của iCloud.
    base, target = urllib.parse.urlsplit(acc["url"]), urllib.parse.urlsplit(url)
    icloud = (base.hostname == "caldav.icloud.com" and target.scheme == "https"
              and (target.hostname or "").endswith(".icloud.com"))
    if not icloud and (base.scheme, base.netloc) != (target.scheme, target.netloc):
        raise ValueError(f"Máy chủ lịch chuyển sang địa chỉ lạ: {target.netloc}")
    token = base64.b64encode(f"{acc['user']}:{acc['password']}".encode()).decode()
    req = urllib.request.Request(url, method=method, data=body.encode() if isinstance(body, str) else body, headers={
        "Authorization": f"Basic {token}", "User-Agent": "lichhen/1.0",
        "Content-Type": "application/xml; charset=utf-8", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read(), response.headers


def propfind(acc, url, props, depth="0"):
    body = ('<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:" '
            f'xmlns:c="{NS["c"]}"><d:prop>{props}</d:prop></d:propfind>')
    return ET.fromstring(dav(acc, "PROPFIND", url, body, {"Depth": depth})[0])


def find_calendar(acc):
    """Trả về địa chỉ lịch riêng tên "Lịch hẹn", tạo mới nếu chưa có."""
    def href(tree, path, base):
        found = tree.find(f".//{path}/d:href", NS)
        if found is None or not found.text:
            raise ValueError("Máy chủ lịch không trả về thông tin tài khoản")
        return urllib.parse.urljoin(base, found.text.strip())

    principal = href(propfind(acc, acc["url"], "<d:current-user-principal/>"),
                     "d:current-user-principal", acc["url"])
    home = href(propfind(acc, principal, "<c:calendar-home-set/>"),
                "c:calendar-home-set", principal)
    home = home.rstrip("/") + "/"

    def lookup():
        tree = propfind(acc, home, "<d:displayname/><d:resourcetype/>", "1")
        for res in tree.findall("d:response", NS):
            if (res.find(".//d:resourcetype/c:calendar", NS) is not None
                    and unicodedata.normalize("NFC", res.findtext(
                        ".//d:displayname", "", NS)).strip() == CALENDAR_NAME):
                url = urllib.parse.urljoin(home, res.findtext("d:href", "", NS).strip())
                return url.rstrip("/") + "/"
        return None

    url = lookup()
    if url:
        return url
    body = (f'<?xml version="1.0" encoding="utf-8"?><c:mkcalendar xmlns:d="DAV:" '
            f'xmlns:c="{NS["c"]}"><d:set><d:prop><d:displayname>{CALENDAR_NAME}'
            '</d:displayname><c:supported-calendar-component-set><c:comp name="VEVENT"/>'
            "</c:supported-calendar-component-set></d:prop></d:set></c:mkcalendar>")
    try:
        dav(acc, "MKCALENDAR", f"{home}lichhen-{secrets.token_hex(6)}/", body)
    except urllib.error.HTTPError as e:
        log.warning("MKCALENDAR: %s", e)
    url = lookup()
    if not url:
        raise ValueError(f'Không tạo được lịch. Hãy mở ứng dụng Lịch trên iPhone, tự thêm một '
                         f'lịch iCloud tên "{CALENDAR_NAME}", rồi chạy lại lệnh này')
    return url


def timezone_name():
    """Tên múi giờ của máy, ví dụ Asia/Ho_Chi_Minh."""
    for name in (os.environ.get("TZ", "").lstrip(":"), os.path.realpath("/etc/localtime")):
        name = name.rpartition("zoneinfo/")[2]
        if re.fullmatch(r"[A-Za-z_]+(/[\w+-]+)*", name):
            return name
    return "Local"


def vtimezone(name, start):
    """Mô tả múi giờ của máy cho iCalendar, gồm các lần đổi giờ mùa trong 10 năm."""
    def offset(ts):
        return dt.datetime.fromtimestamp(ts).astimezone().utcoffset()

    def text(delta):
        minutes = int(delta.total_seconds()) // 60
        return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02}{abs(minutes) % 60:02}"

    def part(ts, begin, old):
        kind = "DAYLIGHT" if time.localtime(ts).tm_isdst > 0 else "STANDARD"
        return [f"BEGIN:{kind}", f"DTSTART:{begin:%Y%m%dT%H%M%S}", f"TZOFFSETFROM:{text(old)}",
                f"TZOFFSETTO:{text(offset(ts))}", f"END:{kind}"]

    day = int(dt.datetime(dt.datetime.fromtimestamp(start).year, 1, 1).timestamp())
    lines = ["BEGIN:VTIMEZONE", f"TZID:{name}", *part(day, dt.datetime(1970, 1, 1), offset(day))]
    for _ in range(3653):
        low, high = day, day + 86400
        old = offset(low)
        if offset(high) != old:
            while high - low > 1:
                middle = (low + high) // 2
                low, high = (middle, high) if offset(middle) == old else (low, middle)
            wall = dt.datetime.fromtimestamp(high, dt.timezone.utc) + old
            lines += part(high, wall, old)
        day += 86400
    return lines + ["END:VTIMEZONE"]


def ics(uid, appt, rev, files=(), part=0):
    """Sự kiện cho lần báo thứ part trong ngày."""
    def esc(s):
        return (s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
                .replace("\r", "").replace("\n", "\\n"))

    def utc(ts):
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def fold(line):
        # Chuẩn iCalendar giới hạn 75 byte một dòng, không được cắt giữa ký tự.
        out, size = "", 0
        for ch in line:
            n = len(ch.encode())
            if size + n > 74:
                out, size = out + "\r\n ", 1
            out, size = out + ch, size + n
        return out

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//lichhen//VI"]
    first = appt["start"] if appt["repeat"] else base_time(appt)
    at = day_times(first, appt["times"])[part]  # khi lặp thì là lần đầu của chuỗi
    if appt["repeat"]:
        # Phải ghi giờ địa phương: "thứ 2 lúc 6:00" ở Việt Nam là chủ nhật theo giờ UTC.
        zone = timezone_name()
        lines += vtimezone(zone, at)
        times = [f"{name};TZID={zone}:{dt.datetime.fromtimestamp(t):%Y%m%dT%H%M%S}"
                 for name, t in (("DTSTART", at), ("DTEND", at + 1800))]
        rule = rule_parts(appt["repeat"])
        if "UNTIL" in rule:
            end = dt.datetime.strptime(rule["UNTIL"] + "235959", "%Y%m%d%H%M%S")
            rule["UNTIL"] = utc(end.timestamp())
        times.append("RRULE:" + ";".join(f"{k}={v}" for k, v in rule.items()))
    else:
        times = [f"DTSTART:{utc(at)}", f"DTEND:{utc(at + 1800)}"]
    lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{utc(time.time())}", f"SEQUENCE:{rev}",
              *times, f"SUMMARY:{esc(appt['text'])}"]
    links = appt["link"].split()
    if links:
        lines.append(f"URL;VALUE=URI:{links[0]}")
    # Ô URL chỉ chứa được một link, nên ghi chú có đủ tất cả.
    note = "\n\n".join(filter(None, ["\n".join(links), file_note(files)]))
    if note:
        lines.append(f"DESCRIPTION:{esc(note)}")
    if part == 0:  # iCloud cấp mã file riêng cho từng sự kiện
        lines += [f["managed"] for f in files if f["managed"]]
    early = early_reminder(at, first, appt["times"], appt["before"])
    for minutes in (0, appt["before"]) if early else (0,):
        lines += ["BEGIN:VALARM", f"UID:{uid}-{minutes}", "ACTION:DISPLAY",
                  f"DESCRIPTION:{esc(appt['text'])}",
                  f"TRIGGER:{f'-PT{minutes}M' if minutes else 'PT0S'}", "END:VALARM"]
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(map(fold, lines)) + "\r\n"


def file_note(files):
    """Ghi chú trên iPhone: nội dung các file text, để đọc được ngay trong Lịch."""
    parts, room = [], MAX_NOTE
    for f in files:
        text = read_text(FILES / f["path"], MAX_NOTE * 4) if f["type"] == "text/plain" else None
        if text and room > 0:
            cut = text[:room].rstrip()
            more = "\n(còn nữa, xem trong file)" if len(text.rstrip()) > len(cut) else ""
            parts.append(f"[{f['name']}]\n{cut}{more}")
            room -= len(cut)
    return "\n\n".join(parts)


def upload_file(acc, url, f):
    """Gửi một file lên iCloud (RFC 8607), trả về dòng ATTACH của file đó."""
    name = urllib.parse.quote(f["name"])
    plain = re.sub(r"[^\w.-]", "_", f["name"], flags=re.ASCII)
    kind = f["type"] + ("; charset=utf-8" if f["type"].startswith("text/") else "")
    body, headers = dav(
        acc, "POST", url + "?action=attachment-add", (FILES / f["path"]).read_bytes(),
        {"Content-Type": kind, "Prefer": "return=representation",
         "Content-Disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{name}"},
        timeout=180)
    managed_id = headers.get("Cal-Managed-ID", "").strip('"')
    text = body.decode("utf-8", "replace")
    if "BEGIN:VCALENDAR" not in text:
        text = dav(acc, "GET", url)[0].decode("utf-8", "replace")
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        found = re.match(r'ATTACH[^:]*;MANAGED-ID="?([^";:]+)', line, re.I)
        if found and managed_id and found[1] == managed_id:
            return line
    raise ValueError("iCloud không xác nhận đã nhận file")


def upload_files(acc, store):
    """Gửi các file còn chờ của những lịch hẹn đã có trên iCloud."""
    rejected = None
    rows = store.db.execute(
        "SELECT attachment.*, event.uid FROM attachment "
        "JOIN event ON event.appt_id=attachment.appt_id "
        "JOIN appt ON appt.id=attachment.appt_id "
        "WHERE removed_at IS NULL AND managed IS NULL AND refused IS NULL "
        "AND event.deleted=0 AND event.rev=event.synced AND appt.at>?",
        (time.time() - 86400,)).fetchall()
    for f in rows:
        managed = refused = None
        try:
            managed = upload_file(acc, f"{acc['calendar']}{f['uid']}.ics", f)
        except urllib.error.HTTPError as e:
            if e.code in (401, 408, 429) or (e.code >= 500 and e.code != 501):
                rejected = e  # lỗi tạm thời, sẽ gửi lại
                continue
            refused = f"lỗi {e.code}"
        except (ValueError, OSError) as e:
            if isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError)):
                raise
            refused = error_text(e)
        if refused:
            log.warning("Không gửi được file đính kèm %s: %s", f["id"], refused)
        with store.db:
            store.db.execute("UPDATE attachment SET managed=?, refused=? "
                             "WHERE id=? AND removed_at IS NULL", (managed, refused, f["id"]))
    if rejected:
        raise rejected


def icloud_tick(store):
    acc, db = settings().get("icloud"), store.db
    if not acc:
        return  # chưa kết nối: các thay đổi nằm chờ trong bảng event
    rejected = None
    for e in db.execute("SELECT * FROM event WHERE deleted=1 OR rev!=synced").fetchall():
        uids = [e["uid"] + (f"-{i + 1}" if i else "") for i in range(MAX_TIMES)]
        appt = db.execute("SELECT * FROM appt WHERE id=?", (e["appt_id"],)).fetchone()
        files = store.attachments(e["appt_id"])
        parts = 0 if e["deleted"] or appt is None else 1 + len(appt["times"].split())
        with db:
            db.execute("UPDATE event SET parts=max(parts,?) WHERE uid=?", (parts, e["uid"]))
        try:
            for i in range(parts):
                dav(acc, "PUT", f"{acc['calendar']}{uids[i]}.ics",
                    ics(uids[i], appt, e["rev"], files, i),
                    {"Content-Type": "text/calendar; charset=utf-8"})
            for uid in uids[parts:max(e["parts"], parts)]:
                try:
                    dav(acc, "DELETE", f"{acc['calendar']}{uid}.ics")
                except urllib.error.HTTPError as err:
                    if err.code not in (404, 410):
                        raise
            if not parts:
                with db:
                    # Nếu vừa được hoàn tác trong lúc gửi thì giữ lại để đồng bộ tiếp.
                    db.execute("DELETE FROM event WHERE uid=? AND rev=?", (e["uid"], e["rev"]))
                continue
        except urllib.error.HTTPError as err:
            if err.code == 401:
                raise ValueError("iCloud từ chối mật khẩu. Hãy chạy lại: lichhen icloud") from None
            if err.code in (403, 409) and any(f["managed"] for f in files):
                # iCloud không còn giữ các file này: gửi lại từ đầu.
                with db:
                    db.execute("UPDATE attachment SET managed=NULL WHERE appt_id=?",
                               (e["appt_id"],))
            rejected = err
            continue
        with db:
            db.execute("UPDATE event SET synced=?, parts=? WHERE uid=?",
                       (e["rev"], parts, e["uid"]))

    if rejected:
        raise rejected
    upload_files(acc, store)


def cmd_icloud(args):
    cfg, store = settings(), Store()
    if args.off:
        if cfg.pop("icloud", None):
            save_settings(cfg)
            print("Đã ngắt kết nối. Các sự kiện đã có trong Lịch iCloud vẫn còn, "
                  f'bạn có thể xóa lịch "{CALENDAR_NAME}" trên iPhone.')
        else:
            print("Chưa kết nối với iCloud.")
        return
    print("Tạo mật khẩu ứng dụng tại https://account.apple.com, mục\n"
          "Sign-In and Security > App-Specific Passwords. Không dùng mật khẩu chính.\n")
    acc = {"url": args.server, "user": input("Email Apple Account: ").strip(),
           "password": getpass.getpass("Mật khẩu ứng dụng (không hiện khi gõ): ").strip()}
    try:
        acc["calendar"] = find_calendar(acc)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise ValueError("iCloud từ chối. Hãy kiểm tra email và mật khẩu ứng dụng") from None
        raise ValueError(f"iCloud báo lỗi: {e}") from None
    except (urllib.error.URLError, ET.ParseError) as e:
        raise ValueError(f"Không kết nối được tới iCloud: {e}") from None
    save_settings({**cfg, "icloud": acc})
    store.queue_all_events()
    ensure_daemon()
    print(f'\nĐã kết nối. Lịch hẹn sẽ nằm trong lịch "{CALENDAR_NAME}" trên iPhone.\n'
          "Thử ngay: lichhen test")


def error_text(e):
    if isinstance(e, subprocess.CalledProcessError):
        return (e.stderr or str(e)).strip()
    return str(e)


# ---------------------------------------------------------------- chạy nền

def desktop_tick(store):
    now = time.time()
    store.advance_repeats(now)
    rows = store.db.execute(
        "SELECT * FROM alert WHERE desktop_done=0 AND at<=? ORDER BY at",
        (now,)).fetchall()
    for a in rows:
        # Lời nhắc sớm mà giờ hẹn cũng đã qua thì chỉ cần báo giờ hẹn.
        if not (a["at"] < a["appt_at"] <= now):
            alarm = store.db.execute("SELECT alarm FROM appt WHERE id=?",
                                     (a["appt_id"],)).fetchone()
            if alarm and alarm[0] and a["at"] == a["appt_at"] and now <= a["at"] + LATE:
                subprocess.Popen([sys.executable, os.path.abspath(__file__), "ring", "--",
                                  alert_title(a, now), a["text"]],
                                 start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                notify_desktop(alert_title(a, now), a["text"])
        with store.db:
            store.db.execute("UPDATE alert SET desktop_done=1 WHERE id=?", (a["id"],))
    store.purge_files()


def worker(name, tick, retry):
    store = Store()
    failures = 0
    while True:
        try:
            tick(store)
            if failures or store.get_status(name):
                store.set_status(name, "")
            failures = 0
            pause = 2
        except Exception as e:  # tiến trình nền phải sống sót qua mọi lỗi
            failures += 1
            pause = min(retry * failures, 300)
            log.warning("%s: %s (thử lại sau %ss)", name, error_text(e), pause)
            try:
                store.set_status(name, error_text(e))
            except sqlite3.Error:
                pass
        time.sleep(pause)


def lock_daemon():
    """Trả về file khóa, hoặc None nếu đã có một tiến trình nền khác."""
    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    f = open(DATA / "daemon.lock", "w")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        f.close()
        return None


def cmd_daemon(_args):
    lock = lock_daemon()
    if lock is None:
        return
    logging.basicConfig(filename=DATA / "lichhen.log", level=logging.INFO,
                        format="%(asctime)s %(message)s")
    Store().close()
    threading.Thread(target=worker, args=("icloud", icloud_tick, 30), daemon=True).start()
    worker("desktop", desktop_tick, 5)


def ensure_daemon():
    lock = lock_daemon()
    if lock is None:
        return
    lock.close()
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "daemon"],
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- gọi từ rofi

def in_terminal():
    try:
        os.tcgetpgrp(0)  # báo lỗi nếu stdin không phải terminal đang điều khiển mình
    except OSError:
        return False
    return sys.stdout.isatty()


def from_launcher():
    """Được gọi từ rofi hoặc dmenu, không có terminal để hiện chữ."""
    return (not in_terminal() and not sys.stdout.isatty()
            and bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")))


def show_message(text):
    if shutil.which("notify-send"):
        body = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        subprocess.run(["notify-send", "-a", "Lịch hẹn", "--", "Lịch hẹn", body],
                       timeout=10, capture_output=True)


def shell_terminal():
    """Giá trị của TERMINAL, kể cả khi chỉ được đặt trong .bashrc hoặc .zshrc."""
    value = os.environ.get("TERMINAL", "")
    if value:
        return value
    try:
        done = subprocess.run(
            [os.environ.get("SHELL") or "/bin/bash", "-ic", 'echo "lichhen=$TERMINAL"'],
            capture_output=True, text=True, errors="replace", timeout=10,
            stdin=subprocess.DEVNULL, start_new_session=True)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    found = re.findall(r"^lichhen=(.*)$", done.stdout, re.M)
    return found[-1].strip() if found else ""


def remember_terminal():
    """Ghi lại terminal người dùng chọn, vì rofi thường không thấy biến TERMINAL."""
    cfg, value = settings(), shell_terminal()
    command = shlex.split(value)
    path = command and shutil.which(os.path.expanduser(command[0]))
    cfg.pop("terminal", None)
    if path:
        cfg["terminal"] = [os.path.abspath(path), *command[1:]]
    save_settings(cfg)
    if value and not path:
        print(f"Không tìm thấy terminal {value} ghi trong biến TERMINAL.")
    try:
        print("Terminal khi mở từ rofi:", shlex.join(terminal_command()[:-1]))
    except ValueError as e:
        print(e)


def terminal_command():
    """Lệnh mở terminal: loại đã ghi lại khi cài, biến TERMINAL, rồi mặc định của Debian."""
    choices = [settings().get("terminal"), shlex.split(os.environ.get("TERMINAL", ""))]
    choices += [[name] for name in (
        "x-terminal-emulator", "kitty", "ghostty", "alacritty", "wezterm", "foot",
        "gnome-terminal", "xfce4-terminal", "konsole", "terminator", "urxvt", "st", "xterm")]
    for command in choices:
        if command and shutil.which(command[0]):
            name = os.path.basename(command[0])
            flag = {"gnome-terminal": "--", "xfce4-terminal": "-x", "terminator": "-x"}
            return [*command, flag.get(name, "-e")]
    raise ValueError("Không tìm thấy terminal. Hãy đặt biến TERMINAL rồi "
                     "chạy lại: lichhen install")


# Nhiều terminal không nhận chữ đang gõ dở từ ibus và fcitx, nên bộ gõ phải hiện chữ trong
# một hộp nổi. Terminal do lichhen mở thì tắt bộ gõ và dùng kiểu gõ Telex có sẵn.
NO_INPUT_METHOD = {"XMODIFIERS": "@im=none", "GTK_IM_MODULE": "gtk-im-context-simple",
                   "QT_IM_MODULE": "compose", "GLFW_IM_MODULE": "none"}
SAVED_INPUT_METHOD = "LICHHEN_INPUT_METHOD"


def restore_input_method():
    """Trả lại biến của bộ gõ cho yazi, trình duyệt... Trả về True nếu bộ gõ đang tắt."""
    saved = os.environ.pop(SAVED_INPUT_METHOD, None)
    if saved is None:
        return False
    for name, value in json.loads(saved).items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
    return True


def open_terminal():
    saved = json.dumps({name: os.environ.get(name) for name in NO_INPUT_METHOD})
    subprocess.Popen([*terminal_command(), sys.executable, os.path.abspath(__file__), "add"],
                     env={**os.environ, **NO_INPUT_METHOD, SAVED_INPUT_METHOD: saved},
                     start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ---------------------------------------------------------------- dòng lệnh

def series_text(repeat, times):
    parts = [f"lặp lại: {repeat_text(repeat)}"] if repeat else []
    parts += [f"báo thêm lúc {', '.join(times.split())}"] if times else []
    return f"  ({'; '.join(parts)})" if parts else ""


def cmd_add(args):
    if args.text is None:
        cmd_ui(args, adding=True)
        return
    if args.when is None:
        raise ValueError('Thiếu giờ hẹn. Ví dụ: lichhen add "Họp nhóm" "15:30"')
    store = Store()
    at, repeat = first_time(parse_time(args.when), parse_repeat(args.repeat))
    times = parse_times(args.times, at)
    check_before(at, repeat, times, args.before)
    files = [find_file(f) for f in args.attach]
    link = clean_links(" ".join(args.link))
    i = store.save(clean_text(args.text), at, args.before, link=link, repeat=repeat,
                   times=times, alarm=int(args.alarm))
    for f in files:
        store.attach(i, f)
    ensure_daemon()
    done = f"Đã thêm lịch hẹn {i}: {fmt(at)}  {args.text.strip()}" + series_text(repeat, times)
    print(done)
    if from_launcher():
        show_message(done)


def cmd_attach(args):
    store = Store()
    if args.id not in [r["id"] for r in store.appointments()]:
        raise ValueError(f"Không có lịch hẹn số {args.id}")
    for f in args.file:
        store.attach(args.id, f)
        print(f"Đã đính kèm {f}")
    ensure_daemon()


def cmd_list(args):
    now = time.time()
    rows = [r for r in Store().appointments() if args.all or r["at"] > now]
    for r in rows:
        print(f"{r['id']:>4}  {fmt(r['at'])}  {r['text']}"
              + series_text(r["repeat"], r["times"]) + ("  [báo thức]" if r["alarm"] else "")
              + (f"  [{r['files']} file]" if r["files"] else ""))
    if not rows:
        print("Không có lịch hẹn nào.")


def cmd_delete(args):
    if not Store().delete(args.id):
        raise ValueError(f"Không có lịch hẹn số {args.id}")
    ensure_daemon()
    print("Đã xóa.")


def send_test():
    """Thử thông báo ở cả hai nơi, trả về danh sách lỗi."""
    errors = []
    try:
        notify_desktop("Thử thông báo", "Linux đã nhận được thông báo lịch hẹn.")
    except Exception as e:
        errors.append(f"Linux: {error_text(e)}")
    try:
        if not settings().get("icloud"):
            raise ValueError("chưa kết nối với iCloud, hãy chạy: lichhen icloud")
        store = Store()
        appt_id = store.save("Thử nhắc trên iPhone", int(time.time()) + 180)
        ensure_daemon()
        for _ in range(60):  # chờ tiến trình nền gửi lên iCloud
            time.sleep(0.5)
            if store.is_synced(appt_id):
                break
        else:
            raise ValueError(store.get_status("icloud") or "iCloud chưa phản hồi, sẽ tự thử lại")
    except Exception as e:
        errors.append(f"iPhone: {error_text(e)}")
    return errors


def cmd_test(_args):
    errors = send_test()
    if errors:
        raise ValueError("\n".join(errors))
    ensure_daemon()
    print("Đã báo thử trên Linux và thêm một lịch hẹn thử. iPhone sẽ báo sau 3 phút.")


# ---------------------------------------------------------------- cài đặt

def missing_packages():
    need = []
    if not shutil.which("chafa"):
        need.append("chafa")  # xem trước ảnh trong terminal
    if not shutil.which("notify-send"):
        need.append("libnotify-bin")
    if not any(shutil.which(p[0]) for p in PLAYERS):
        need.append("pulseaudio-utils")  # phát chuông báo thức
    daemons = ("dunst", "mako", "xfce4-notifyd", "swaync", "deadd-notification-center")
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if desktop in ("", "i3", "sway") and not any(shutil.which(d) for d in daemons):
        need.append("dunst")
    return need


def i3_config():
    for p in (CONFIG / "i3/config", HOME / ".i3/config"):
        if p.is_file():
            return p
    return None


def strip_i3_block(text):
    return re.sub(rf"\n*{re.escape(I3_MARK)}\n[^\n]*\n?", "\n", text)


def cmd_install(_args):
    need = missing_packages()
    if need:
        print("Cần cài thêm:", " ".join(need))
        subprocess.run(["sudo", "apt-get", "install", "-y", *need], check=True)

    INSTALLED.parent.mkdir(parents=True, exist_ok=True)
    src = Path(__file__).resolve()
    if src != INSTALLED.resolve():
        shutil.copyfile(src, INSTALLED)
    INSTALLED.chmod(0o755)

    def desktop_entry(path, command, terminal, extra=""):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("[Desktop Entry]\nType=Application\nName=Lịch hẹn\n"
                        f'Exec="{INSTALLED}"{command}\n'
                        f"Icon=appointment-new\nTerminal={terminal}\n{extra}")

    remember_terminal()
    desktop_entry(LAUNCHER, "", "false", "Categories=Office;Calendar;\n")
    desktop_entry(AUTOSTART, " daemon", "false")

    cfg = i3_config()
    if cfg:
        old = cfg.read_text()
        block = (f"{I3_MARK}\nexec --no-startup-id "
                 f"{shlex.quote(str(INSTALLED))} daemon\n")
        if block not in old:
            if I3_MARK in old:
                old = strip_i3_block(old)  # dòng của bản cũ
            else:
                backup = cfg.with_name(cfg.name + ".before-lichhen")
                shutil.copy2(cfg, backup)
                print(f"Đã lưu bản cũ của cấu hình i3: {backup}")
            cfg.write_text(old.rstrip("\n") + "\n\n" + block)
            print(f"Đã thêm một dòng tự chạy vào {cfg}")

    stop_daemon()
    subprocess.Popen([str(INSTALLED), "daemon"], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    command = "lichhen" if shutil.which("lichhen") else str(INSTALLED)
    print(f"""
Đã cài xong.
  Kết nối với iPhone:        {command} icloud
  Thử thông báo:             {command} test
  Mở danh sách lịch hẹn:     {command}""")


def stop_daemon():
    """Dừng đúng tiến trình nền của người dùng này, nếu đang chạy."""
    lock = lock_daemon()
    if lock:
        lock.close()
        return
    subprocess.run(["pkill", "-u", str(os.getuid()), "-f", r"lichhen(\.py)? (daemon|chay-nen)$"])
    for _ in range(50):
        lock = lock_daemon()
        if lock:
            lock.close()
            return
        time.sleep(0.1)


def cmd_uninstall(_args):
    stop_daemon()
    for p in (AUTOSTART, LAUNCHER, INSTALLED):
        p.unlink(missing_ok=True)
    cfg = i3_config()
    if cfg and I3_MARK in cfg.read_text():
        cfg.write_text(strip_i3_block(cfg.read_text()))
    print(f"Đã gỡ. Dữ liệu lịch hẹn vẫn còn ở {DATA}")


# ---------------------------------------------------------------- gõ tiếng Việt kiểu Telex

TONES = {"s": "\u0301", "f": "\u0300", "r": "\u0309", "x": "\u0303", "j": "\u0323"}
VOWELS = "aăâeêioôơuưy"
SYLLABLE = re.compile(rf"(ngh|ng|nh|gh|gi(?=[{VOWELS}])|qu|ch|kh|ph|th|tr|[bcdđghklmnpqrstvx])?"
                      rf"([{VOWELS}]*)(ch|ng|nh|[cmnpt])?")
# Các cụm nguyên âm có thật, và các dạng chưa bỏ dấu xong (uo, ie, ye...).
CLUSTERS = set("""a ă â e ê i o ô ơ u ư y ai ao au ay âu ây eo êu ia iê iu oa oă oe oi ôi ơi
ua uâ uê ui uô uơ uy ưa ưi ươ ưu yê iêu oai oao oay oeo uây uôi uya uyê uyu ươi ươu yêu
eu ie ieu oo uo uoi uou ưo ưoi ưou uu uay uau ye yeu uye ue""".split())


def split_tone(word):
    """Tách dấu thanh: 'khám' thành ('kham', dấu sắc)."""
    tone, out = "", ""
    for ch in unicodedata.normalize("NFD", word):
        if ch in TONES.values():
            tone = ch
        else:
            out += ch
    return unicodedata.normalize("NFC", out), tone


def add_tone(word, tone):
    """Đặt dấu thanh đúng nguyên âm: hòa, hoàn, thuế, người."""
    if not tone:
        return word
    m = SYLLABLE.fullmatch(word.lower())
    start, cluster = m.start(2), m[2]
    marked = [i for i, ch in enumerate(cluster) if ch in "ăâêôơư"]
    if marked:
        at = marked[-1]
    elif m[3]:
        at = len(cluster) - 1
    else:
        at = 1 if len(cluster) == 3 else 0
    at += start
    return word[:at] + unicodedata.normalize("NFC", word[at] + tone) + word[at + 1:]


def telex(word, key):
    """Trả về từ sau khi gõ thêm một phím theo kiểu Telex."""
    plain, tone = split_tone(word)
    k, low = key.lower(), plain.lower()
    m = SYLLABLE.fullmatch(low)
    if not m or (m[2] and m[2] not in CLUSTERS):
        return word + key  # không phải âm tiết tiếng Việt

    def recase(new):
        return "".join(n.upper() if o.isupper() else n for n, o in zip(new, plain))

    cluster, start = m[2], m.start(2)
    if k in TONES and cluster:
        if tone == TONES[k]:
            return plain + key  # gõ lần hai để lấy lại chữ cái
        return add_tone(plain, TONES[k])
    if k == "z" and tone:
        return plain
    if k == "d" and low[:1] == "d" and (cluster or low == "d"):
        return add_tone(recase("đ" + low[1:]), tone)
    if k == "d" and low == "đ":
        return recase("d") + key

    changes = {"a": ("aâ", "ăâ"), "e": ("eê",), "o": ("oô", "ơô"),
               "w": ("uoươ", "uôươ", "ưoươ", "uaưa", "uuưu", "aă", "âă", "oơ", "ôơ", "uư")}.get(k, ())
    for change in changes:
        old, new = change[:len(change) // 2], change[len(change) // 2:]
        if old == "ua" and m[3]:
            continue
        if cluster == "uo" and new == "ươ" and not m[3] and m[1] in ("h", "kh", "th"):
            new = "uơ"  # thuở, huơ; gõ tiếp thành thương, hương thì đổi ở dưới
        changed = cluster.replace(old, new, 1)
        if changed != cluster and changed in CLUSTERS:
            return add_tone(recase(low[:start] + changed + low[start + len(cluster):]), tone)
    undo = {"a": {"â": "a"}, "e": {"ê": "e"}, "o": {"ô": "o"},
            "w": {"ă": "a", "ơ": "o", "ư": "u"}}.get(k, {})
    if any(ch in undo for ch in cluster):
        restored = "".join(undo.get(ch, ch) for ch in cluster)
        return recase(low[:start] + restored + low[start + len(cluster):]) + key
    if k == "w" and m[1] and not cluster:
        return word + ("Ư" if key.isupper() else "ư")

    if cluster == "uơ" and not m[3] and k in "iucmnpt" and m[1] != "qu":
        plain = recase(low[:start] + "ươ")
        return add_tone(plain + key, tone)

    # Thêm chữ thường: dấu thanh có thể phải dời chỗ, như hòa thành hoàn.
    longer = SYLLABLE.fullmatch((plain + key).lower())
    if tone and longer and longer[2] in CLUSTERS:
        return add_tone(plain + key, tone)
    return word + key


# ---------------------------------------------------------------- sửa chữ kiểu vim

ESC = "\x1b"
ENTER = ("\n", "\r")
BACKSPACE = ("\x7f", "\b")


def char_class(ch):
    return 0 if ch.isspace() else 1 if ch.isalnum() or ch == "_" else 2


class LineEditor:
    """Một dòng chữ có chế độ normal và insert như vim."""

    register = ""  # dùng chung giữa các ô
    telex_on = True  # Ctrl-n để bật tắt, dùng chung giữa các ô

    def __init__(self, text="", insert=False, vietnamese=False):
        self.vietnamese = vietnamese  # ô này có cần gõ tiếng Việt không
        self.text = text
        self.pos = len(text)
        self.insert = insert
        self.pending = ""
        self.history = []
        self.last_find = None
        if not insert:
            self.pos = 0

    def clamp(self):
        last = len(self.text) if self.insert else max(len(self.text) - 1, 0)
        self.pos = max(0, min(self.pos, last))

    def remember(self):
        if not self.history or self.history[-1][0] != self.text:
            self.history.append((self.text, self.pos))

    def start_insert(self, pos=None):
        self.remember()
        self.insert = True
        if pos is not None:
            self.pos = pos
        self.clamp()

    def key(self, k):
        if self.insert:
            self.insert_key(k)
        else:
            self.normal_key(k)

    def insert_key(self, k):
        if k == ESC:
            self.insert = False
            self.pos -= 1
        elif k in BACKSPACE:
            if self.pos:
                self.replace(self.pos - 1, self.pos)
        elif k == "\x17":  # Ctrl-w
            self.replace(self.word_back(self.pos), self.pos)
        elif k == "\x15":  # Ctrl-u
            self.replace(0, self.pos)
        elif k.isprintable():
            before = self.text[:self.pos]
            if self.vietnamese and LineEditor.telex_on and k.isascii() and k.isalpha():
                word = re.search(r"[^\W\d_]*$", before)[0]
                before = before[:len(before) - len(word)] + telex(word, k)
            else:
                # Bộ gõ có thể gửi dấu rời, ghép lại thành một ký tự.
                before = unicodedata.normalize("NFC", before + k)
            self.text = before + self.text[self.pos:]
            self.pos = len(before)
        self.clamp()

    def replace(self, start, end, new=""):
        self.text = self.text[:start] + new + self.text[end:]
        self.pos = start

    # Các phép di chuyển trả về vị trí mới.

    def word_forward(self, p):
        t = self.text
        if p < len(t):
            c = char_class(t[p])
            while p < len(t) and c and char_class(t[p]) == c:
                p += 1
            while p < len(t) and t[p].isspace():
                p += 1
        return p

    def word_back(self, p):
        t = self.text
        while p > 0 and t[p - 1].isspace():
            p -= 1
        if p > 0:
            c = char_class(t[p - 1])
            while p > 0 and char_class(t[p - 1]) == c:
                p -= 1
        return p

    def word_end(self, p):
        t = self.text
        p += 1
        while p < len(t) and t[p].isspace():
            p += 1
        if p < len(t):
            c = char_class(t[p])
            while p + 1 < len(t) and char_class(t[p + 1]) == c:
                p += 1
        return min(p, max(len(t) - 1, 0))

    def find(self, kind, ch, count, again=False):
        p, step = self.pos, 1 if kind in "ft" else -1
        if again and kind in "tT":
            p += step
        for _ in range(count):
            p += step
            while 0 <= p < len(self.text) and self.text[p] != ch:
                p += step
            if not 0 <= p < len(self.text):
                return None
        return p - step if kind in "tT" else p

    def motion(self, m, count):
        """Trả về (vị trí, có gồm cả ký tự đích không), hoặc None."""
        p = self.pos
        if m == "0":
            return 0, False
        if m == "^":
            return len(self.text) - len(self.text.lstrip()), False
        if m == "$":
            return max(len(self.text) - 1, 0), True
        if m == "b" and p == 0:
            return None
        if m in ("h", *BACKSPACE):
            return max(p - count, 0), False
        if m in ("l", " "):
            return min(p + count, len(self.text)), False
        if m in ("w", "b", "e"):
            step = {"w": self.word_forward, "b": self.word_back, "e": self.word_end}[m]
            for _ in range(count):
                p = step(p)
            return p, m == "e"
        if m[0] in "fFtT" and len(m) == 2:
            self.last_find = m
            p = self.find(m[0], m[1], count)
            return None if p is None else (p, m[0] in "ft")
        if m in (";", ",") and self.last_find:
            kind, ch = self.last_find
            if m == ",":
                kind = kind.swapcase()
            p = self.find(kind, ch, count, again=True)
            return None if p is None else (p, kind in "ft")
        return None

    def text_object(self, obj):
        """iw hoặc aw."""
        t = self.text
        if not t:
            return 0, 0
        a = b = min(self.pos, len(t) - 1)
        c = char_class(t[a])
        while a > 0 and char_class(t[a - 1]) == c:
            a -= 1
        while b < len(t) and char_class(t[b]) == c:
            b += 1
        if obj == "aw" and c == 0:
            b = self.word_end(b - 1) + 1  # đang ở khoảng trắng: lấy cả từ phía sau
        elif obj == "aw":
            end = b
            while b < len(t) and t[b].isspace():
                b += 1
            if b == end:
                while a > 0 and t[a - 1].isspace():
                    a -= 1
        return a, b

    def normal_key(self, k):
        if k == ESC:
            self.pending = ""
            return
        self.pending += k
        m = re.fullmatch(r"([1-9]\d*)?(?:([dcy])([1-9]\d*)?)?(.*)", self.pending, re.S)
        count = min(int(m[1] or 1) * int(m[3] or 1), 9999)
        op, cmd = m[2], m[4]
        if not cmd or cmd in tuple("fFtTr") or (op and cmd in ("i", "a")):
            return  # chờ thêm phím
        self.pending = ""
        if op:
            self.operate(op, cmd, count)
        else:
            self.command(cmd, count)
        self.clamp()

    def operate(self, op, cmd, count):
        if cmd == op:
            start, end = 0, len(self.text)
        elif cmd in ("iw", "aw"):
            start, end = self.text_object(cmd)
        else:
            on_word = self.pos < len(self.text) and not self.text[self.pos].isspace()
            if op == "c" and cmd == "w" and on_word:
                # Như vim: cw chỉ thay tới hết từ, kể cả khi từ có một ký tự.
                self.pos, start = self.pos - 1, self.pos
                target = self.motion("e", count)
                self.pos = start
            else:
                target = self.motion(cmd, count)
            if target is None:
                return
            p, inclusive = target
            start, end = min(self.pos, p), max(self.pos, p)
            if inclusive:
                end += 1
        LineEditor.register = self.text[start:end]
        if op == "y":
            self.pos = start
            return
        self.remember()
        self.replace(start, end)
        if op == "c":
            self.insert = True

    def command(self, cmd, count):
        aliases = {"x": ("d", "l"), "X": ("d", "h"), "D": ("d", "$"), "C": ("c", "$"),
                   "s": ("c", "l"), "S": ("c", "c"), "Y": ("y", "y")}
        if cmd in aliases:
            op, motion = aliases[cmd]
            self.operate(op, motion, count)
        elif cmd == "i":
            self.start_insert()
        elif cmd == "a":
            self.start_insert(self.pos + 1)
        elif cmd == "I":
            self.start_insert(self.motion("^", 1)[0])
        elif cmd == "A":
            self.start_insert(len(self.text))
        elif cmd in ("p", "P") and LineEditor.register:
            self.remember()
            at = self.pos + 1 if cmd == "p" and self.text else self.pos
            new = LineEditor.register * min(count, 100)
            self.replace(at, at, new)
            self.pos = at + len(new) - 1
        elif cmd[0] == "r" and len(cmd) == 2:
            if cmd[1].isprintable() and self.pos + count <= len(self.text):
                self.remember()
                self.replace(self.pos, self.pos + count, cmd[1] * count)
                self.pos += count - 1
        elif cmd == "u":
            while self.history:
                text, pos = self.history.pop()
                if text != self.text:
                    self.text, self.pos = text, pos
                    break
        else:
            target = self.motion(cmd, count)
            if target:
                self.pos = target[0]


# ---------------------------------------------------------------- giao diện terminal


HELP = """\
DI CHUYỂN (ba cột như yazi: nhóm ngày, lịch hẹn, file đính kèm)
  h l          sang trái, sang phải
  j k          xuống, lên (dùng được số đếm: 3j)
  gg G         đầu, cuối danh sách (5G: dòng 5)
  Ctrl-d Ctrl-u  nửa trang xuống, lên
  J K          cuộn phần xem trước
  /  n  N      tìm, kết quả kế tiếp, kết quả trước

LỊCH HẸN
  a            thêm lịch hẹn
  o            xem toàn bộ lịch hẹn, gồm nội dung các file text
  i  Enter     sửa lịch hẹn
  cc           sửa và viết lại nội dung
  Space        đánh dấu nhiều lịch hẹn
  dd           xóa (3dd: xóa 3 dòng; có đánh dấu thì xóa các dòng đó)
               lịch lặp lại thì xóa mọi lần
  !            bật, tắt báo thức: chuông reo tới khi tắt
  s            tắt chuông đang reo
  u            hoàn tác

FILE ĐÍNH KÈM
  A            chọn file bằng yazi
  gx           mở link của lịch hẹn
  f            đính kèm file theo đường dẫn, Tab để điền nốt
  l            vào danh sách file của lịch hẹn
  o  Enter     mở file bằng ứng dụng mặc định (khi đang ở cột file)
  dd           gỡ file (khi đang ở cột file)

KHÁC
  T            thử thông báo
  q  :q  ZZ    thoát

KHI THÊM HOẶC SỬA LỊCH HẸN
  Esc          về chế độ normal
  i a I A      vào chế độ insert
  Ctrl-n       bật, tắt gõ tiếng Việt kiểu Telex
  h l w b e 0 ^ $ f t F T ; ,   di chuyển
  d c y        kết hợp với phép di chuyển: dw, c$, ciw, dt,
  x D C s S r p P u             như trong vim
  j k  Tab     sang ô khác
  Shift-Enter  về ô trước (terminal không hỗ trợ thì dùng Shift-Tab)
  Enter        ô kế tiếp (insert), lưu (normal)
  Ctrl-Enter   lưu ngay từ ô bất kỳ (terminal không hỗ trợ thì dùng Alt-Enter)
  :w  ZZ       lưu
  q  :q        đóng nếu chưa sửa gì
  :q!  ZQ      đóng và bỏ thay đổi"""


def char_width(ch):
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def text_width(s):
    return sum(map(char_width, s))


def fit(s, width):
    """Cắt chuỗi cho vừa số cột trên màn hình."""
    if text_width(s) <= width:
        return s
    out, used = "", 0
    for ch in s:
        if used + char_width(ch) > width - 1:
            break
        out, used = out + ch, used + char_width(ch)
    return out + "…" if width > 0 else ""


def pad(s, width):
    s = fit(s, width)
    return s + " " * (width - text_width(s))


def wrap(s, width):
    """Ngắt dòng theo từ, cắt cả những từ dài hơn một dòng."""
    out = []
    for line in s.split("\n"):
        current = ""
        for word in re.findall(r"\s+|\S+", line):
            if text_width(current + word) <= width:
                current += word
                continue
            if current.strip():
                out.append(current.rstrip())
            current = "" if word.isspace() else word
            while text_width(current) > width:
                n = 1
                while n < len(current) and text_width(current[:n + 1]) <= width:
                    n += 1
                out.append(current[:n])
                current = current[n:]
        out.append(current)
    return out


def time_left(at, now):
    s = int(at - now)
    if s < 0:
        return "đã qua"
    if s < 3600:
        return f"còn {s // 60 + 1} phút"
    if s < 86400:
        return f"còn {s // 3600} giờ"
    return f"còn {s // 86400} ngày"


def size_text(n):
    if n < 1024:
        return f"{n} B"
    return f"{n / 1024:.0f} KB" if n < 1024 * 1024 else f"{n / 1024 / 1024:.1f} MB"


# ---- xem trước ảnh

def image_format():
    """Cách hiện ảnh mà terminal hỗ trợ, theo tên gọi của chafa."""
    env = os.environ
    term, program = env.get("TERM", ""), env.get("TERM_PROGRAM", "")
    if env.get("TMUX") or term.startswith(("screen", "tmux")):
        return "symbols"
    if env.get("KITTY_WINDOW_ID") or "kitty" in term or "ghostty" in term:
        return "kitty"
    if program in ("WezTerm", "iTerm.app"):
        return "iterm"
    if term.startswith("foot"):
        return "sixels"
    return "symbols"


def render_image(path, width, height):
    """Đổi ảnh thành chuỗi để in ra terminal, None nếu không được."""
    if not shutil.which("chafa"):
        return None
    colors = "full" if os.environ.get("COLORTERM") in ("truecolor", "24bit") else "256"
    try:
        done = subprocess.run(
            ["chafa", "--format", image_format(), "--colors", colors, "--animate", "off",
             "--polite", "on", "--size", f"{width}x{height}", "--", path],
            capture_output=True, timeout=8, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = done.stdout.decode("utf-8", "replace").rstrip("\n")
    return out if done.returncode == 0 and out else None


# ---- phím Ctrl-Enter và Shift-Enter

SAVE_KEY, BACK_KEY = "<save>", "<back>"


def report_modified_enter(on):
    """Bình thường terminal gửi các phím này giống hệt Enter. Nhờ nó gửi mã riêng.

    Có hai cách: giao thức bàn phím của kitty, và modifyOtherKeys của xterm. Terminal
    không biết thì bỏ qua.
    """
    if os.environ.get("TERM") != "linux":
        sys.stdout.write("\033[>4;1m\033[>1u" if on else "\033[<u\033[>4m")
        sys.stdout.flush()


def decode_key(sequence):
    """Đổi phần sau của chuỗi ESC [ thành phím, None nếu không dùng tới."""
    arrows = {"A": curses.KEY_UP, "B": curses.KEY_DOWN, "C": curses.KEY_RIGHT,
              "D": curses.KEY_LEFT, "H": curses.KEY_HOME, "F": curses.KEY_END}
    if sequence[-1] in arrows:
        return arrows[sequence[-1]]
    if sequence == "3~":
        return curses.KEY_DC
    if sequence == "Z":  # Shift-Tab
        return BACK_KEY
    m = re.fullmatch(r"(\d+)(?:;(\d+))?u", sequence)
    if m:
        code, modifiers = int(m[1]), int(m[2] or 1) - 1
    else:
        m = re.fullmatch(r"27;(\d+);(\d+)~", sequence)
        if not m:
            return None
        code, modifiers = int(m[2]), int(m[1]) - 1
    keypad = {57414: 13, 57417: curses.KEY_LEFT, 57418: curses.KEY_RIGHT,
              57419: curses.KEY_UP, 57420: curses.KEY_DOWN, 57423: curses.KEY_HOME,
              57424: curses.KEY_END, 57426: curses.KEY_DC}
    if code in keypad and code != 57414:
        return keypad[code]
    code = keypad.get(code, code)
    shift, alt, ctrl = modifiers & 1, modifiers & 2, modifiers & 4
    if code == 13:
        return SAVE_KEY if ctrl or alt else BACK_KEY if shift else "\n"
    if code == 9 and shift:
        return BACK_KEY
    if code in (9, 27, 127):
        return chr(code)
    if ctrl and not alt and 64 <= code < 128:
        return chr(code & 31)
    if not ctrl and not alt and 32 <= code < 57344:
        return chr(code)
    return None


class Form:
    LABELS = ("Nội dung", "Thời gian", "Báo thêm", "Lặp lại", "Nhắc trước", "Báo thức",
              "Link")
    HINTS = ("", "15:30 hoặc 1530 | mai 8:00 | 28/12 9:00 | +30",
             "12:00 20:00 | 3 +15 (3 lần nữa, cách 15 phút) | 2 +4h",
             "để trống, hoặc: ngày | 2 tuần | T2 T4 T6 | tháng đến 30/6",
             "số phút, để trống nếu chỉ cần báo đúng giờ",
             "gõ x để chuông reo tới khi bạn tắt",
             "không bắt buộc, nhiều link thì cách nhau bằng dấu cách")

    def __init__(self, row=None, rewrite=False):
        self.row = row
        values = ("",) * len(self.LABELS)
        if row:
            values = (" ".join(row["text"].split()), fmt(base_time(row)),
                      row["times"], repeat_text(row["repeat"]), str(row["before"] or ""), "có" if row["alarm"] else "",
                      row["link"])
        self.original = values
        self.fields = [LineEditor(v, vietnamese=i in (0, 2, 3, 5)) for i, v in enumerate(values)]
        self.index = 0
        if not row or rewrite:
            self.fields[0].operate("c", "c", 1)

    @property
    def field(self):
        return self.fields[self.index]

    def values(self):
        return tuple(f.text for f in self.fields)

    def changed(self):
        return self.values() != self.original

    def move(self, step):
        insert = self.field.insert
        if insert:
            self.field.key(ESC)
        self.index = (self.index + step) % len(self.fields)
        if insert:
            self.field.start_insert(len(self.field.text))

    def when(self):
        text = self.fields[1].text
        if self.row and text == self.original[1]:
            return base_time(self.row)  # giữ nguyên giờ, kể cả khi đã qua
        return parse_time(text)

    def schedule(self):
        """Trả về (giờ của lần đầu, quy tắc lặp)."""
        return first_time(self.when(), parse_repeat(self.fields[3].text))

    def times(self):
        return parse_times(self.fields[2].text, self.when())

    def result(self):
        """Trả về các giá trị để lưu. Báo lỗi và nhảy tới ô sai."""
        def before():
            at, repeat = self.schedule()
            minutes = self.parse_before(self.fields[4].text)
            check_before(at, repeat, self.times(), minutes)
            return minutes

        checks = (lambda: clean_text(self.fields[0].text), self.when, self.times,
                  self.schedule, before,
                  lambda: self.parse_alarm(self.fields[5].text),
                  lambda: clean_links(self.fields[6].text))
        out = []
        for i, check in enumerate(checks):
            try:
                out.append(check())
            except ValueError:
                self.index = i
                raise
        text, _, times, (at, repeat), minutes, alarm, link = out
        return {"text": text, "at": at, "before": minutes, "link": link,
                "repeat": repeat, "times": times, "alarm": alarm}

    @staticmethod
    def parse_alarm(s):
        s = plain(s)
        if s in ("", "khong", "ko", "k", "0"):
            return 0
        if s in ("x", "co", "c", "1", "!"):
            return 1
        raise ValueError("Báo thức: gõ x hoặc có, để trống nếu không cần")

    @staticmethod
    def parse_before(s):
        s = s.strip() or "0"
        if not re.fullmatch(r"[0-9]{1,5}", s):
            raise ValueError("Nhắc trước phải là số phút, ví dụ 15")
        return int(s)


def in_group(name, at, now):
    today = dt.datetime.fromtimestamp(now).date()
    day = (dt.datetime.fromtimestamp(at).date() - today).days
    if name == "Đã qua":
        return at <= now
    return at > now and {"Sắp tới": True, "Hôm nay": day == 0, "Ngày mai": day == 1,
                         "7 ngày tới": day < 7, "Sau đó": day >= 7}[name]


GROUPS = ("Sắp tới", "Hôm nay", "Ngày mai", "7 ngày tới", "Sau đó", "Đã qua")
GROUP_LEVEL, APPT_LEVEL, FILE_LEVEL = range(3)


class App:
    def __init__(self, screen, adding=False):
        self.screen = screen
        self.store = Store()
        self.level = APPT_LEVEL
        self.index = [0, 0, 0]  # dòng đang chọn ở mỗi cấp
        self.top = [0, 0, 0]
        self.all_rows, self.rows, self.files = [], [], []
        self.marked = set()
        self.pending = ""
        self.message, self.is_error = "", False
        self.form = Form() if adding else None
        self.prompt = None  # LineEditor cho lệnh ":", tìm "/" và đường dẫn file
        self.prompt_kind = ""
        self.search = ""
        self.show_help, self.help_top = False, 0
        self.view_id, self.view_top, self.view_last = None, 0, 0  # đang xem toàn màn hình
        self.preview_top, self.preview_key = 0, None
        self.image, self.shown_image = None, None  # ảnh cần hiện, ảnh đang hiện
        self.cache = {}
        self.undo = []
        self.testing = None
        self.running = True
        curses.use_default_colors()
        for i, color in enumerate((curses.COLOR_RED, curses.COLOR_GREEN, curses.COLOR_CYAN,
                                   curses.COLOR_BLUE, curses.COLOR_YELLOW), 1):
            curses.init_pair(i, color, -1)
        self.red, self.green, self.cyan, self.blue, self.yellow = map(curses.color_pair,
                                                                      range(1, 6))
        screen.timeout(1000)
        self.reload()

    # ---- dữ liệu

    def reload(self, select=None):
        """Đọc lại dữ liệu, giữ nguyên lịch hẹn đang chọn."""
        current = self.current()
        if select is None and current:
            select = current["id"]
        now = time.time()
        self.all_rows = self.store.appointments()
        self.marked &= {r["id"] for r in self.all_rows}
        group = GROUPS[self.index[GROUP_LEVEL]]
        self.rows = [r for r in self.all_rows if in_group(group, r["at"], now)]
        if group == "Đã qua":
            self.rows.reverse()  # mới qua nhất ở trên
        ids = [r["id"] for r in self.rows]
        if select in ids:
            self.index[APPT_LEVEL] = ids.index(select)
        self.clamp(APPT_LEVEL)
        row = self.current()
        self.files = self.store.attachments(row["id"]) if row else []
        self.clamp(FILE_LEVEL)
        if self.level == FILE_LEVEL and not self.files:
            self.level = APPT_LEVEL

    def show(self, appt_id):
        """Chọn một lịch hẹn, đổi nhóm nếu nhóm hiện tại không chứa nó."""
        self.reload(select=appt_id)
        if appt_id not in [r["id"] for r in self.rows]:
            row = next((r for r in self.all_rows if r["id"] == appt_id), None)
            if row:
                past = row["at"] <= time.time()
                self.index[GROUP_LEVEL] = GROUPS.index("Đã qua" if past else "Sắp tới")
                self.reload(select=appt_id)

    def items(self, level):
        return (GROUPS, self.rows, self.files)[level]

    def clamp(self, level):
        self.index[level] = max(0, min(self.index[level], len(self.items(level)) - 1))

    def say(self, message, error=False):
        self.message, self.is_error = message, error

    def current(self):
        return self.rows[self.index[APPT_LEVEL]] if self.rows else None

    def current_file(self):
        return self.files[self.index[FILE_LEVEL]] if self.files else None

    # ---- vẽ

    def put(self, y, x, s, attr=0, width=None):
        rows, columns = self.screen.getmaxyx()
        room = columns - x - (1 if y == rows - 1 else 0)  # ô cuối màn hình không ghi được
        if width is not None:
            room = min(room, width)
        if 0 <= y < rows and room > 0:
            try:
                self.screen.addstr(y, x, fit(s, room), attr)
            except curses.error:
                pass

    def draw(self):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        cursor, self.image = None, None
        if self.show_help:
            for y, line in enumerate(HELP.splitlines()[self.help_top:self.help_top + height - 1]):
                self.put(y, 1, line, 0 if line.startswith(" ") else self.cyan | curses.A_BOLD)
            self.put(height - 1, 0, "j k cuộn, q đóng", curses.A_DIM)
        elif self.view_id and not self.form:
            self.draw_view(height, width)
        else:
            self.draw_header(width)
            self.draw_columns(height, width)
            if self.form:
                self.image = None  # ảnh sẽ đè lên khung nhập
                cursor = self.draw_form(height, width)
            cursor = self.draw_status(height, width) or cursor
        try:
            curses.curs_set(1 if cursor else 0)
        except curses.error:
            pass
        if self.shown_image and self.shown_image != self.image:
            # curses không biết có ảnh trên màn hình, phải yêu cầu vẽ lại toàn bộ.
            if image_format() == "kitty":
                sys.stdout.write("\033_Ga=d\033\\")
                sys.stdout.flush()
            self.screen.clearok(True)
            self.shown_image = None
        if cursor:
            self.screen.move(min(cursor[0], height - 1), min(cursor[1], width - 1))
        self.screen.refresh()
        if self.image and self.image != self.shown_image:
            self.print_image(cursor)

    def print_image(self, cursor):
        path, y, x, width, height = self.image
        data = self.cache.get((path, width, height))
        out = "\0337"  # lưu vị trí con trỏ
        for i, line in enumerate(data.split("\n")):
            out += f"\033[{y + i + 1};{x + 1}H{line}"
        sys.stdout.write(out + "\033[0m\0338")
        sys.stdout.flush()
        self.shown_image = self.image

    def draw_header(self, width):
        self.put(0, 1, "Lịch hẹn", self.cyan | curses.A_BOLD)
        parts = [GROUPS[self.index[GROUP_LEVEL]]]
        if self.level == FILE_LEVEL and self.current():
            parts.append(" ".join(self.current()["text"].split()))
        state = ("iPhone: iCloud" if settings().get("icloud")
                 else "iPhone: chưa kết nối (lichhen icloud)")
        room = width - text_width(state) - 1
        self.put(0, 10, " / " + " / ".join(parts), 0, room - 11)
        self.put(0, max(10, room), state, curses.A_DIM)

    def draw_columns(self, height, width):
        y, rows = 2, height - 4
        if rows < 1:
            return
        if width < 60:  # hẹp quá: chỉ hiện cột đang dùng
            self.draw_list(self.level, y, 0, rows, width, True)
            return
        left = max(14, width // 6) if self.level != FILE_LEVEL else width // 4
        middle = (width - left) * 9 // 20
        right = width - left - middle - 2
        for line in range(rows):
            self.put(y + line, left, "│", curses.A_DIM)
            self.put(y + line, left + middle + 1, "│", curses.A_DIM)
        if self.level > GROUP_LEVEL:
            self.draw_list(self.level - 1, y, 0, rows, left, False)
        self.draw_list(self.level, y, left + 1, rows, middle, True)
        x = left + middle + 2
        if self.level == GROUP_LEVEL:
            self.draw_list(APPT_LEVEL, y, x, rows, right, False)
        elif self.level == APPT_LEVEL:
            self.draw_details(y, x + 1, rows, right - 2)
        elif self.current_file():
            self.draw_preview(self.current_file(), y, x + 1, rows, right - 2)

    def draw_list(self, level, y, x, height, width, active):
        items, selected = self.items(level), self.index[level]
        self.top[level] = max(selected - height + 1, min(self.top[level], selected))
        self.top[level] = max(0, min(self.top[level], len(items) - height))
        if not items:
            empty = "Chưa có file." if level == FILE_LEVEL else "Trống. Bấm a để thêm."
            self.put(y, x + 1, empty, curses.A_DIM, width - 1)
        now = time.time()
        for line, item in enumerate(items[self.top[level]:self.top[level] + height]):
            attr = 0
            if level == GROUP_LEVEL:
                left = " " + item
                right = f"{sum(in_group(item, r['at'], now) for r in self.all_rows)} "
            elif level == APPT_LEVEL:
                left, right = self.appt_line(item, now, width)
                if item["at"] <= now:
                    attr = curses.A_DIM
                elif item["at"] - now < 3600:
                    attr = self.yellow
                if item["id"] in self.marked:
                    attr = self.yellow | curses.A_BOLD
            else:
                left, right = " " + item["name"], size_text(item["size"]) + " "
            if text_width(right) > width // 3:
                right = ""
            content = pad(left, width - text_width(right) - 1) + " " + right
            if self.top[level] + line == selected:
                attr = curses.A_REVERSE if active else curses.A_BOLD | self.blue
            self.put(y + line, x, content, attr, width)

    def appt_line(self, r, now, width):
        when = dt.datetime.fromtimestamp(r["at"])
        same_year = when.year == dt.datetime.fromtimestamp(now).year
        day = when.strftime("%d/%m" if same_year else "%d/%m/%Y")
        mark = "*" if r["id"] in self.marked else " "
        text = " ".join(r["text"].split())
        if r["repeat"] or r["times"]:
            text = "↻ " + text
        if r["alarm"]:
            text = "! " + text
        if width < 34:
            return f"{mark}{day} {text}", ""
        files = f" [{r['files']} file]" if r["files"] else ""
        return (f"{mark}{DAY_NAMES[when.weekday()]} {day} {when:%H:%M}  {text}{files}",
                time_left(r["at"], now).replace("còn ", "") + " ")

    def detail_lines(self, r, files, width):
        when = dt.datetime.fromtimestamp(r["at"])
        lines = [("", 0), (f"{DAY_NAMES[when.weekday()]} {fmt(r['at'])}, "
                           f"{time_left(r['at'], time.time())}", self.green)]
        if r["times"]:
            clocks = [f"{dt.datetime.fromtimestamp(base_time(r)):%H:%M}", *r["times"].split()]
            text = f"{len(clocks)} lần trong ngày: {', '.join(clocks)}"
            lines += [(line, 0) for line in wrap(text, width)]
        if r["repeat"]:
            lines.append((f"↻ Lặp lại: {repeat_text(r['repeat'])}", 0))
        if r["before"]:
            lines.append((f"Nhắc thêm trước {r['before']} phút", 0))
        if r["alarm"]:
            lines.append(("! Báo thức: chuông reo tới khi tắt", self.yellow))
        if settings().get("icloud"):
            synced = self.store.is_synced(r["id"])
            lines.append(("Đã đồng bộ với iPhone" if synced else "Đang chờ đồng bộ với iPhone",
                          curses.A_DIM))
        if r["link"]:
            lines += [("", 0), ("Link (gx để mở)", self.cyan)]
            lines += [(line, 0) for link in r["link"].split() for line in wrap(link, width)]
        if files:
            lines += [("", 0), (f"File đính kèm ({r['files']})", self.cyan)]
            for f in files:
                lines.append((f"  {f['name']}  {size_text(f['size'])}{self.file_state(f)}", 0))
        return lines

    def draw_details(self, y, x, height, width):
        r = self.current()
        if not r or width < 4:
            return
        lines = [(s, curses.A_BOLD) for s in wrap(r["text"], width)[:max(height // 3, 1)]]
        lines += self.detail_lines(r, self.files[:5], width)
        for i, (s, attr) in enumerate(lines[:height]):
            self.put(y + i, x, s, attr, width)
        used = len(lines) + 1
        if self.files and height - used >= 4:
            self.put(y + used - 1, x, "─" * width, curses.A_DIM, width)
            self.draw_preview(self.files[0], y + used, x, height - used, width, brief=True)

    def draw_view(self, height, width):
        """Xem một lịch hẹn trên cả màn hình, kèm nội dung các file text."""
        r = next((r for r in self.all_rows if r["id"] == self.view_id), None)
        if r is None:
            self.view_id = None
            return
        room = max(min(width - 4, 100), 4)
        files = self.store.attachments(r["id"])
        lines = [(s, curses.A_BOLD) for s in wrap(r["text"], room)]
        lines += self.detail_lines(r, files, room)
        for f in files:
            if f["type"] != "text/plain":
                continue
            key = (str(FILES / f["path"]), room)
            if key not in self.cache:
                self.cache[key] = wrap(read_text(key[0], 65536) or "", room)
            title = f"── {f['name']} "
            lines += [("", 0), (title + "─" * (room - text_width(title)), self.cyan)]
            lines += [(line, 0) for line in self.cache[key]]
        rows = max(height - 2, 1)
        self.view_last = max(0, len(lines) - rows)
        self.view_top = max(0, min(self.view_top, self.view_last))
        for y, (s, attr) in enumerate(lines[self.view_top:self.view_top + rows]):
            self.put(y, 2, s, attr, room)
        more = "" if not self.view_last else "  j k cuộn"
        self.put(height - 1, 0, " XEM ", self.cyan | curses.A_REVERSE | curses.A_BOLD)
        self.put(height - 1, 6, f"q quay lại  i sửa  l xem file{more}", curses.A_DIM)

    @staticmethod
    def file_state(f):
        if not settings().get("icloud"):
            return ""
        if f["managed"]:
            return "  (đã gửi)"
        return "  (chỉ có trên Linux)" if f["refused"] else "  (đang chờ gửi)"

    def draw_preview(self, f, y, x, height, width, brief=False):
        if width < 4 or height < 1:
            return
        path = str(FILES / f["path"])
        if not brief:
            self.put(y, x, f"{size_text(f['size'])}{self.file_state(f)}", curses.A_DIM, width)
            if f["refused"]:
                self.put(y + 1, x, f"iCloud không nhận: {f['refused']}", self.red, width)
            y, height = y + 2, height - 2
            if height < 1:
                return
        if self.preview_key != (path, width):
            self.preview_key, self.preview_top = (path, width), 0
        key = (path, width, height)
        if f["type"].startswith("image/"):
            if key not in self.cache:
                self.cache[key] = render_image(path, width, height)
            if self.cache[key]:
                self.image = (path, y, x, width, height)
                return
            note = ("Không đọc được ảnh này. Bấm l rồi Enter để mở." if shutil.which("chafa")
                    else "Cài chafa để xem ảnh ở đây: sudo apt install chafa")
            lines = wrap(note, width)
        else:
            key = (path, width)
            if key not in self.cache:
                text = read_text(path, 65536)
                self.cache[key] = (wrap(text, width) if text is not None else
                                   wrap("Không xem trước được loại file này.", width))
            lines = self.cache[key]
        self.preview_top = max(0, min(self.preview_top, len(lines) - height))
        for i, line in enumerate(lines[self.preview_top:self.preview_top + height]):
            self.put(y + i, x, line, 0, width)

    def draw_form(self, height, width):
        gap = 2 if height >= 20 else 1  # terminal thấp thì bỏ các dòng gợi ý
        w, h = min(72, width), 4 + len(Form.LABELS) * gap
        x, y = (width - w) // 2, max(0, (height - h) // 2 - 1)
        title = " Sửa lịch hẹn " if self.form.row else " Thêm lịch hẹn "
        self.put(y, x, "╭─" + title + "─" * (w - 4 - text_width(title)) + "─╮", self.cyan)
        for i in range(1, h - 1):
            self.put(y + i, x, "│" + " " * (w - 2) + "│", self.cyan)
        self.put(y + h - 1, x, "╰" + "─" * (w - 2) + "╯", self.cyan)
        cursor = None
        for i, (label, field) in enumerate(zip(Form.LABELS, self.form.fields)):
            row, active = y + 2 + i * gap, i == self.form.index
            self.put(row, x + 2, label, self.cyan | curses.A_BOLD if active else 0)
            column = self.draw_editor(row, x + 14, w - 16, field, active)
            if active:
                cursor = (row, column)
                note, attr = Form.HINTS[i], curses.A_DIM
                if i == 1 and field.text.strip():
                    try:
                        at = self.form.when()
                        day = dt.datetime.fromtimestamp(at).weekday()
                        note = f"{DAY_NAMES[day]} {fmt(at)}, {time_left(at, time.time())}"
                        attr = self.green
                    except ValueError:
                        pass
                elif i == 2 and field.text.strip():
                    try:
                        clocks = [f"{dt.datetime.fromtimestamp(self.form.when()):%H:%M}",
                                  *self.form.times().split()]
                        note = f"{len(clocks)} lần trong ngày: {', '.join(clocks)}"
                        attr = self.green
                    except ValueError:
                        pass
                elif i == 3 and field.text.strip():
                    try:
                        times = list(itertools.islice(occurrences(*self.form.schedule()), 3))
                        note = ", ".join(
                            f"{DAY_NAMES[d.weekday()]} {d:%d/%m/%Y}"
                            for d in map(dt.datetime.fromtimestamp, times))
                        note += ", ..." if len(times) == 3 else ""
                        attr = self.green
                    except ValueError:
                        pass
                if gap == 2:
                    self.put(row + 1, x + 14, note, attr, w - 16)
        return cursor

    def draw_editor(self, y, x, room, editor, active):
        """Vẽ một dòng chữ, cuộn ngang nếu dài. Trả về cột của con trỏ."""
        room, start = max(room, 4), 0
        if active:
            while text_width(editor.text[start:editor.pos]) >= room:
                start += 1
        self.put(y, x, editor.text[start:], 0, room)
        return x + text_width(editor.text[start:editor.pos])

    PROMPTS = {"f": "Đính kèm file: ", ":": ":", "/": "/"}

    def draw_status(self, height, width):
        problems = [f"{name}: {self.store.get_status(key)}" for key, name in
                    (("desktop", "Lỗi thông báo Linux"), ("icloud", "Lỗi iCloud, sẽ thử lại"))
                    if self.store.get_status(key)]
        y = height - 1
        if self.prompt:
            if self.message:  # các file gợi ý khi bấm Tab
                self.put(y - 1, 1, self.message, self.red if self.is_error else curses.A_DIM)
            label = self.PROMPTS[self.prompt_kind]
            self.put(y, 0, label, self.cyan)
            return y, self.draw_editor(y, text_width(label), width - text_width(label) - 1,
                                       self.prompt, True)
        ringing = self.store.get_status(RINGING)
        if ringing:
            problems = [f"Đang reo: {ringing.partition(' ')[2]}. Bấm s để tắt chuông"]
        self.put(y - 1, 1, "  ".join(problems), self.red)
        field = self.form and self.form.field
        mode = ("INSERT" if field and field.insert else
                "SELECT" if self.marked and not field else "NORMAL")
        color = {"INSERT": self.green, "SELECT": self.yellow, "NORMAL": self.blue}[mode]
        self.put(y, 0, f" {mode} ", color | curses.A_REVERSE | curses.A_BOLD)
        if field:
            hint = ("Enter ô kế tiếp, Ctrl-Enter lưu, Esc về normal, Ctrl-n tắt Telex"
                    if field.insert and field.vietnamese and LineEditor.telex_on else
                    "Enter ô kế tiếp, Ctrl-Enter lưu, Esc về normal, Ctrl-n bật Telex"
                    if field.insert and field.vietnamese else
                    "Enter ô kế tiếp, Ctrl-Enter lưu, Esc về normal" if field.insert else
                    "Enter lưu, i nhập, j k đổi ô, q đóng")
        elif self.level == FILE_LEVEL:
            hint = "h quay lại  o mở  A chọn bằng yazi  f đính kèm  dd gỡ  J K cuộn  ? trợ giúp"
        else:
            hint = "a thêm  o xem  i sửa  A đính kèm  dd xóa  u hoàn tác  / tìm  ? trợ giúp  q thoát"
        total = len(self.items(self.level))
        right = f" {self.index[self.level] + 1 if total else 0}/{total} "
        pending = field.pending or self.pending if field else self.pending
        room = width - 11 - text_width(right) - text_width(pending)
        if self.message:
            self.put(y, 9, self.message, self.red if self.is_error else self.green, room)
        else:
            self.put(y, 9, hint, curses.A_DIM, room)
        self.put(y, width - 2 - text_width(right) - text_width(pending), pending)
        self.put(y, width - 1 - text_width(right), right, color | curses.A_REVERSE)
        return None

    # ---- phím

    def handle(self, k):
        if self.show_help:
            last = max(0, len(HELP.splitlines()) - self.screen.getmaxyx()[0] + 1)
            if k in ("q", "?", ESC):
                self.show_help = False
            elif k in ("j", "k"):
                self.help_top = max(0, min(self.help_top + (1 if k == "j" else -1), last))
            return
        self.say("")
        if k == SAVE_KEY:
            if self.form and not self.prompt:
                self.save_form()
                return
            k = "\n"
        elif k == BACK_KEY:
            if self.form and not self.prompt and self.form.index > 0:
                self.form.move(-1)
            return
        if self.view_id and not self.form:
            self.view_key(k)
            return
        if k == "\x0e" and (self.prompt or self.form):  # Ctrl-n
            LineEditor.telex_on = not LineEditor.telex_on
            save_settings({**settings(), "telex": LineEditor.telex_on})
            self.say("Đã bật gõ Telex" if LineEditor.telex_on else "Đã tắt gõ Telex")
        elif self.prompt:
            self.prompt_key(k)
        elif self.form:
            self.form_key(k)
        else:
            self.list_key(k)

    def view_key(self, k):
        half = max((self.screen.getmaxyx()[0] - 2) // 2, 1)
        moves = {"j": self.view_top + 1, "k": self.view_top - 1, "g": 0, "G": self.view_last,
                 "\x04": self.view_top + half, "\x15": self.view_top - half}
        if k in moves:
            self.view_top = max(0, min(moves[k], self.view_last))
        elif k in ("q", "h", "o", ESC, *ENTER):
            self.view_id = None
        elif k in ("i", "l"):
            self.level = APPT_LEVEL
            self.show(self.view_id)
            self.view_id = None
            if k == "i":
                self.form = Form(self.current())
            elif self.files:
                self.level = FILE_LEVEL

    def open_prompt(self, kind):
        self.prompt_kind = kind
        self.prompt = LineEditor(insert=True, vietnamese=kind == "/")

    def prompt_key(self, k):
        if k == ESC or (k in BACKSPACE and not self.prompt.text):
            self.prompt = None
        elif k == "\t":
            if self.prompt_kind == "f":
                self.complete_path()
        elif k in ENTER:
            kind, text, self.prompt = self.prompt_kind, self.prompt.text.strip(), None
            if kind == "/":
                self.search = text or self.search
                self.find_next(1, include_current=True)
            elif kind == "f":
                if text:
                    self.attach([text])
            else:
                self.ex_command(text)
        else:
            self.prompt.key(k)

    def complete_path(self):
        text = self.prompt.text
        folder, _, start = text.rpartition("/")
        base = os.path.expanduser(folder + "/" if "/" in text else ".")
        try:
            names = sorted(n for n in os.listdir(base) if n.startswith(start)
                           and (start or not n.startswith(".")))
        except OSError:
            names = []
        if not names:
            self.say("Không có file nào khớp", error=True)
            return
        found = os.path.commonprefix(names)
        if len(names) == 1 and os.path.isdir(os.path.join(base, found)):
            found += "/"
        self.prompt.text = (folder + "/" if "/" in text else "") + found
        self.prompt.pos = len(self.prompt.text)
        if len(names) > 1:
            self.say("  ".join(names[:50]))

    def ex_command(self, text):
        if text in ("w", "wq", "x"):
            if self.form:
                self.save_form()
            elif text != "w":
                self.running = False
        elif text in ("q", "q!"):
            if self.form:
                self.close_form(force=text == "q!")
            else:
                self.running = False
        elif text in ("qa", "qa!"):
            if self.form and self.form.changed() and text == "qa":
                self.close_form()
            else:
                self.running = False
        elif text in ("h", "help"):
            self.open_help()
        elif text.isdigit() and not self.form:
            self.go(int(text) - 1)
        elif text:
            self.say(f"Không có lệnh :{text}", error=True)

    def open_help(self):
        self.show_help, self.help_top = True, 0

    def go(self, index):
        self.index[self.level] = index
        self.clamp(self.level)
        if self.level == GROUP_LEVEL:
            self.index[APPT_LEVEL] = 0
            self.rows = []  # đổi nhóm thì chọn lại từ đầu
        if self.level != FILE_LEVEL:
            self.index[FILE_LEVEL] = 0

    def find_next(self, step, include_current=False):
        if not self.search:
            return

        def folded(s):
            return unicodedata.normalize("NFC", s).casefold()

        level = self.level if self.level != GROUP_LEVEL else APPT_LEVEL
        items, key = self.items(level), "name" if level == FILE_LEVEL else "text"
        first = 0 if include_current else 1
        for i in range(first, len(items) + first):
            index = (self.index[level] + i * step) % len(items)
            if folded(self.search) in folded(items[index][key]):
                self.level = level
                self.go(index)
                return
        self.say(f"Không tìm thấy: {self.search}", error=True)

    def list_key(self, k):
        if k == ESC:
            self.pending = ""
            self.marked.clear()
            return
        self.pending += k
        m = re.fullmatch(r"([1-9]\d*)?(.*)", self.pending, re.S)
        count, cmd = min(int(m[1] or 1), 99999), m[2]
        if cmd in ("", "g", "d", "c", "Z"):
            return  # chờ thêm phím
        self.pending = ""
        half = max((self.screen.getmaxyx()[0] - 4) // 2, 1)
        here, last = self.index[self.level], len(self.items(self.level)) - 1
        moves = {"j": here + count, "k": here - count, "gg": count - 1,
                 "G": count - 1 if m[1] else last, "\x04": here + half, "\x15": here - half}
        if cmd in moves:
            self.go(moves[cmd])
        elif cmd == "h":
            self.level = max(self.level - 1, GROUP_LEVEL)
        elif cmd == "l":
            if self.level == GROUP_LEVEL or (self.level == APPT_LEVEL and self.files):
                self.level += 1
            elif self.level == APPT_LEVEL and self.rows:
                self.say("Lịch hẹn này chưa có file. Bấm A hoặc f để đính kèm")
        elif cmd in ("J", "K"):
            self.preview_top = max(0, self.preview_top + (5 if cmd == "J" else -5) * count)
        elif cmd in ("/", ":"):
            self.open_prompt(cmd)
        elif cmd in ("n", "N"):
            self.find_next(1 if cmd == "n" else -1)
        elif cmd == "a":
            self.form = Form()
        elif cmd == "o":
            if self.level == FILE_LEVEL:
                self.open_file()
            elif self.current():
                self.view_id, self.view_top = self.current()["id"], 0
        elif cmd in ENTER and self.level == GROUP_LEVEL:
            self.level = APPT_LEVEL
        elif cmd in ENTER and self.level == FILE_LEVEL:
            self.open_file()
        elif cmd in ("i", "cc", *ENTER):
            if self.current():
                self.form = Form(self.current(), rewrite=cmd == "cc")
        elif cmd == " " and self.level == APPT_LEVEL and self.rows:
            self.marked ^= {self.current()["id"]}
            self.go(here + 1)
        elif cmd == "dd":
            if self.level == FILE_LEVEL:
                self.detach(count)
            elif self.level == APPT_LEVEL:
                self.delete(count)
        elif cmd == "f":
            if self.current():
                self.open_prompt("f")
            else:
                self.say("Hãy thêm lịch hẹn trước", error=True)
        elif cmd == "gx":
            self.open_links(self.current())
        elif cmd == "!":
            if self.current():
                self.store.toggle_alarm(self.current()["id"])
                self.undo.append([("alarm", self.current()["id"])])
                self.say("Đã tắt báo thức" if self.current()["alarm"] else
                         "Đã bật báo thức: chuông reo tới khi tắt")
        elif cmd == "s":
            self.store.set_status(RINGING, "")
        elif cmd == "A":
            self.pick_with_yazi()
        elif cmd == "u":
            self.undo_last()
        elif cmd == "T":
            self.start_test()
        elif cmd == "?":
            self.open_help()
        elif cmd in ("q", "ZZ", "ZQ"):
            self.running = False

    def form_key(self, k):
        form, field = self.form, self.form.field
        if k == "\t":
            form.move(1)
        elif field.insert:
            if k not in ENTER:
                field.key(k)
            elif form.index < len(form.fields) - 1:
                form.move(1)
            else:
                self.save_form()
        elif field.pending:
            field.key(k)
        elif self.pending == "Z":
            self.pending = ""
            if k == "Z":
                self.save_form()
            elif k == "Q":
                self.close_form(force=True)
        elif k == "Z":
            self.pending = "Z"
        elif k in ENTER:
            self.save_form()
        elif k in ("j", "k"):
            form.move(1 if k == "j" else -1)
        elif k == ":":
            self.open_prompt(":")
        elif k == "?":
            self.open_help()
        elif k == "q":
            self.close_form()
        else:
            field.key(k)

    # ---- thao tác

    def close_form(self, force=False):
        if self.form.changed() and not force:
            self.say("Chưa lưu. Enter để lưu, :q! để bỏ thay đổi", error=True)
        else:
            self.form = None

    def save_form(self):
        insert = self.form.field.insert
        try:
            values = self.form.result()
        except ValueError as e:
            if insert and not self.form.field.insert:  # gõ tiếp được ngay ở ô sai
                self.form.field.start_insert(len(self.form.field.text))
            self.say(str(e), error=True)
            return
        old = self.form.row
        appt_id = self.store.save(**values, appt_id=old["id"] if old else None)
        self.undo.append([("edit", old) if old else ("add", appt_id)])
        self.form = None
        self.level = APPT_LEVEL
        self.show(appt_id)
        at = self.current()["at"]
        self.say(f"Đã sửa: {fmt(at)}" if old else f"Đã thêm: {fmt(at)}. Bấm A hoặc f để đính kèm file")

    def delete(self, count):
        if self.marked:
            rows = [r for r in self.all_rows if r["id"] in self.marked]
        else:
            start = self.index[APPT_LEVEL]
            rows = self.rows[start:start + count]
        if not rows:
            return
        for r in rows:
            self.store.delete(r["id"])
        self.marked.clear()
        self.undo.append([("delete", r) for r in rows])
        self.reload(select=-1)
        self.say(f"Đã xóa {len(rows)} lịch hẹn. Bấm u để hoàn tác")

    def attach(self, paths):
        row, added = self.current(), []
        try:
            for path in paths:
                added.append(self.store.attach(row["id"], path))
        except (ValueError, OSError) as e:
            self.say(f"Không đính kèm được: {e}", error=True)
        else:
            self.say(f"Đã đính kèm {len(added)} file")
        if added:
            self.undo.append([("attach", i) for i in added])
        self.reload()

    def pick_with_yazi(self):
        if not self.current():
            self.say("Hãy thêm lịch hẹn trước", error=True)
            return
        if not shutil.which("yazi"):
            self.say("Máy chưa cài yazi. Bấm f để nhập đường dẫn", error=True)
            return
        with tempfile.TemporaryDirectory() as folder:
            chosen = Path(folder) / "chosen"
            report_modified_enter(False)
            curses.endwin()
            subprocess.run(["yazi", f"--chooser-file={chosen}"])
            self.screen.clearok(True)
            self.screen.refresh()
            report_modified_enter(True)
            self.shown_image = None
            paths = chosen.read_text().splitlines() if chosen.exists() else []
        if paths:
            self.attach(paths)

    def detach(self, count):
        start = self.index[FILE_LEVEL]
        files = self.files[start:start + count]
        for f in files:
            self.store.detach(f["id"])
        self.undo.append([("detach", f["id"]) for f in files])
        self.reload()
        self.say(f"Đã gỡ {len(files)} file. Bấm u để hoàn tác")

    def open_file(self):
        f = self.current_file()
        if f and self.xdg_open(str(FILES / f["path"])):
            self.say(f"Đang mở {f['name']}")

    def open_links(self, row):
        links = row["link"].split() if row else []
        if not links:
            self.say("Lịch hẹn này không có link")
        elif all([self.xdg_open(link) for link in links]):
            self.say(f"Đang mở {len(links)} link")

    def xdg_open(self, target):
        if not shutil.which("xdg-open"):
            self.say("Thiếu xdg-open. Hãy chạy: sudo apt install xdg-utils", error=True)
            return False
        subprocess.Popen(["xdg-open", target], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return True

    def undo_last(self):
        if not self.undo:
            self.say("Không còn gì để hoàn tác")
            return
        select = None
        for kind, value in self.undo.pop():
            if kind == "add":
                self.store.delete(value)
            elif kind == "alarm":
                self.store.toggle_alarm(value)
            elif kind == "attach":
                self.store.detach(value)
            elif kind == "detach":
                self.store.detach(value, undo=True)
            else:
                old = {"appt_id" if kind == "edit" else "restore_id": value["id"]}
                select = self.store.save(value["text"], base_time(value), value["before"],
                                         link=value["link"], repeat=value["repeat"],
                                         times=value["times"], alarm=value["alarm"],
                                         start=value["start"], **old)
        if select:
            self.show(select)
        else:
            self.reload()
        self.say("Đã hoàn tác")

    def start_test(self):
        if self.testing:
            return
        self.say("Đang thử...")
        result = []
        thread = threading.Thread(target=lambda: result.extend(send_test()), daemon=True)
        thread.start()
        self.testing = (thread, result)

    def check_test(self):
        if self.testing and not self.testing[0].is_alive():
            errors, self.testing = self.testing[1], None
            self.say("  ".join(errors) or "Đã thêm lịch hẹn thử, iPhone sẽ báo sau 3 phút",
                     error=bool(errors))

    def set_cursor_shape(self):
        # Vạch đứng khi nhập, khối khi ở chế độ normal, giống vim.
        editor = self.prompt or (self.form and self.form.field)
        if os.environ.get("TERM") != "linux":
            sys.stdout.write("\033[6 q" if editor and editor.insert else "\033[2 q")
            sys.stdout.flush()

    KEYS = {curses.KEY_UP: "k", curses.KEY_DOWN: "j", curses.KEY_LEFT: "h",
            curses.KEY_RIGHT: "l", curses.KEY_HOME: "0", curses.KEY_END: "$",
            curses.KEY_DC: "x"}

    def read_key(self):
        """Đọc một phím. Trả về None nếu là phím không dùng tới."""
        k = self.screen.get_wch()
        if k != ESC:
            return k
        # Phím Esc, hoặc phần đầu của một chuỗi phím mà curses không biết.
        self.screen.timeout(25)
        try:
            k = self.screen.get_wch()
            if k in ENTER:
                return SAVE_KEY  # Alt-Enter
            if k != "[":
                curses.ungetch(k) if isinstance(k, int) else curses.unget_wch(k)
                return ESC
            sequence = ""
            while not sequence or not "@" <= sequence[-1] <= "~":
                k = self.screen.get_wch()
                if not isinstance(k, str):
                    return None
                sequence += k
            return decode_key(sequence)
        except curses.error:
            return ESC
        finally:
            self.screen.timeout(1000)

    def run(self):
        while self.running:
            self.check_test()
            if not self.form:
                self.reload()
            self.draw()
            self.set_cursor_shape()
            try:
                k = self.read_key()
            except curses.error:
                continue  # hết giờ chờ: vẽ lại để cập nhật thời gian còn lại
            except KeyboardInterrupt:
                k = ESC
            if k is None:
                continue
            if isinstance(k, int):
                editor = self.prompt or (self.form and self.form.field)
                if k == curses.KEY_BACKSPACE:
                    k = BACKSPACE[0]
                elif k == curses.KEY_ENTER:
                    k = "\n"
                elif k == curses.KEY_BTAB:
                    k = BACK_KEY
                elif editor and editor.insert and k in self.KEYS:
                    if k in (curses.KEY_LEFT, curses.KEY_RIGHT):
                        editor.pos += 1 if k == curses.KEY_RIGHT else -1
                        editor.clamp()
                    continue
                elif k in self.KEYS:
                    k = self.KEYS[k]
                else:
                    continue
            self.handle(k)


def use_utf8():
    """Terminal luôn dùng UTF-8, kể cả khi máy đặt ngôn ngữ là C hoặc thiếu locale."""
    for name in ("", "C.UTF-8", "en_US.UTF-8", "vi_VN.UTF-8"):
        try:
            locale.setlocale(locale.LC_CTYPE, name)
        except locale.Error:
            continue
        if locale.nl_langinfo(locale.CODESET).upper().replace("-", "") == "UTF8":
            return
    raise ValueError("Máy chưa có ngôn ngữ UTF-8. Hãy chạy: sudo locale-gen en_US.UTF-8")


def run_app(screen, adding):
    app = App(screen, adding)
    screen.refresh()
    report_modified_enter(True)
    try:
        app.run()
    finally:
        report_modified_enter(False)


def cmd_ui(_args, adding=False):
    no_input_method = restore_input_method()
    if not in_terminal():
        if from_launcher():
            open_terminal()
            return
        raise ValueError("Hãy chạy lichhen trong terminal")
    ensure_daemon()
    use_utf8()
    LineEditor.telex_on = no_input_method or settings().get("telex", True)
    os.environ.setdefault("ESCDELAY", "25")  # phím Esc có tác dụng ngay
    try:
        curses.wrapper(run_app, adding)
    finally:
        if os.environ.get("TERM") != "linux":
            sys.stdout.write("\033[0 q")
            sys.stdout.flush()


def main():
    p = argparse.ArgumentParser(prog="lichhen", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.set_defaults(func=cmd_ui)
    sub = p.add_subparsers(metavar="COMMAND")

    def add(name, func, text):
        s = sub.add_parser(name, help=text)
        s.set_defaults(func=func)
        return s

    s = add("add", cmd_add, "thêm lịch hẹn, không ghi gì thêm thì mở ô nhập")
    s.add_argument("text", nargs="?")
    s.add_argument("when", nargs="?", help="15:30, '28/12 9:00', 'mai 8:00', +30")
    s.add_argument("--before", type=int, default=0, metavar="MINUTES",
                   help="nhắc thêm một lần trước giờ hẹn")
    s.add_argument("--times", default="", metavar="TIMES",
                   help="báo thêm trong ngày: '12:00 20:00' hoặc '3 +15' (3 lần nữa, cách 15 phút)")
    s.add_argument("--repeat", default="", metavar="RULE",
                   help="lặp lại: ngày, tuần, '2 tuần', 'T2 T4 T6', tháng, năm, "
                        "'tuần đến 30/6'")
    s.add_argument("--link", action="append", default=[], metavar="URL",
                   help="kèm link, dùng được nhiều lần")
    s.add_argument("--attach", action="append", default=[], metavar="FILE",
                   help="đính kèm file, dùng được nhiều lần")
    s.add_argument("--alarm", action="store_true", help="chuông reo tới khi tắt")
    s = add("sound", cmd_sound, "chọn nhạc báo thức và phát thử")
    s.add_argument("file", nargs="?")
    s.add_argument("--default", action="store_true", help="dùng lại tiếng chuông có sẵn")
    add("stop", cmd_stop, "tắt chuông đang reo")
    s = add("ring", cmd_ring, "reo báo thức, do tiến trình nền gọi")
    s.add_argument("title")
    s.add_argument("text")
    s = add("attach", cmd_attach, "đính kèm file vào lịch hẹn")
    s.add_argument("id", type=int)
    s.add_argument("file", nargs="+")
    s = add("list", cmd_list, "xem danh sách")
    s.add_argument("--all", action="store_true", help="gồm cả lịch đã qua")
    s = add("delete", cmd_delete, "xóa lịch hẹn")
    s.add_argument("id", type=int)
    s = add("icloud", cmd_icloud, "nhắc trên iPhone bằng Lịch iCloud")
    s.add_argument("--off", action="store_true", help="ngắt kết nối")
    s.add_argument("--server", default=ICLOUD, help=argparse.SUPPRESS)
    add("test", cmd_test, "gửi thông báo thử")
    add("daemon", cmd_daemon, "tiến trình nhắc chạy nền")
    add("install", cmd_install, "cài đặt")
    add("uninstall", cmd_uninstall, "gỡ cài đặt")

    args = p.parse_args()
    try:
        args.func(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as e:
        if from_launcher():
            show_message(f"Lỗi: {e}")
        sys.exit(f"Lỗi: {e}")


if __name__ == "__main__":
    main()
