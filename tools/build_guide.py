#!/usr/bin/env python3
"""Builds guide.json: what's on each live HOSS.TV channel, and when.

Reads public TV listings, keeps the channels named in channels.json, and writes
one small file for the app. Needs nothing but Python 3.

    python3 tools/build_guide.py lineup.json guide.json [folder with downloads]

guide.json:
  made     when it was built, in seconds since 1970
  names    what to call a channel's time when there is no listing
  shows    for each channel, one line per show, tabs between:
           start (minutes after made's hour), length in minutes, title, episode,
           and the season and episode number, by which the recorder knows a repeat
"""
import concurrent.futures
import gzip
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo
from xml.etree.ElementTree import iterparse

SHARE = "https://epgshare01.online/epgshare01/epg_ripper_%s.xml.gz"
FREE = "https://raw.githubusercontent.com/matthuisman/i.mjh.nz/master/%s.xml.gz"
SOURCES = {
    "roku": FREE % "Roku/all",
    "samsung": FREE % "SamsungTVPlus/us",
    "samsung_gb": FREE % "SamsungTVPlus/gb",
    "samsung_au": FREE % "SamsungTVPlus/au",
    "pluto": FREE % "PlutoTV/us",
    "plex": FREE % "Plex/us",
    "us": SHARE % "US2",
    "uk": SHARE % "UK1",
    "ca": SHARE % "CA2",
    "au": SHARE % "AU1",
    "fr": SHARE % "FR1",
    "stations": SHARE % "US_LOCALS1",
}
# The City of Austin's own programming calendar, for ATXN 1, 2 and 3.
CITY = "https://calendar.google.com/calendar/ical/cityofaustintv%40gmail.com/public/basic.ics"
HOURS = 40          # how far ahead to write; the app browses 24
SHORT = 6 * 60      # anything shorter joins the show before it
MIN_CHANNELS = 60   # fewer than this means the listings are broken: keep the old file

# A station's stream carries its own newscasts, but not the network shows around
# them, so only these titles are taken from a station's broadcast schedule.
NEWSCAST = re.compile(
    r"\bnews|eyewitness|action news|first alert|daybreak|midday|\bnoon\b|sunrise|\bgood (day|morning)\b"
    r"|\b(live|morning|evening|today|tonight|weekend) (at|in|on)\b|\bat (noon|\d{1,2}(:\d\d)?)", re.I)
NOT_LOCAL = re.compile(
    r"^(the )?(nbc|abc|cbs|fox|pbs|bbc|ntd|itv|dw)\b(?! ?\d| austin)|good morning america|world news|newsnation|national|news daily|newsmax"
    r"|scripps|bmore|good news|newspring|kids|concert|presents|postgame|post-|full measure|this week in|special|house party|football|basketball|\bvs\.?\b|early today|noticias|noticiero|univision|telemundo", re.I)


def seconds(text):
    if " " not in text:
        text += " +0000"
    return int(datetime.strptime(text, "%Y%m%d%H%M%S %z").timestamp())


def number(show):
    """A programme's season and episode as "3.9", or "" if it isn't given."""
    for e in show.findall("episode-num"):
        text = (e.text or "").strip()
        if e.get("system") == "onscreen":
            found = re.fullmatch(r"S(\d+) ?E(\d+)", text)
            if found and int(found[2]) > 0:
                return f"{int(found[1])}.{int(found[2])}"
        elif e.get("system") == "xmltv_ns":
            found = re.match(r"(\d+)\s*(?:/\d+)?\.\s*(\d+)", text)
            if found:
                return f"{int(found[1]) + 1}.{int(found[2]) + 1}"
    return ""


def download(name, folder):
    path = os.path.join(folder, name + ".xml.gz")
    if os.path.exists(path):
        return path
    for attempt in range(3):
        try:
            ask = urllib.request.Request(SOURCES[name], headers={"User-Agent": "guide-builder/1.0"})
            with urllib.request.urlopen(ask, timeout=120) as reply, open(path + ".part", "wb") as out:
                while chunk := reply.read(1 << 20):
                    out.write(chunk)
            os.replace(path + ".part", path)
            return path
        except OSError as e:
            print(f"{name}: {e}", file=sys.stderr)
            time.sleep(5 * (attempt + 1))
    return None


