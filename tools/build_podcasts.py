#!/usr/bin/env python3
"""Builds podcasts.json, the newest episodes of the shows in tools/podcasts.json.

Video only: a show whose feed has just sound in it is left out.

    python3 tools/build_podcasts.py tools/podcasts.json podcasts.json [last-podcasts.json]

Each show is read from the feed its maker publishes. For a show with "youtube" in place of
"feed" that's the feed of its podcast on YouTube, whose episodes the app opens in the YouTube
app: they have "youtube", the video's id, instead of "url". If a feed can't be read this time,
the show's episodes from the last file are kept.
"""
import hashlib
import html
import json
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime

EPISODES = 40
YOUTUBE = "https://www.youtube.com/feeds/videos.xml?playlist_id="
ATOM = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015", "m": "http://search.yahoo.com/mrss/"}
PROMOS = ["cdn.twit.tv/drops/"]     # short ads for the maker's own membership
ITUNES = "{http://www.itunes.com/dtds/podcast-1.0.dtd}"
PODCAST = "{https://podcastindex.org/namespace/1.0}"
FORMATS = {"video/mp4": "mp4", "video/x-mp4": "mp4", "video/x-m4v": "mp4", "video/quicktime": "mp4"}
STREAMS = ("application/x-mpegurl", "application/vnd.apple.mpegurl")


def plain(text, longest):
    """HTML notes to one line of text, cut at the end of a word."""
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text or "")
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.split(r"\b(?:Hosts?|Guests?|Sponsors?|Download or subscribe|Support the show|Show notes):? ", text)[0].strip() or text
    if len(text) > longest:
        text = text[:longest].rsplit(" ", 1)[0].rstrip(" ,.;:-") + "…"
    return text


def length(text):
    """'3723', '62:03' and '1:02:03' all mean 3723 seconds."""
    seconds = 0
    try:
        for part in (text or "").strip().split(":"):
            seconds = seconds * 60 + int(float(part or 0))
    except ValueError:
        return 0
    return seconds if 0 < seconds < 86400 else 0


def secure(address):
    address = (address or "").strip()
    return "https://" + address[7:] if address.startswith("http://") else address


def picture(node):
    found = node.find(ITUNES + "image")
    return secure(found.get("href")) if found is not None else ""


def video(item):
    """The address and format of an episode's video: the episode itself, or, in newer
    feeds whose main file is sound, the video offered beside it."""
    media = item.find("enclosure")
    if media is not None:
        kind = (media.get("type") or "").split(";")[0].strip().lower()
        if kind in FORMATS:
            return secure(media.get("url")), FORMATS[kind]
    for other in item.iter(PODCAST + "alternateEnclosure"):
        kind = (other.get("type") or "").split(";")[0].strip().lower()
        source = other.find(PODCAST + "source")
        if source is None:
            continue
        if kind in FORMATS:
            return secure(source.get("uri")), FORMATS[kind]
        if kind in STREAMS and other.get("height"):
            return secure(source.get("uri")), "hls"
    return "", ""


def read_feed(show, body):
    channel = ET.fromstring(body).find("channel")
    art = picture(channel) or secure(channel.findtext("image/url"))
    episodes = []
    for item in channel.iter("item"):
        url, kind = video(item)
        if not url.startswith("https://") or any(x in url for x in PROMOS):
            continue
        try:
            day = parsedate_to_datetime(item.findtext("pubDate")).strftime("%Y-%m-%d")
        except (TypeError, ValueError):
            continue
        name = plain(item.findtext(ITUNES + "title") or item.findtext("title"), 120)
        if not name:
            continue
        guid = item.findtext("guid") or url
        notes = item.findtext(ITUNES + "summary") or item.findtext("description") or ""
        episode = {"id": hashlib.sha1((show["id"] + guid).encode()).hexdigest()[:12], "title": name, "day": day,
                   "seconds": length(item.findtext(ITUNES + "duration")), "url": url, "format": kind,
                   "about": plain(notes, 260)}
        if picture(item) not in ("", art):
            episode["art"] = picture(item)
        episodes.append(episode)
    episodes.sort(key=lambda e: e["day"], reverse=True)     # keeps the feed's order within a day
    return art, episodes[:show.get("episodes", EPISODES)]


def read_youtube(show, body, before):
    """Its feed holds the newest 15 or so, so add the older ones seen last time."""
    episodes = []
    for entry in ET.fromstring(body).iterfind("a:entry", ATOM):
        video = entry.findtext("yt:videoId", "", ATOM)
        name = plain(entry.findtext("a:title", "", ATOM), 120)
        if re.fullmatch(r"[\w-]{11}", video) and name:
            episodes.append({"id": "yt" + video, "title": name, "day": entry.findtext("a:published", "", ATOM)[:10], "seconds": 0,
                             "youtube": video, "about": plain(entry.findtext("m:group/m:description", "", ATOM), 260),
                             "art": f"https://i.ytimg.com/vi/{video}/mqdefault.jpg"})
    have = {e["id"] for e in episodes}
    if episodes:
        episodes += [e for e in before if e["id"] not in have]
    episodes.sort(key=lambda e: e["day"], reverse=True)
    return "", episodes[:show.get("episodes", EPISODES)]


def plays(address):
    """Whether a video is really there. Asks for only its first bytes."""
    try:
        ask = urllib.request.Request(address, headers={"User-Agent": "HOSS.TV podcast list", "Range": "bytes=0-99"})
        with urllib.request.urlopen(ask, timeout=30) as reply:
            start = reply.read(100)
        return start[4:8] in (b"ftyp", b"moov", b"free", b"wide", b"mdat") or start.startswith(b"#EXTM3U")
    except Exception as why:
        print(f"  {address[:90]}: {why}", file=sys.stderr)
        return False


def load(show, before=()):
    try:
        ask = urllib.request.Request(show.get("feed") or YOUTUBE + show["youtube"], headers={"User-Agent": "HOSS.TV podcast list"})
        with urllib.request.urlopen(ask, timeout=60) as reply:
            body = reply.read(60_000_000)
        art, episodes = read_feed(show, body) if "feed" in show else read_youtube(show, body, before)
        if not episodes:
            raise ValueError("no video episodes in it")
        if "feed" in show and not any(plays(e["url"]) for e in episodes[:3]):
            raise ValueError("its newest videos don't open")
        return art, episodes
    except Exception as why:        # one bad feed mustn't lose the others
        print(f"  {show['title']}: {why}", file=sys.stderr)
        return None


def main():
    shows = json.load(open(sys.argv[1], encoding="utf-8"))["shows"]
    last = {}
    if len(sys.argv) > 3:
        try:
            last = {s["id"]: s for s in json.load(open(sys.argv[3], encoding="utf-8"))["shows"]}
        except (OSError, ValueError, KeyError):
            pass
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda s: load(s, last.get(s["id"], {}).get("episodes", ())), shows))
    out = []
    for show, got in zip(shows, results):
        if got:
            out.append({"id": show["id"], "title": show["title"], "about": show["about"],
                        "art": got[0], "episodes": got[1]})
        elif show["id"] in last:     # a bad day for the feed; try again next time
            out.append(last[show["id"]])
        print(f"{show['title']:<34}{len(got[1]) if got else 'kept' if show['id'] in last else 'MISSING':>8}"
              f"{'  ' + got[1][0]['day'] if got else ''}")
    if not out:
        sys.exit("No show could be read.")
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        json.dump({"shows": out}, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
