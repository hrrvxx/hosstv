#!/usr/bin/env python3
"""Records live channels for the HOSS.TV app.

A Roku app can't record: it stops when you leave it, and it can't write to a USB
drive. This small program does the recording on something that stays on, such as a
NAS or a PC. The app finds it on your home network and tells it what to record.

    python3 hoss_recorder.py --save "NAS=/recordings" --save "USB drive=/usb"

Needs Python 3.8 or later and ffmpeg, and nothing else. It answers only devices on
your home network, and it has no password, so never open its port to the internet.

It can record every episode of a show, by watching the TV listings the app uses. And it
remembers where each video was left off, so any Roku in the house can carry on from there.

Once a day it checks that every channel in the app still loads. The app's Settings tab says
how often, and shows what it found.

On Windows it sets itself up to run in the background, with no window. It starts when you sign
in, starts again if anything goes wrong, and keeps itself up to date.

It also shares the videos, music and photos on this machine and its USB drives with the
app's Network tab, to look at but not to change. Add --no-share to turn that off.
"""
import argparse
import concurrent.futures
import base64
import ctypes
import datetime
import http.server
import ipaddress
import json
import os
import re
import shutil
import signal
import socket
import string
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from xml.sax.saxutils import escape, unescape

VERSION = 4
PORT = 8790
FOLDER = "HOSS.TV Recordings"
LINEUP = "https://raw.githubusercontent.com/hrrvxx/hosstv/main/lineup.json"
GUIDE = "https://raw.githubusercontent.com/hrrvxx/hosstv/listings/guide.json"
NEWEST = "https://raw.githubusercontent.com/hrrvxx/hosstv/main/recorder/hoss_recorder.py"
AGENT = "Mozilla/5.0 (HOSS.TV recorder)"
EARLY = 30              # start this many seconds before the listed time
LATE = 120              # and stop this many after, as shows often run over
LONGEST = 12 * 3600
AT_ONCE = 4             # recordings running together
MB = 1024 * 1024
SPARE = 2048 * MB       # don't start with less free space than this
SERIES_SPARE = 20480 * MB   # shows recorded on their own stop sooner, at this or a tenth of the drive
LOWEST = 500 * MB       # and stop if it falls below this
MARKS = 1500            # how many videos to remember the place in
UPDATED = 75            # how the recorder says it has put a newer one in its place
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
STALLED = 60            # seconds without anything new before starting over
WAITING, RECORDING, FINISHING, DONE, FAILED = "scheduled", "recording", "finishing", "done", "failed"


def log(*words):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *words, flush=True)


def whole(value, fallback=0):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return fallback


def new_id(last=[0], lock=threading.Lock()):
    """The time, but never the same twice, as Windows' clock moves in steps."""
    with lock:
        last[0] = max(last[0] + 1, time.time_ns())
        return "%x" % last[0]


def file_name(text):
    """A name every kind of drive accepts."""
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(text))
    return re.sub(r"\s+", " ", text).strip(" .")[:90] or "Recording"


def read_json(path, fallback):
    """What was saved there. If it's damaged, keeps it to one side and starts again."""
    try:
        found = json.loads(Path(path).read_text("utf-8"))
        if isinstance(found, type(fallback)):
            return found
        raise ValueError("not what was expected")
    except FileNotFoundError:
        pass
    except (ValueError, OSError) as e:
        log("Couldn't read", path, "so starting a new one:", e)
        try:
            os.replace(path, str(path) + ".bad")
        except OSError:
            pass
    return fallback


def write_json(path, what):
    fresh = Path(str(path) + ".new")
    fresh.parent.mkdir(parents=True, exist_ok=True)
    fresh.write_text(json.dumps(what, indent=1), "utf-8")
    os.replace(fresh, path)


# ---------- Where recordings go ----------

class Places:
    """The folders given with --save, and any USB drive plugged into this machine."""

    def __init__(self, given):
        self.given = given

    def all(self):
        found = [{"id": name, "name": name, "path": path} for name, path in self.given]
        taken = {os.path.realpath(p["path"]) for p in found}
        for name, path in usb_drives():
            if os.path.realpath(path) not in taken:
                found.append({"id": "usb:" + name, "name": name, "path": path})
        ready = []
        for place in found:
            try:
                place["free"] = shutil.disk_usage(place["path"]).free
            except OSError:
                continue            # unplugged, or not mounted
            if os.access(place["path"], os.W_OK):
                ready.append(place)
        return ready

    def pick(self, wanted):
        """The place asked for, or else the first there is."""
        ready = self.all()
        for place in ready:
            if place["id"] == wanted:
                return place
        return ready[0] if ready else None


def usb_drives():
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        for letter in string.ascii_uppercase:
            root = letter + ":\\"
            kind = kernel.GetDriveTypeW(root)
            if letter + ":" == os.environ.get("SystemDrive", "C:").upper() or not os.path.isdir(root):
                continue
            if kind == 2:           # a USB stick
                yield "USB drive " + letter, root
            elif kind == 3:         # a hard drive, and Windows doesn't say here if it's on USB
                yield "Drive " + letter, root
        return
    for top in ("/media", "/run/media", "/Volumes"):
        for depth in ("*", "*/*"):
            for path in sorted(Path(top).glob(depth)) if os.path.isdir(top) else []:
                try:
                    if path.is_mount() and os.stat(path).st_dev != os.stat("/").st_dev:
                        yield "USB drive " + path.name, str(path)
                except OSError:
                    pass


# ---------- Sharing videos, music and photos ----------
# The app's Network tab understands media servers (DLNA), so this is a small one.

MEDIA = {
    "mp4": "video/mp4", "m4v": "video/x-m4v", "mov": "video/quicktime", "mkv": "video/x-matroska", "webm": "video/webm",
    "mp3": "audio/mpeg", "m4a": "audio/mp4", "aac": "audio/aac", "flac": "audio/flac", "ogg": "audio/ogg", "wav": "audio/wav",
    "aif": "audio/x-aiff", "aiff": "audio/x-aiff", "mka": "audio/x-matroska",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif", "bmp": "image/bmp", "webp": "image/webp",
    # A Roku can't play these. They're listed so that the app can say so.
    "avi": "video/x-msvideo", "wmv": "video/x-ms-wmv", "mpg": "video/mpeg", "mpeg": "video/mpeg", "flv": "video/x-flv", "wma": "audio/x-ms-wma",
}
SERVER_KIND = "urn:schemas-upnp-org:device:MediaServer:1"
FOLDERS_KIND = "urn:schemas-upnp-org:service:ContentDirectory:1"
SSDP = ("239.255.255.250", 1900)


def media_type(name):
    return MEDIA.get(name.rpartition(".")[2].lower(), "") if "." in name else ""


def private(name, stat):
    """Hidden and system things stay out of sight, and so do recordings under way."""
    return name.startswith((".", "$")) or name == "System Volume Information" or bool(getattr(stat, "st_file_attributes", 0) & 6)


def home_folders():
    """Videos, Music and Pictures, wherever they've been moved to."""
    if os.name == "nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                for name, value in (("Videos", "My Video"), ("Music", "My Music"), ("Pictures", "My Pictures")):
                    try:
                        yield name, os.path.expandvars(winreg.QueryValueEx(key, value)[0])
                    except OSError:
                        pass
        except OSError:
            pass
    for name in ("Videos", "Movies", "Music", "Pictures"):
        yield name, str(Path.home() / name)