def read(path, wanted):
    """Shows for the wanted channels, by id or by name: {wanted: [[start, end, title, episode, number]]}"""
    found = {}
    keys = {}
    with gzip.open(path) as f:
        steps = iterparse(f, events=("start", "end"))
        _, root = next(steps)
        for event, x in steps:
            if event != "end" or x.tag not in ("channel", "programme"):
                continue
            if x.tag == "channel":
                for name in [x.get("id")] + [d.text for d in x.findall("display-name")]:
                    if name in wanted:
                        keys.setdefault(x.get("id"), name)
            else:
                key = keys.get(x.get("channel"))
                if key:
                    title = x.findtext("title") or ""
                    found.setdefault(key, []).append(
                        [seconds(x.get("start")), seconds(x.get("stop")), title, x.findtext("sub-title") or "", number(x)])
            root.clear()
    return found


def work(job):
    name, folder, wanted = job
    path = os.path.join(folder, name + ".xml.gz")
    if not os.path.exists(path):
        return name, {}
    try:
        return name, read(path, set(wanted))
    except Exception as e:  # one broken file mustn't stop the rest
        print(f"{name}: {e}", file=sys.stderr)
        return name, {}


def city_shows(folder):
    """{"atxn1": [[start, end, title, ""]], ...} from titles like "City Council - ATXN 1 (Captioned)"."""
    path = os.path.join(folder, "city.ics")
    try:
        if not os.path.exists(path):
            ask = urllib.request.Request(CITY, headers={"User-Agent": "guide-builder/1.0"})
            with urllib.request.urlopen(ask, timeout=120) as reply:
                body = reply.read()
            with open(path, "wb") as out:
                out.write(body)
        text = open(path, encoding="utf-8").read()
    except OSError as e:
        print(f"city: {e}", file=sys.stderr)
        return {}
    found = {}
    for event in re.sub(r"\r?\n[ \t]", "", text).split("BEGIN:VEVENT")[1:]:
        # Repeating entries are skipped: they would need working out, and meetings get cancelled.
        if "\nRRULE" in event or "STATUS:CANCELLED" in event:
            continue
        times = [re.search(rf"^{k}(?:;TZID=([^:;]+))?:(\d{{8}}T\d{{6}})(Z?)", event, re.M) for k in ("DTSTART", "DTEND")]
        title = re.search(r"^SUMMARY:(.*)", event, re.M)
        channels = re.findall(r"ATXN ?([123])", title[1]) if title else []
        if not channels or None in times:
            continue
        try:
            start, end = [int(datetime.strptime(t[2], "%Y%m%dT%H%M%S").replace(
                tzinfo=ZoneInfo("UTC" if t[3] else t[1] or "America/Chicago")).timestamp()) for t in times]
        except (ValueError, KeyError):
            continue
        name = re.sub(r"\\([,;\\])", r"\1", title[1])
        name = re.sub(r"\s*[-/]?\s*(LIVE)?\s*[-/]?\s*ATXN ?[123].*$", "", name).strip(" -/")
        for n in channels:
            found.setdefault("atxn" + n, []).append([start, end, name, "", ""])
    return found


def tidy(show):
    start, end, title, episode, num = show
    title = re.sub(r"\s+", " ", title).strip()
    title = re.sub(r"\s*\(\?\)$", "", title)
    title = re.sub(r"^(Live|Replay)\s*:\s*", "", title, flags=re.I)
    title = re.sub(r"\s+-\s+\d{1,2}(:\d\d)? ?[AP]M$", "", title, flags=re.I)
    title = title.rstrip("!") if title.isupper() else title
    if title.startswith("Top Weather News"):
        title = "Top Weather News"
    episode = re.sub(r"\s+", " ", episode).strip()
    if episode.lower() == title.lower() or re.fullmatch(r"(Season \d+,? ?)?(Episode|Part) \d+|Ep\.?", episode):
        episode = ""
    season = num.partition(".")[0]
    if num and not episode and len(season) < 4:     # news has the year for a season
        episode = "S" + num.replace(".", " E")
    return [start, end, title[:80], episode[:80], num]


def usable(title):
    return title != "" and not re.fullmatch(r"(paid program(ming)?|to be announced|tba|sign off|off air|episode \d+|.*informercial.*)", title, re.I)


def clean(shows):
    """In order, no overlaps, with repeats of the same thing joined together."""
    out = []
    for show in sorted(tidy(s) for s in shows):
        start, end, title, episode, num = show
        if end <= start or not usable(title):
            continue
        if out and start < out[-1][1]:
            start = out[-1][1]
            if end <= start:
                continue
        if out and start == out[-1][1]:
            last = out[-1]
            same = last[2] == title and last[3:] == [episode, num] and end - last[0] <= 3 * 3600
            if same or (end - start < SHORT):
                last[1] = end
                continue
        out.append([start, end, title, episode, num])
    return out