class Shares:
    """What the Network tab can see. A folder or file is known by its share and the path within it."""

    def __init__(self, places, more, on=True):
        self.places, self.more, self.on = places, more, on

    def roots(self):
        found, taken = {}, []
        if not self.on:
            return found
        for name, path in [*self.more, *home_folders(), *self.places.given, *usb_drives()]:
            try:
                real = os.path.realpath(path)
                if name in found or not os.path.isdir(real) or any(os.path.normcase(real) == t for t in taken):
                    continue
            except OSError:
                continue
            found[name] = real
            taken.append(os.path.normcase(real))
        return found

    @staticmethod
    def token(parts):
        return base64.urlsafe_b64encode(json.dumps(parts).encode()).decode().rstrip("=")

    @staticmethod
    def within(path, root):
        path, root = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([path, root]) == root

    def find(self, token):
        """The real path of something shared, or None. Nothing outside a share can be reached."""
        try:
            parts = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
            if not isinstance(parts, list) or not parts or not all(isinstance(p, str) for p in parts):
                return None
            path = root = self.roots().get(parts[0])
            if not root:
                return None
            for name in parts[1:]:
                if name in ("", ".", "..") or re.search(r'[/\x00]' if os.name != "nt" else r'[\\/:*?"<>|\x00-\x1f]', name):
                    return None
                path = os.path.join(path, name)
                if private(name, os.stat(path)):
                    return None
            return (parts, os.path.realpath(path)) if self.within(path, root) else None
        except (ValueError, OSError):
            return None

    def look(self, token):
        """What's in a folder, as (name, token, media type or "" for a folder, size)."""
        if token == "0":
            return [(name, self.token([name]), "", 0) for name in self.roots()]
        found = self.find(token)
        if not found:
            return None
        parts, folder = found
        rows = []
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        stat = entry.stat()
                        if private(entry.name, stat) or (entry.is_symlink() and not self.within(entry.path, folder)):
                            continue
                        if entry.is_dir():
                            rows.append((entry.name, self.token(parts + [entry.name]), "", 0))
                        elif media_type(entry.name):
                            rows.append((entry.name, self.token(parts + [entry.name]), media_type(entry.name), stat.st_size))
                    except OSError:
                        continue
        except OSError:
            return None
        return sorted(rows, key=lambda r: (r[2] != "", r[0].lower()))


def xml_text(text):
    return escape(re.sub(r"[\x00-\x1f\ufffe\uffff]", " ", text), {'"': "&quot;"})


def server_name():
    return "HOSS.TV on " + (socket.gethostname().split(".")[0] or "this computer")


def server_id():
    node = uuid.getnode()
    if node >> 40 & 1:
        node = 0            # made up, and different every time
    return "uuid:" + str(uuid.uuid5(uuid.NAMESPACE_DNS, "%s.%x.hosstv" % (socket.gethostname(), node)))


def describe():
    return ("""<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><specVersion><major>1</major><minor>0</minor></specVersion>
<device><deviceType>%s</deviceType><friendlyName>%s</friendlyName><manufacturer>HOSS.TV</manufacturer><modelName>HOSS.TV recorder</modelName>
<UDN>%s</UDN><serviceList><service><serviceType>%s</serviceType><serviceId>urn:upnp-org:serviceId:ContentDirectory</serviceId>
<SCPDURL>/dlna/folders.xml</SCPDURL><controlURL>/dlna/folders</controlURL><eventSubURL></eventSubURL></service></serviceList></device></root>"""
            % (SERVER_KIND, xml_text(server_name()), server_id(), FOLDERS_KIND))


def browse(shares, body, address):
    """Answers a media player asking what's in a folder. None if there's no such folder."""
    def said(name, fallback):
        found = re.search(r"<%s(?:\s[^>]*)?>([^<]*)</%s>" % (name, name), body)
        return unescape(found[1].strip(), {"&#39;": "'", "&quot;": '"'}) if found else fallback
    token = said("ObjectID", "0")
    rows = shares.look(token)
    if rows is None:
        return None
    start, count = max(whole(said("StartingIndex", 0)), 0), whole(said("RequestedCount", 0))
    page = rows[start:start + (min(count, 500) if count > 0 else 500)]
    listing = []
    for name, ident, kind, size in page:
        title = name.rpartition(".")[0] if kind else name
        if not kind:
            listing.append('<container id="%s" parentID="%s" restricted="1"><dc:title>%s</dc:title>'
                           '<upnp:class>object.container.storageFolder</upnp:class></container>' % (ident, xml_text(token), xml_text(title)))
            continue
        what = {"video": "videoItem", "audio": "audioItem.musicTrack", "image": "imageItem.photo"}[kind.split("/")[0]]
        listing.append('<item id="%s" parentID="%s" restricted="1"><dc:title>%s</dc:title><upnp:class>object.item.%s</upnp:class>'
                       '<res protocolInfo="http-get:*:%s:*" size="%d">http://%s/dlna/file/%s.%s</res></item>'
                       % (ident, xml_text(token), xml_text(title), what, kind, size, xml_text(address), ident, name.rpartition(".")[2].lower()))
    didl = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">%s</DIDL-Lite>' % "".join(listing))
    return ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:BrowseResponse xmlns:u="%s"><Result>%s</Result>'
            '<NumberReturned>%d</NumberReturned><TotalMatches>%d</TotalMatches><UpdateID>1</UpdateID></u:BrowseResponse></s:Body></s:Envelope>'
            % (FOLDERS_KIND, escape(didl), len(page), len(rows)))


def answer_searches(port):
    """Replies when a media player on the home network calls out for media servers."""
    try:
        ears = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        ears.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            ears.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        ears.bind(("", SSDP[1]))
    except OSError as e:
        return log("Other players may not see the shared folders:", e)
    for mine in {"0.0.0.0", home_address()}:
        try:
            ears.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(SSDP[0]) + socket.inet_aton(mine))
        except OSError:
            pass
    while True:
        try:
            data, sender = ears.recvfrom(4096)
            text = data.decode("latin-1")
            who = ipaddress.ip_address(sender[0])
            if not text.startswith("M-SEARCH") or SERVER_KIND not in text or not (who.is_private or who.is_loopback):
                continue
            ears.sendto(("HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\nEXT:\r\nLOCATION: http://%s:%d/dlna/server.xml\r\n"
                         "SERVER: HOSS.TV UPnP/1.0 recorder/%d\r\nST: %s\r\nUSN: %s::%s\r\n\r\n"
                         % (home_address(sender[0]), port, VERSION, SERVER_KIND, server_id(), SERVER_KIND)).encode(), sender)
        except (OSError, ValueError):
            time.sleep(0.2)


# ---------- Where each video was left off ----------

class Marks:
    """{video: [seconds in, when that was]}. The newest from any Roku wins; 0 means finished."""

    def __init__(self, memory):
        self.memory, self.lock = Path(memory), threading.Lock()
        saved = read_json(memory, {})
        self.marks = {k: v for k, v in saved.items() if isinstance(v, list) and len(v) == 2 and all(isinstance(n, int) for n in v)}
        self.edition = new_id()    # changes whenever they do

    def merge(self, ask):
        """Takes in one Roku's places. Its clock may differ from this one, so it sends its time too."""
        items, now = ask.get("items"), int(time.time())
        if not isinstance(items, dict):
            return False, "That request made no sense."
        ahead = now - whole(ask.get("now"), now)
        with self.lock:
            changed, before = False, self.edition
            for ident, mark in items.items():
                if not isinstance(mark, list) or len(mark) != 2 or not 0 < len(ident) <= 400:
                    continue
                at, when = min(max(whole(mark[0]), 0), 10 ** 6), whole(mark[1])
                when = max(min(when + ahead, now), 1) if when > 1 else 1
                ident = ident.lower()
                if ident not in self.marks or when > self.marks[ident][1]:
                    changed = changed or self.marks.get(ident, [0])[0] != at
                    self.marks[ident] = [at, when]
            if len(self.marks) > MARKS:
                self.marks = dict(sorted(self.marks.items(), key=lambda m: m[1][1])[-MARKS:])
            if changed:
                self.edition = new_id()
                write_json(self.memory, self.marks)
            return True, "Saved.", {"before": before, "edition": self.edition}

    def forget(self, ident):
        with self.lock:
            if self.marks.pop(ident, None):
                write_json(self.memory, self.marks)

    def all(self):
        with self.lock:
            return {"app": "HOSS.TV recorder", "now": int(time.time()), "edition": self.edition, "items": dict(self.marks)}


# ---------- What's on ----------

class Guide:
    """The TV listings the app shows, for recording every episode of a show."""

    def __init__(self, address):
        self.address, self.shows, self.made = address, {}, 0

    def refresh(self):
        try:
            with urllib.request.urlopen(urllib.request.Request(self.address, headers={"User-Agent": AGENT}), timeout=30) as reply:
                found = json.loads(reply.read(20 * MB))
            made, shows = whole(found["made"]), found["shows"]
            if made > 0 and isinstance(shows, dict):
                self.made, self.shows = made, shows
                return True
        except Exception as e:
            log("Couldn't get the TV listings:", e)
        return False

    def airings(self, channel_id, title):
        """[(start, finish, episode, key)] and the time the listings run to. The key tells a
        repeat from a new episode; it's "" when the listings don't say which episode it is."""
        found, until = [], 0
        for line in str(self.shows.get(channel_id, "")).split("\n"):
            part = line.split("\t")
            if len(part) < 3:
                continue
            start = self.made + whole(part[0]) * 60
            finish = until = start + whole(part[1]) * 60
            if finish > start and part[2].casefold() == title.casefold():
                episode = part[3] if len(part) > 3 else ""
                key = part[4] if len(part) > 4 else episode
                found.append((start, finish, episode, key.casefold()))
        return found, until


# ---------- Checking that the channels load ----------

def why_not(url, deep=0):
    """"" if a channel's stream loads, all the way to some video. Otherwise, what went wrong."""
    try:
        if not re.match(r"https?://", url):
            return "The address isn't right."
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT}), timeout=20) as reply:
            data, url = reply.read(2 * MB if deep < 3 else 4000), reply.geturl()
    except urllib.error.HTTPError as e:
        return "The station's server said no (%d)." % e.code
    except Exception:
        return "The station's server didn't answer."
    if not data:
        return "The stream is empty."
    text = data.decode("utf-8", "replace").lstrip("\ufeff").lstrip()
    if deep >= 3:
        return ""
    if not text.startswith("#EXTM3U"):
        return "That's a web page, not a stream." if text[:200].lower().lstrip().startswith(("<!doctype", "<html")) else ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    links = [line for line in lines if not line.startswith("#")]
    if not links:
        return "The station isn't sending any video."
    if "#EXT-X-STREAM-INF" in text:         # a choice of qualities: any one will do
        return why_not(urllib.parse.urljoin(url, links[0]), deep + 1) if deep < 2 else "The address goes in circles."
    return why_not(urllib.parse.urljoin(url, links[-1]), 3)


class Checker:
    """Tries every channel now and then, so the app can show which ones aren't loading."""
    EVERY = {"6h": 6 * 3600, "daily": 86400, "weekly": 7 * 86400, "off": 0}
    PAUSE = 60          # before trying a second time

    def __init__(self, folder, lineup, look=why_not):
        self.lineup, self.look, self.lock = lineup, look, threading.Lock()
        self.memory, self.settings = Path(folder, ".checks.json"), Path(folder, ".settings.json")
        self.every = read_json(self.settings, {}).get("check", "daily")
        if self.every not in self.EVERY:
            self.every = "daily"
        found = read_json(self.memory, {})
        self.last, self.count = whole(found.get("last")), whole(found.get("count"))
        self.down = found["down"] if isinstance(found.get("down"), dict) else {}
        self.running, self.done, self.again, self.note = False, 0, 0, ""

    def due(self):
        """When to check next. Daily and weekly ones are at about 4 in the morning."""
        if not self.EVERY[self.every]:
            return 0
        if self.again:
            return self.again
        if not self.last or self.every == "6h":
            return self.last + self.EVERY["6h"] if self.last else 1
        day = datetime.datetime.fromtimestamp(self.last + (6 * 86400 if self.every == "weekly" else 0))
        at = day.replace(hour=4, minute=0, second=0, microsecond=0)
        return int((at if at > day else at + datetime.timedelta(days=1)).timestamp())

    def set(self, every):
        if every not in self.EVERY:
            return False, "That isn't one of the choices."
        self.every = every
        write_json(self.settings, {"check": every})
        return True, {"off": "Channels won't be checked.", "6h": "Checking every 6 hours."}.get(every, "Checking %s." % ("every week" if every == "weekly" else "every day"))

    def start(self):
        with self.lock:
            if self.running:
                return True, "Already checking."
            self.running, self.done = True, 0
        threading.Thread(target=self.go, daemon=True).start()
        return True, "Checking every channel. It takes a few minutes."

    def go(self):
        try:
            self.check()
        except Exception as e:
            log("Couldn't check the channels:", repr(e))
            self.again, self.note = int(time.time()) + 3600, "The last check couldn't finish."
        finally:
            self.running = False

    def channels(self):
        with urllib.request.urlopen(urllib.request.Request(self.lineup, headers={"User-Agent": AGENT}), timeout=30) as reply:
            return {c["id"]: c for c in json.loads(reply.read(20 * MB))["channels"] if c.get("live_url")}

    def try_all(self, channels):
        """{id: what went wrong} for those that don't load."""
        def one(c):
            wrong = self.look(c["live_url"])
            self.done += 1
            return c["id"], wrong
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            return {ident: wrong for ident, wrong in pool.map(one, channels) if wrong}

    def check(self):
        channels = self.channels()
        self.count = len(channels)
        log("Checking", self.count, "channels")
        wrong = self.try_all(channels.values())
        if wrong:
            time.sleep(self.PAUSE)
            wrong = self.try_all([channels[i] for i in wrong])
        now = int(time.time())
        if len(wrong) * 2 > self.count:         # more likely the internet here than all of them
            self.again, self.note = now + 3600, "Most channels didn't load, so your internet may have been down. It will try again."
            log("Most channels didn't load, so trying again in an hour")
            return
        self.again, self.note, self.last = 0, "", now
        self.down = {i: {"name": channels[i]["name"], "why": why, "since": self.down.get(i, {}).get("since", now)} for i, why in wrong.items()}
        self.save()
        log("%d of %d channels load. Not loading: %s" % (self.count - len(wrong), self.count, ", ".join(d["name"] for d in self.down.values()) or "none"))

    def try_down(self):
        """The ones that weren't loading get another look every hour."""
        channels = self.channels()
        wrong = self.try_all([channels[i] for i in self.down if i in channels])
        if len(wrong) < len(self.down):
            self.down = {i: d for i, d in self.down.items() if i in wrong}
            self.save()

    def save(self):
        write_json(self.memory, {"last": self.last, "count": self.count, "down": self.down})

    def run(self):
        looked = time.time()
        time.sleep(30)
        while True:
            now = time.time()
            due = self.due()
            if due and now >= due and not self.running:
                self.start()
            elif self.down and due and now > looked + 3600 and not self.running:
                looked = now
                try:
                    self.try_down()
                except Exception as e:
                    log("Couldn't look at the channels again:", repr(e))
            time.sleep(20)

    def report(self):
        """For the app."""
        return {"every": self.every, "last": self.last, "next": self.due(), "running": self.running, "done": min(self.done, self.count), "count": self.count,
                "note": self.note, "down": [{"id": i, "name": d["name"], "why": d["why"], "since": d["since"]} for i, d in list(self.down.items())]}