def fill(shows, more):
    """Adds shows from a second source wherever the first has none."""
    out = list(shows)
    for start, end, title, episode, num in more:
        for taken in shows:
            if taken[0] < end and taken[1] > start:
                if taken[0] <= start:
                    start = max(start, taken[1])
                else:
                    end = min(end, taken[0])
        if end - start >= SHORT:
            out.append([start, end, title, episode, num])
    return clean(out)


def shared(lists, need):
    """What most of a group's stations show in the hours they run the same thing."""
    out = []
    step = 900
    times = [s[0] for shows in lists for s in shows] + [s[1] for shows in lists for s in shows]
    if not times:
        return out
    for t in range(min(times) // step * step, max(times), step):
        on = Counter(s[2] for shows in lists for s in shows if s[0] <= t < s[1] and not NEWSCAST.search(s[2]))
        if on and on.most_common(1)[0][1] >= need:
            out.append([t, t + step, on.most_common(1)[0][0], "", ""])
    return clean(out)


def main():
    lineup, target = sys.argv[1:3]
    folder = sys.argv[3] if len(sys.argv) > 3 else "downloads"
    os.makedirs(folder, exist_ok=True)
    here = os.path.dirname(os.path.abspath(__file__))
    plan = json.load(open(os.path.join(here, "channels.json"), encoding="utf-8"))
    live = {c["id"]: c for c in json.load(open(lineup, encoding="utf-8"))["channels"] if c.get("live_url")}

    wanted = {name: set() for name in SOURCES}
    for places in plan["listings"].values():
        for place in places:
            source, key = place.split(":")[:2]
            wanted[source].add(key.replace("|", ":"))
    stations = plan["newscasts"] + plan["gray"]
    wanted["stations"] = {s.upper() + "-DT.us_locals1" for s in stations}

    with concurrent.futures.ThreadPoolExecutor(len(SOURCES)) as pool:
        list(pool.map(lambda name: download(name, folder), SOURCES))
    with concurrent.futures.ProcessPoolExecutor() as pool:
        data = dict(pool.map(work, [(n, folder, sorted(wanted[n])) for n in SOURCES]))

    guide = {}
    for id, places in plan["listings"].items():
        shows = []
        for place in places:
            source, key, *note = place.split(":")
            found = data[source].get(key.replace("|", ":"), [])
            if note:
                name = note[0].replace("episodes of ", "")
                found = [[s[0], s[1], name, s[2], s[4]] for s in found]
            shows = fill(shows, clean(found)) if shows else clean(found)
            if not found:
                print(f"{id}: nothing in {source} for {key}", file=sys.stderr)
        guide[id] = shows

    def newscasts(id):
        shows = data["stations"].get(id.upper() + "-DT.us_locals1", [])
        if not shows:
            print(f"{id}: no station schedule", file=sys.stderr)
        return clean([s for s in shows if NEWSCAST.search(s[2]) and not NOT_LOCAL.search(tidy(s)[2])])

    for id in plan["newscasts"]:
        guide[id] = newscasts(id)
    filler = shared([guide[i] for i in plan["gray_shared"]], 4)
    for id in plan["gray"]:
        guide[id] = fill(newscasts(id), filler)

    for id, found in city_shows(folder).items():
        guide[id] = clean(found)

    now = int(time.time())
    made = now - now % 3600
    shows = {}
    for id in live:
        lines = []
        for start, end, title, episode, num in guide.get(id, []):
            start = max(start, made)
            end = min(end, made + HOURS * 3600)
            minutes = (end - start) // 60
            if minutes > 0:
                lines.append("\t".join([str((start - made) // 60), str(minutes), title, episode, num]).rstrip("\t"))
        if lines:
            shows[id] = "\n".join(lines)
    names = {}
    for id, ch in live.items():
        name = plan["names"].get(id, ch["name"])
        if id in stations and id not in plan["names"]:
            name = ch["name"] + " News"
        names[id] = name

    print(f"{len(shows)} of {len(live)} channels have listings, {sum(s.count(chr(10)) + 1 for s in shows.values())} shows")
    if len(shows) < MIN_CHANNELS:
        sys.exit("Too few channels came back, so nothing was written.")
    with open(target, "w", encoding="utf-8") as f:
        json.dump({"made": made, "names": names, "shows": shows}, f, ensure_ascii=False, indent=0)
        f.write("\n")


if __name__ == "__main__":
    main()