# ---------- Recording ----------

class Recorder:
    def __init__(self, places, ffmpeg, lineup, memory, guide=None, marks=None):
        self.places, self.ffmpeg, self.lineup, self.memory = places, ffmpeg, lineup, Path(memory)
        self.guide, self.marks = guide, marks
        self.served = 0         # when a video was last being sent to a Roku
        self.lock = threading.RLock()
        self.items = {}
        self.stops = {}         # id: an Event that ends that recording early
        self.wanted = {}        # id: how long to keep the parts of a finished one
        self.items = {r["id"]: r for r in read_json(self.memory, []) if isinstance(r, dict) and "id" in r}
        # Shows to record every episode of: {id: {title, channel_id, seen, skipped, keep, ...}}
        self.series = {s["id"]: s for s in read_json(self.memory.with_name(".series.json"), []) if isinstance(s, dict) and "id" in s}

    def save(self):
        with self.lock:
            write_json(self.memory, list(self.items.values()))

    def save_series(self):
        with self.lock:
            write_json(self.memory.with_name(".series.json"), list(self.series.values()))

    def change(self, item, **news):
        with self.lock:
            item.update(news)
            self.save()

    # What the app can ask for. Each returns (worked, message).

    def add(self, ask):
        url = str(ask.get("url", ""))
        if not re.match(r"https?://[^\s]+$", url):
            return False, "That channel can't be recorded."
        now = int(time.time())
        start, finish = whole(ask.get("start")), whole(ask.get("finish"))
        start = max(start, now)
        if finish <= start:
            return False, "That show is already over."
        if finish - start > LONGEST or start > now + 14 * 86400:
            return False, "That's too long, or too far ahead."
        title = str(ask.get("title") or ask.get("channel") or "Recording")[:200]
        with self.lock:
            for r in self.items.values():
                if r["url"] == url and r["status"] in (WAITING, RECORDING) and r["title"] == title and r["finish"] == finish:
                    return True, "Already set to record."
            ident = new_id()
            self.items[ident] = {
                "id": ident, "url": url, "title": title, "episode": str(ask.get("episode") or "")[:200],
                "channel": str(ask.get("channel") or "")[:80], "channel_id": str(ask.get("channel_id") or "")[:80],
                "start": start, "finish": finish, "place": str(ask.get("place") or "")[:200],
                "status": WAITING, "note": "", "file": "", "size": 0, "seconds": 0,
            }
            self.save()
        log("Set to record:", title)
        return True, "Recording now." if start <= now + EARLY else "Set to record."

    def follow(self, ask):
        """Records every episode of a show on one channel, from now on."""
        title, channel_id, url = (str(ask.get(k) or "")[:n] for k, n in (("title", 200), ("channel_id", 80), ("url", 4000)))
        if not title or not channel_id or not re.match(r"https?://[^\s]+$", url):
            return False, "That show can't be recorded."
        with self.lock:
            for s in self.series.values():
                if s["channel_id"] == channel_id and s["title"].casefold() == title.casefold() and not s.get("ended"):
                    return True, "Already recording every episode."
            before = next((s for s in self.series.values() if s["channel_id"] == channel_id and s["title"].casefold() == title.casefold()), None)
            ident = before["id"] if before else new_id()
            rule = self.series[ident] = {
                "id": ident, "title": before["title"] if before else title, "channel_id": channel_id, "channel": str(ask.get("channel") or "")[:80], "url": url,
                "place": str(ask.get("place") or "")[:200], "keep": 0,
                "seen": before["seen"] if before else [], "skipped": []}
            for r in self.items.values():       # any set up one by one belong to it now
                if self.same_show(r, rule):
                    r["series"] = ident
                    if r["status"] == DONE and r.get("key") and r["key"] not in rule["seen"]:
                        rule["seen"].append(r["key"])
            self.save()
            self.save_series()
        log("Set to record every episode of", title, "on", rule["channel"])
        if not self.guide.made:
            self.guide.refresh()
        self.plan()
        count = sum(r.get("series") == ident and r["status"] in (WAITING, RECORDING) for r in list(self.items.values()))
        return True, "Recording every episode. %s so far." % (count or "None listed") if count != 1 else "Recording every episode. 1 so far."

    def unfollow(self, ident):
        with self.lock:
            if ident not in self.series:
                return False, "That show isn't there any more."
            self.series[ident]["ended"] = True          # what it has stays together
            for r in list(self.items.values()):
                if r.get("series") == ident and r["status"] == WAITING:
                    del self.items[r["id"]]
            self.forget_ended()
            self.save()
            self.save_series()
        return True, "No more episodes will be recorded. The ones you have are kept."

    def forget_ended(self):
        """A show that isn't being followed any more goes once nothing is left of it."""
        used = {r.get("series") for r in self.items.values()}
        gone = [s["id"] for s in self.series.values() if s.get("ended") and s["id"] not in used]
        for ident in gone:
            del self.series[ident]
        if gone:
            self.save_series()

    def keep(self, ident, count):
        with self.lock:
            if ident not in self.series:
                return False, "That show isn't there any more."
            self.series[ident]["keep"] = max(whole(count), 0)
            self.save_series()
        self.plan()
        return True, "Keeping the newest %d." % whole(count) if whole(count) > 0 else "Keeping every episode."

    @staticmethod
    def same_show(item, rule):
        return item["channel_id"] == rule["channel_id"] and item["title"].casefold() == rule["title"].casefold()

    @staticmethod
    def overlaps(start, finish, other_start, other_finish):
        """Whether two times are the same showing, though the listings may have moved it a little."""
        shared = min(finish, other_finish) - max(start, other_start)
        return shared * 2 > min(finish - start, other_finish - other_start)

    def plan(self):
        """Sets the coming episodes of every followed show to record, and drops any that moved."""
        now = int(time.time())
        with self.lock:
            changed = False
            for rule in self.series.values():
                if rule.get("ended"):
                    continue
                rule["skipped"] = [s for s in rule["skipped"] if s[1] > now - 86400]
                airings, until = self.guide.airings(rule["channel_id"], rule["title"]) if self.guide else ([], 0)
                mine = [r for r in self.items.values() if self.same_show(r, rule)]
                wanted, coming = [], {r["key"] for r in mine if r.get("key") and r["status"] in (RECORDING, FINISHING)}
                for start, finish, episode, key in airings:
                    if finish <= now or (start <= now and finish < now + 300):
                        continue
                    if any(self.overlaps(start, finish, *s) for s in rule["skipped"]) or key and (key in rule["seen"] or key in coming):
                        continue
                    if key:
                        coming.add(key)
                    wanted.append((start, finish, episode, key))
                for r in mine:      # the listings now have it at another time, or not at all
                    if r.get("series") == rule["id"] and r["status"] == WAITING and now + EARLY < r["start"] < until \
                            and (r["start"], r["finish"]) not in [w[:2] for w in wanted]:
                        del self.items[r["id"]]
                        changed = True
                mine = [r for r in mine if r["id"] in self.items]
                for start, finish, episode, key in wanted:
                    if any(self.overlaps(start, finish, r["start"], max(r["finish"], r["start"] + 1)) for r in mine):
                        continue
                    ident = new_id()
                    self.items[ident] = {
                        "id": ident, "url": rule["url"], "title": rule["title"], "episode": episode[:200], "channel": rule["channel"],
                        "channel_id": rule["channel_id"], "start": start, "finish": finish, "place": rule["place"], "status": WAITING,
                        "note": "", "file": "", "size": 0, "seconds": 0, "series": rule["id"], "key": key}
                    changed = True
            # Episodes that were missed don't need to be listed for ever.
            for r in list(self.items.values()):
                if r["status"] == FAILED and r.get("series") and r["finish"] < now - 2 * 86400:
                    del self.items[r["id"]]
                    changed = True
            if changed:
                self.forget_ended()
                self.save()
            extra = []
            for rule in self.series.values():
                done = sorted((r for r in self.items.values() if r.get("series") == rule["id"] and r["status"] == DONE), key=lambda r: -r["start"])
                extra += done[rule["keep"]:] if rule["keep"] and not rule.get("ended") else []
        for r in extra:
            if self.wanted.get(r["id"], 0) < now:       # nobody is watching it
                self.delete(r["id"])

    def skip(self, item):
        """Don't take up this showing of a followed show again."""
        rule = self.series.get(item.get("series", ""))
        if rule and item["finish"] > time.time():
            rule["skipped"].append([item["start"], item["finish"]])
            self.save_series()

    def followed(self):
        """The followed shows, for the app."""
        with self.lock:
            out = []
            for s in self.series.values():
                mine = [r for r in self.items.values() if r.get("series") == s["id"]]
                out.append({"id": s["id"], "title": s["title"], "channel": s["channel"], "channel_id": s["channel_id"], "keep": s["keep"],
                            "ended": bool(s.get("ended")),
                            "next": min((r["start"] for r in mine if r["status"] == WAITING), default=0),
                            "recorded": sum(r["status"] == DONE for r in mine)})
            return out

    def stop(self, ident):
        """Drops one that hasn't begun. One under way ends now, and is kept."""
        with self.lock:
            item = self.items.get(ident)
            if not item:
                return False, "That recording isn't there any more."
            self.skip(item)
            if item["status"] == WAITING:
                del self.items[ident]
                self.save()
                return True, "Won't be recorded."
            if ident in self.stops:
                self.stops[ident].set()
                self.change(item, status=FINISHING)
                return True, "Stopped. What was recorded so far is kept."
        return False, "That one has already finished."

    def delete(self, ident):
        with self.lock:
            item = self.items.get(ident)
            if not item:
                return False, "That recording isn't there any more."
            if item["status"] in (RECORDING, FINISHING):
                return False, "Stop it first, then delete it once it's finished."
            for path in (item["file"], item.get("parts", "")):
                try:
                    if path and os.path.isdir(path):
                        shutil.rmtree(path)
                    elif path:
                        os.remove(path)
                except FileNotFoundError:
                    pass
                except OSError as e:
                    return False, "Couldn't delete the file: %s" % (e.strerror or e)
            if item["file"] and os.path.basename(os.path.dirname(item["file"])) != FOLDER:
                try:
                    os.rmdir(os.path.dirname(item["file"]))     # only if that was the show's last one
                except OSError:
                    pass
            self.skip(item)
            del self.items[ident]
            self.forget_ended()
            self.save()
        if self.marks:
            self.marks.forget("dvr:" + ident)
        log("Deleted:", item["title"])
        return True, "Deleted."

    def listing(self):
        with self.lock:
            rows = [dict(r) for r in self.items.values()]
        shown = []
        for r in rows:
            row = {k: r[k] for k in ("id", "title", "episode", "channel", "channel_id", "start", "finish", "status", "note", "size", "seconds")}
            row["play"], row["format"] = "", ""
            row["series"] = r.get("series", "") if r.get("series", "") in self.series else ""
            if r["status"] == DONE and r["file"] and os.path.exists(r["file"]):
                row["play"], row["format"] = "/hoss/file/%s.mp4" % r["id"], "mp4"
            elif r["status"] == DONE and not r["file"] and os.path.exists(os.path.join(r.get("parts", ""), "index.m3u8")):
                row["play"], row["format"] = "/hoss/parts/%s/index.m3u8" % r["id"], "hls"
            elif r["status"] == DONE:
                row["note"] = "The file isn't there. Is its drive plugged in?"
            elif r["status"] == RECORDING and r["size"] > 0:
                row["play"], row["format"] = "/hoss/parts/%s/index.m3u8" % r["id"], "hls"
            shown.append(row)
        return shown

    # The work itself.

    def run(self):
        """Picks up where it left off, then watches the clock."""
        for item in list(self.items.values()):
            if item["status"] in (RECORDING, FINISHING):
                if item["status"] == RECORDING and item["finish"] + LATE > time.time() + 10:
                    self.launch(item)
                else:
                    threading.Thread(target=self.finish, args=(item,), daemon=True).start()
        looked = planned = 0
        while True:
            now = time.time()
            if (self.series or not self.guide.made) and now > looked + 1200:
                looked, planned = now, 0
                threading.Thread(target=self.guide.refresh, daemon=True).start()
            if self.series and now > planned + 60:
                planned = now
                try:
                    self.plan()
                except Exception as e:      # recording what's already set matters more
                    log("Trouble planning ahead:", repr(e))
            with self.lock:
                due = [r for r in self.items.values() if r["status"] == WAITING and r["start"] - EARLY <= now]
            for item in sorted(due, key=lambda r: (bool(r.get("series")), r["start"])):
                if item["finish"] <= now:
                    self.change(item, status=FAILED, note="The recorder wasn't running at the time.")
                elif len(self.stops) < AT_ONCE:
                    self.launch(item)
                else:
                    item["note"] = "Waiting. %d others are recording." % AT_ONCE
            self.tidy()
            self.file_away()
            time.sleep(2)

    def tidy(self):
        """Deletes the parts of recordings that are one file now, once nobody is watching them."""
        for item in list(self.items.values()):
            if item["status"] == DONE and item["file"] and item.get("parts") and self.wanted.get(item["id"], 0) < time.time():
                shutil.rmtree(item["parts"], ignore_errors=True)
                self.wanted.pop(item["id"], None)
                self.change(item, parts="")

    @staticmethod
    def show_folder(folder, rule):
        return os.path.join(folder, file_name(rule["title"]))

    @staticmethod
    def episode_name(item, rule):
        """Such as "Bones - S05E19 - The Rocker in the Rinse Cycle"."""
        number = re.fullmatch(r"(\d{1,3})\.(\d{1,4})", item.get("key", ""))
        code = "S%02dE%02d" % (int(number[1]), int(number[2])) if number else ""
        called = "" if re.fullmatch(r"S\d+ E\d+", item["episode"]) else item["episode"]
        return file_name(" - ".join(x for x in (rule["title"], code, called) if x))

    @staticmethod
    def unused(folder, name):
        target = os.path.join(folder, name + ".mp4")
        for n in range(2, 100):
            if not os.path.exists(target):
                break
            target = os.path.join(folder, "%s (%d).mp4" % (name, n))
        return target

    def file_away(self):
        """Moves episodes recorded earlier into their show's folder, once nobody is watching them."""
        for item in list(self.items.values()):
            rule = self.series.get(item.get("series", ""))
            if not rule or item["status"] != DONE or not item["file"] or self.wanted.get(item["id"], 0) > time.time():
                continue
            folder = os.path.dirname(item["file"])
            if os.path.basename(folder) != FOLDER or not os.path.exists(item["file"]):
                continue
            when = datetime.datetime.fromtimestamp(item["start"]).strftime("%Y-%m-%d %H%M")
            home = self.show_folder(folder, rule)
            try:
                os.makedirs(home, exist_ok=True)
                target = self.unused(home, self.episode_name(item, rule) + " " + when)
                os.replace(item["file"], target)
            except OSError:
                self.wanted[item["id"]] = time.time() + 600     # in use, so try again later
                continue
            self.change(item, file=target)

    def idle(self):
        """Whether nobody would notice a restart just now."""
        now = time.time()
        with self.lock:
            return not self.stops and now > self.served + 600 and not any(
                r["status"] in (RECORDING, FINISHING) or r["status"] == WAITING and r["start"] < now + 900 for r in self.items.values())

    def launch(self, item):
        with self.lock:
            self.stops[item["id"]] = threading.Event()
            self.change(item, status=RECORDING, note="")
        threading.Thread(target=self.record, args=(item,), daemon=True).start()

    def address(self, item):
        """Stations move their streams, so look the channel up again first."""
        try:
            with urllib.request.urlopen(urllib.request.Request(self.lineup, headers={"User-Agent": AGENT}), timeout=15) as r:
                for ch in json.load(r)["channels"]:
                    if ch.get("id") == item["channel_id"] and re.match(r"https?://", ch.get("live_url", "")):
                        return ch["live_url"]
        except Exception:
            pass
        return item["url"]

    def record(self, item):
        stop = self.stops[item["id"]]
        try:
            self.capture(item, stop)
        except Exception as e:
            log("Trouble recording", item["title"], repr(e))
            item["note"] = "The recording stopped early: %s" % e
        try:
            self.finish(item)
        finally:
            with self.lock:
                self.stops.pop(item["id"], None)

    def capture(self, item, stop):
        parts = item.get("parts")
        if not (parts and os.path.isdir(parts)):
            place = self.places.pick(item["place"])
            if not place:
                item["note"] = "There's nowhere to save to. Is the drive plugged in?"
                return
            spare = SPARE
            if item.get("series"):
                spare = max(SPARE, min(SERIES_SPARE, shutil.disk_usage(place["path"]).total // 10))
            if place["free"] < spare:
                item["note"] = "%s is nearly full." % place["name"]
                return
            if item["place"] and place["id"] != item["place"]:
                item["note"] = "Saved to %s, as the place you picked wasn't there." % place["name"]
            parts = os.path.join(place["path"], FOLDER, ".recording-" + item["id"])
            os.makedirs(parts, exist_ok=True)
            self.change(item, parts=parts)
        url, until, tries = self.address(item), item["finish"] + LATE, 0
        log("Recording", item["title"], "from", item["channel"])
        while time.time() < until and not stop.is_set():
            if tries:
                stop.wait(min(5 * tries, 30))
                if tries % 3 == 0:
                    url = self.address(item)
            tries += 1
            if time.time() >= until or stop.is_set():
                break
            before = folder_size(parts)
            self.one_go(item, stop, url, parts, until)
            if folder_size(parts) > before:
                tries = 1
            if shutil.disk_usage(parts).free < LOWEST:
                item["note"] = "Stopped early, as the drive is full."
                break

    def one_go(self, item, stop, url, parts, until):
        """Runs ffmpeg until the show ends, it fails, or nothing new arrives."""
        command = [
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-user_agent", AGENT, "-rw_timeout", "20000000",
            # Only the web: a stream must never be able to point at files on this machine.
            "-protocol_whitelist", "http,https,tcp,tls,crypto,httpproxy",
            "-i", url, "-sn", "-dn", "-c", "copy", "-f", "hls", "-hls_time", "6", "-hls_list_size", "0",
            "-hls_playlist_type", "event", "-hls_flags", "append_list+temp_file",
            "-hls_segment_filename", os.path.join(parts, "part%06d.ts"), os.path.join(parts, "index.m3u8")]
        with open(os.path.join(parts, "log.txt"), "ab") as errors:
            job = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors, creationflags=NO_WINDOW,
                                   preexec_fn=end_with_parent if sys.platform == "linux" else None)
        size, moved = folder_size(parts), time.time()
        while job.poll() is None:
            stop.wait(2)
            now, latest = time.time(), folder_size(parts)
            if latest != size:
                size, moved = latest, now
                item["size"] = size
            full = shutil.disk_usage(parts).free < LOWEST
            if stop.is_set() or now >= until or full or now - moved > STALLED:
                break
        if job.poll() is None:
            try:
                job.communicate(b"q", timeout=15)       # lets it write the last part
            except (subprocess.TimeoutExpired, OSError):
                job.kill()
                job.wait()

    def finish(self, item):
        """Joins the parts into one MP4, which any player can open."""
        parts = item.get("parts", "")
        playlist = os.path.join(parts, "index.m3u8") if parts else ""
        if not playlist or not os.path.exists(playlist) or not any(Path(parts).glob("part*.ts")):
            if parts and os.path.isdir(parts):
                shutil.rmtree(parts, ignore_errors=True)
            self.change(item, status=FAILED, parts="", size=0, note=item["note"] or "The channel didn't come through.")
            log("Nothing recorded for", item["title"])
            return
        self.change(item, status=FINISHING)
        text = Path(playlist).read_text("utf-8")
        if "#EXT-X-ENDLIST" not in text:
            Path(playlist).write_text(text + "#EXT-X-ENDLIST\n", "utf-8")
        seconds = round(sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+)", text)))
        when = datetime.datetime.fromtimestamp(item["start"]).strftime("%Y-%m-%d %H%M")
        name = file_name(" - ".join(x for x in (item["title"], item["channel"]) if x)) + " " + when
        folder = os.path.dirname(parts)
        rule = self.series.get(item.get("series", ""))
        if rule:
            folder, name = self.show_folder(folder, rule), self.episode_name(item, rule) + " " + when
            os.makedirs(folder, exist_ok=True)
        target = self.unused(folder, name)
        making = os.path.join(parts, "whole.mp4")
        with open(os.path.join(parts, "log.txt"), "ab") as errors:
            made = subprocess.run([
                self.ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", playlist, "-c", "copy",
                "-movflags", "+faststart", making], stdout=subprocess.DEVNULL, stderr=errors, creationflags=NO_WINDOW).returncode == 0
        if made and os.path.getsize(making) > folder_size(parts, "part*.ts") * 0.6:
            os.replace(making, target)
            # Someone may be watching the parts, so they go later. See tidy().
            self.wanted[item["id"]] = max(self.wanted.get(item["id"], 0), time.time() + 60)
            self.change(item, status=DONE, file=target, size=os.path.getsize(target), seconds=seconds)
        else:
            # Keep the parts. The app can play them as they are.
            if os.path.exists(making):
                os.remove(making)
            self.change(item, status=DONE, file="", size=folder_size(parts), seconds=seconds)
        if rule and item.get("key") and seconds > (item["finish"] - item["start"]) * 0.6:
            with self.lock:         # got it, so leave its repeats alone
                rule["seen"] = [k for k in rule["seen"] if k != item["key"]][-2000:] + [item["key"]]
                self.save_series()
        log("Finished", item["title"])


def end_with_parent():
    """If the recorder is killed, Linux ends its ffmpeg too, so two never write to one folder."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)


def folder_size(folder, pattern="part*.ts"):
    total = 0
    for f in Path(folder).glob(pattern):
        try:
            total += f.stat().st_size
        except OSError:
            pass
    return total


# ---------- Talking to the app ----------

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "HOSS.TV-recorder"
    recorder = None
    shares = None
    checker = None
    timeout = 60

    def log_message(self, *args):
        pass

    def allowed(self):
        """Home network only. Checking the name used keeps web pages in a browser out."""
        client = ipaddress.ip_address(self.client_address[0].split("%")[0])
        client = getattr(client, "ipv4_mapped", None) or client
        if not (client.is_private or client.is_loopback or client.is_link_local):
            return False
        host = self.headers.get("Host", "").rsplit(":", 1)[0].strip("[]")
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return host == "localhost"

    def answer(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self.allowed():
            return self.answer(403, {"ok": False, "message": "Home network only."})
        path = urllib.parse.urlsplit(self.path).path
        if path == "/hoss/list":
            places = [{"id": p["id"], "name": p["name"], "free": p["free"] // MB} for p in self.recorder.places.all()]
            return self.answer(200, {"app": "HOSS.TV recorder", "version": VERSION, "places": places, "recordings": self.recorder.listing(),
                                     "series": self.recorder.followed(), "edition": self.recorder.marks.edition,
                                     "checks": self.checker.report()})
        if path == "/hoss/marks":
            return self.answer(200, self.recorder.marks.all())
        if path == "/":
            return self.answer(200, b"HOSS.TV recorder is running. Open the DVR tab in the app.\n", "text/plain")
        if path == "/dlna/server.xml" and self.shares.on:
            return self.answer(200, describe().encode("utf-8", "replace"), 'text/xml; charset="utf-8"')
        found = re.fullmatch(r"/dlna/file/([\w-]+)\.\w+", path)
        if found:
            shared = self.shares.find(found[1])
            kind = shared and media_type(shared[0][-1])
            return self.send_file(shared[1] if kind else "", kind)
        found = re.fullmatch(r"/hoss/file/([0-9a-f]+)\.mp4", path)
        if found:
            item = self.recorder.items.get(found[1])
            if item and self.command == "GET":
                self.recorder.wanted[found[1]] = time.time() + 3600     # don't clear it away meanwhile
            return self.send_file(item and item["file"], "video/mp4")
        found = re.fullmatch(r"/hoss/parts/([0-9a-f]+)/(index\.m3u8|part\d{6,}\.ts)", path)
        if found:
            item = self.recorder.items.get(found[1])
            parts = item and item.get("parts")
            if not parts:
                return self.answer(404, {"ok": False, "message": "Not found."})
            self.recorder.wanted[found[1]] = time.time() + 3600
            if found[2] != "index.m3u8":
                return self.send_file(os.path.join(parts, found[2]), "video/mp2t")
            try:
                text = Path(parts, "index.m3u8").read_text("utf-8")
            except OSError:
                return self.answer(404, {"ok": False, "message": "Not found."})
            # Always given as a finished show, so the Roku lets you pause, rewind and fast
            # forward all of it. The app asks again when it gets to the end.
            text = text.replace("#EXT-X-ENDLIST\n", "").replace("TYPE:EVENT", "TYPE:VOD") + "#EXT-X-ENDLIST\n"
            return self.answer(200, text.encode(), "application/vnd.apple.mpegurl")
        self.answer(404, {"ok": False, "message": "Not found."})

    def do_POST(self):
        if self.path == "/dlna/folders":
            return self.show_folder()
        # A web page can't send this header here without asking first, and it's never told yes.
        if not self.allowed() or self.headers.get("X-Hoss") != "1":
            self.close_connection = True
            return self.answer(403, {"ok": False, "message": "Not allowed."})
        size = whole(self.headers.get("Content-Length"))
        try:
            if not 0 < size <= (200000 if self.path == "/hoss/marks" else 20000):
                raise ValueError
            ask = json.loads(self.rfile.read(size))
            if not isinstance(ask, dict):
                raise ValueError
        except ValueError:
            self.close_connection = True
            return self.answer(400, {"ok": False, "message": "That request made no sense."})
        action = {"/hoss/record": lambda: self.recorder.add(ask),
                  "/hoss/stop": lambda: self.recorder.stop(str(ask.get("id"))),
                  "/hoss/follow": lambda: self.recorder.follow(ask),
                  "/hoss/unfollow": lambda: self.recorder.unfollow(str(ask.get("id"))),
                  "/hoss/keep": lambda: self.recorder.keep(str(ask.get("id")), ask.get("keep")),
                  "/hoss/checking": lambda: self.checker.set(str(ask.get("every"))),
                  "/hoss/checknow": lambda: self.checker.start(),
                  "/hoss/marks": lambda: self.recorder.marks.merge(ask),
                  "/hoss/delete": lambda: self.recorder.delete(str(ask.get("id")))}.get(self.path)
        if not action:
            return self.answer(404, {"ok": False, "message": "Not found."})
        ok, message, *more = action()
        self.answer(200, {"ok": ok, "message": message, **(more[0] if more else {})})

    def show_folder(self):
        size = whole(self.headers.get("Content-Length"))
        if not self.allowed() or not 0 < size <= 100000 or "xml" not in self.headers.get("Content-Type", ""):
            self.close_connection = True
            return self.answer(403, {"ok": False, "message": "Not allowed."})
        reply = browse(self.shares, self.rfile.read(size).decode("utf-8", "replace"), self.headers["Host"])
        if reply is None:
            return self.answer(500, b"No such folder.", "text/plain")
        self.answer(200, reply.encode("utf-8", "replace"), 'text/xml; charset="utf-8"')

    def send_file(self, path, kind):
        """Sends all of a file, or the part asked for, which is how players skip around."""
        try:
            f = open(path or "", "rb")
        except OSError:
            return self.answer(404, {"ok": False, "message": "Not found."})
        with f:
            size = os.fstat(f.fileno()).st_size
            first, last, code = 0, size - 1, 200
            asked = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
            if asked and (asked[1] or asked[2]):
                if asked[1]:
                    first, last = int(asked[1]), min(int(asked[2] or size), size - 1)
                else:
                    first = max(size - int(asked[2]), 0)
                if first > last:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                code = 206
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(last - first + 1))
            if code == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (first, last, size))
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(first)
            left = last - first + 1
            try:
                while left > 0:
                    chunk = f.read(min(left, 256 * 1024))
                    if not chunk:
                        self.close_connection = True
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
                    self.recorder.served = time.time()
            except OSError:
                self.close_connection = True        # the player moved on


def home_address(toward="192.0.2.1"):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect((toward, 9))                  # sends nothing
            return s.getsockname()[0]
        except OSError:
            return "this machine's address"


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, "reuse" would let two recorders share the port, and each get half the messages.
    allow_reuse_address = os.name != "nt"


# ---------- Running in the background ----------

def keep_running(arguments):
    """Runs the recorder as a second process, and starts it again whenever it stops."""
    me = Path(__file__).resolve()
    before = me.with_name("hoss_recorder.before.py")
    record = me.with_name("recorder.log")
    fresh, pause = False, 5
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    python = Path(sys.executable)
    if os.name == "nt" and python.name.lower() == "pythonw.exe" and python.with_name("python.exe").exists():
        python = python.with_name("python.exe")     # the one Windows' firewall already knows
    while True:
        began = time.time()
        output = None
        if sys.stdout is None or os.name == "nt":
            if record.exists() and record.stat().st_size > 2 * MB:
                os.replace(record, str(record) + ".old")
            output = open(record, "ab")
        try:
            code = subprocess.call([str(python), "-u", str(me), "--kept", *arguments], stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                   creationflags=NO_WINDOW, preexec_fn=end_with_parent if sys.platform == "linux" else None)
        finally:
            if output:
                output.close()
        lasted = time.time() - began
        if code == UPDATED:
            fresh, pause = True, 5
            continue
        if fresh and lasted < 120 and before.exists():      # the new one doesn't work here
            shutil.copyfile(me, me.with_name("hoss_recorder.bad.py"))
            os.replace(before, me)
            fresh, pause = False, 5
            continue
        pause = 5 if lasted > 600 else min(pause * 2, 300)
        time.sleep(pause)


def keep_updated(recorder):
    """Puts the newest recorder in this one's place, at a moment when it isn't doing anything."""
    me = Path(__file__).resolve()
    bad = me.with_name("hoss_recorder.bad.py")
    time.sleep(whole(os.environ.get("HOSS_UPDATE_WAIT"), 600))
    while True:
        try:
            with urllib.request.urlopen(urllib.request.Request(os.environ.get("HOSS_NEWEST", NEWEST), headers={"User-Agent": AGENT}), timeout=30) as reply:
                new = reply.read(5 * MB)
            if new != me.read_bytes() and not (bad.exists() and bad.read_bytes() == new) and b"def keep_running(" in new:
                compile(new, "hoss_recorder.py", "exec")
                while not recorder.idle():
                    time.sleep(20)
                fresh = me.with_name("hoss_recorder.new.py")
                fresh.write_bytes(new)
                shutil.copyfile(me, me.with_name("hoss_recorder.before.py"))
                with recorder.lock:
                    os.replace(fresh, me)
                    log("Starting the newer recorder")
                    os._exit(UPDATED)
        except Exception as e:
            log("Couldn't look for a newer recorder:", e)
        time.sleep(6 * 3600)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "HOSS.TV recorder"


def stop_others():
    """Ends any recorder already running on this PC, with everything it started."""
    mine = {os.getpid(), os.getppid()}
    found = subprocess.run([
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^pyw?(thonw?)?[0-9.]*\\.exe$' -and $_.CommandLine -match 'hoss_recorder\\.py' } | ForEach-Object { $_.ProcessId }"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, creationflags=NO_WINDOW).stdout
    for ident in found.split():
        if ident.isdigit() and int(ident) not in mine:
            subprocess.run(["taskkill", "/F", "/T", "/PID", ident], capture_output=True, creationflags=NO_WINDOW)


def settle_in(arguments, port):
    """Sets this PC up to run the recorder in the background from now on, and starts it."""
    import winreg
    home = Path.home() / "HOSS.TV Recorder"
    home.mkdir(exist_ok=True)
    me, target = Path(__file__).resolve(), home / "hoss_recorder.py"
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")
    quiet = quiet if quiet.exists() else python
    stop_others()
    if me != target:
        shutil.copyfile(me, target)
    write_json(home / "options.json", arguments)
    start = '"%s" "%s" --background' % (quiet, target)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, start)
    (home / "Start the recorder.bat").write_text('@echo off\nchcp 65001 > nul\n"%s" "%s"\npause\n' % (python, target), "utf-8")
    (home / "Turn off the recorder.bat").write_text('@echo off\nchcp 65001 > nul\n"%s" "%s" --turn-off\npause\n' % (python, target), "utf-8")
    subprocess.Popen(start, cwd=home, close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x00000008 | 0x00000200)     # on its own, so closing this window doesn't end it
    for _ in range(40):
        time.sleep(1)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:%d/hoss/list" % port, timeout=5) as reply:
                json.load(reply)
        except (OSError, ValueError):
            continue
        print("\nThe HOSS.TV recorder is running in the background.\n\n"
              "You can close this window. It starts by itself when you sign in to Windows, and it\n"
              "keeps itself up to date, so you won't need to do this again.\n\n"
              "To turn it off, open %s and\ndouble-click \"Turn off the recorder\"." % home)
        return 0
    print("\nThe recorder didn't start. Here's what it said:\n")
    try:
        print("\n".join((home / "recorder.log").read_text("utf-8", "replace").splitlines()[-15:]))
    except OSError:
        print("(nothing)")
    return 1


def turn_off():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_NAME)
    except FileNotFoundError:
        pass
    stop_others()
    print("The recorder is off, and won't start with Windows. Your recordings are still there.\n"
          "To turn it back on, double-click \"Start the recorder\" in the same folder.")


def main():
    options = argparse.ArgumentParser(description="Records live channels for the HOSS.TV app.")
    options.add_argument("--save", action="append", metavar="NAME=FOLDER", help="where to save; give it more than once for a choice")
    options.add_argument("--port", type=int, default=PORT)
    options.add_argument("--lineup", default=LINEUP, help="the channel list the app uses")
    options.add_argument("--guide", default=GUIDE, help="the TV listings the app uses")
    options.add_argument("--ffmpeg", default=shutil.which("ffmpeg") or "", help="where ffmpeg is, if it isn't found")
    options.add_argument("--share", action="append", metavar="NAME=FOLDER", default=[], help="another folder for the Network tab")
    options.add_argument("--no-share", action="store_true", help="don't share videos, music and photos")
    options.add_argument("--background", action="store_true", help="keep running, start again after trouble, and stay up to date")
    options.add_argument("--window", action="store_true", help="on Windows, run in this window and not in the background")
    options.add_argument("--turn-off", action="store_true", help="on Windows, stop it and don't start it with Windows")
    options.add_argument("--kept", action="store_true", help=argparse.SUPPRESS)
    given = options.parse_args()
    passed = [a for a in sys.argv[1:] if a not in ("--background", "--window")]
    if given.background:
        saved = read_json(Path(__file__).resolve().with_name("options.json"), [])
        return keep_running(passed or saved)
    if os.name == "nt" and given.turn_off:
        return turn_off()
    if os.name == "nt" and not given.window and not given.kept:
        saved = read_json(Path.home() / "HOSS.TV Recorder" / "options.json", [])
        ffmpeg = given.ffmpeg or (saved[1] if saved[:1] == ["--ffmpeg"] else "")    # this window may not know where it is
        if not os.path.exists(ffmpeg):
            sys.exit("ffmpeg isn't installed. The recorder needs it to save video.")
        saved = ["--ffmpeg", os.path.abspath(ffmpeg), *saved[2:]]
        if passed or not saved[2:]:
            whole_path = lambda s: s.partition("=")[0] + "=" + os.path.abspath(os.path.expanduser(s.partition("=")[2])) if "=" in s else os.path.abspath(os.path.expanduser(s))
            saved = saved[:2]
            for option, value, usual in (("--port", str(given.port), str(PORT)), ("--lineup", given.lineup, LINEUP), ("--guide", given.guide, GUIDE)):
                saved += [option, value] if value != usual else []
            for save in given.save or []:
                saved += ["--save", whole_path(save)]
            for share in given.share:
                saved += ["--share", whole_path(share)]
            if given.no_share:
                saved.append("--no-share")
        return sys.exit(settle_in(saved, given.port))
    if not given.ffmpeg:
        sys.exit("ffmpeg isn't installed. The recorder needs it to save video.")
    places = []
    for text in given.save or ["This computer=" + str(Path.home() / "Videos")]:
        name, equals, path = text.partition("=")
        if not equals:
            name, path = "Recordings", text
        path = os.path.abspath(os.path.expanduser(path))
        if not given.save:
            os.makedirs(path, exist_ok=True)
        places.append((name.strip(), path))
    memory = Path(places[0][1]) / FOLDER / ".recordings.json"
    recorder = Recorder(Places(places), given.ffmpeg, given.lineup, memory, Guide(given.guide), Marks(memory.with_name(".marks.json")))
    recorder.save()     # finds out now, not at showtime, if the folder can't be written to
    Handler.recorder = recorder
    more = [(name.strip(), os.path.abspath(os.path.expanduser(path))) for name, _, path in (s.partition("=") for s in given.share)]
    Handler.shares = Shares(recorder.places, more, not given.no_share)
    checker = Handler.checker = Checker(memory.parent, given.lineup)
    server = Server(("0.0.0.0", given.port), Handler)
    if given.kept and not os.environ.get("HOSS_NO_UPDATE"):
        threading.Thread(target=keep_updated, args=(recorder,), daemon=True).start()
    threading.Thread(target=checker.run, daemon=True).start()
    threading.Thread(target=recorder.run, daemon=True).start()
    log("HOSS.TV recorder is running at http://%s:%d" % (home_address(), given.port))
    for name, path in places:
        log("Saves to", name, "in", path)
    if Handler.shares.on:
        threading.Thread(target=answer_searches, args=(given.port,), daemon=True).start()
        log("Shares with the Network tab:", ", ".join(Handler.shares.roots()) or "nothing yet")
    if os.name == "nt":
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)      # keeps the PC awake
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
