"""Checks recording every episode of a show, and the shared places. Run: python3 recorder/test_recorder.py"""
import datetime
import http.server
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

import hoss_recorder as h

HOUR = 3600


class Listings(h.Guide):
    def __init__(self, now, *rows, channel="c"):
        super().__init__("")
        self.now, self.channel = now, channel
        self.show(*rows)

    def show(self, *rows):
        """Each row: hours from now, length in minutes, title, and maybe episode and number."""
        self.made = self.now - 10 * HOUR
        self.shows = {self.channel: "\n".join("\t".join([str(int(r[0] * 60) + 600), *map(str, r[1:])]) for r in rows)}

    def refresh(self):
        return True


class Series(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.now = int(time.time()) // 60 * 60

    def tearDown(self):
        shutil.rmtree(self.folder)

    def make(self, *rows):
        memory = Path(self.folder, ".recordings.json")
        return h.Recorder(h.Places([("Here", self.folder)]), "", "", memory, Listings(self.now, *rows), h.Marks(memory.with_name(".marks.json")))

    def follow(self, r, title="Taxi"):
        ok, message = r.follow({"title": title, "channel_id": "c", "channel": "C", "url": "http://x/a.m3u8"})
        self.assertTrue(ok, message)
        return next(s["id"] for s in r.series.values() if s["title"] == title)

    def times(self, r, status=h.WAITING):
        return sorted(round((i["start"] - self.now) / HOUR, 2) for i in r.items.values() if i["status"] == status)

    def finish(self, r, at, seconds=1800):
        item = next(i for i in r.items.values() if round((i["start"] - self.now) / HOUR, 2) == at)
        parts = Path(self.folder, "parts")
        parts.mkdir(exist_ok=True)
        (parts / "part000000.ts").write_bytes(b"x" * 100)
        (parts / "index.m3u8").write_text("#EXTINF:%d,\npart000000.ts\n" % seconds)
        item["parts"] = str(parts)
        r.ffmpeg = shutil.which("ffmpeg") or shutil.which("python") or shutil.which("python3")
        r.finish(item)
        self.assertEqual(item["status"], h.DONE)
        return item

    def test_all_showings_when_the_listings_dont_name_episodes(self):
        r = self.make((-0.2, 30, "Taxi"), (1, 30, "Other"), (2, 30, "TAXI"), (3, 30, "Taxi"), (4, 30, "Taxi Driver"))
        self.follow(r)
        self.assertEqual(self.times(r), [-0.2, 2, 3])
        r.plan()
        self.assertEqual(len(r.items), 3)

    def test_repeats_are_recorded_once(self):
        r = self.make((1, 30, "Taxi", "Pilot", "1.1"), (2, 30, "Taxi", "Two", "1.2"), (5, 30, "Taxi", "Pilot", "1.1"), (6, 30, "Taxi", "Named"), (7, 30, "Taxi", "Named"))
        self.follow(r)
        self.assertEqual(self.times(r), [1, 2, 6])
        self.finish(r, 1)
        r.plan()
        self.assertEqual(self.times(r), [2, 6])

    def test_a_repeat_makes_up_for_a_short_recording(self):
        r = self.make((1, 30, "Taxi", "Pilot", "1.1"), (5, 30, "Taxi", "Pilot", "1.1"))
        self.follow(r)
        self.finish(r, 1, 300)
        r.guide.show((5, 30, "Taxi", "Pilot", "1.1"))       # once the first is over
        r.plan()
        self.assertEqual(self.times(r), [5])

    def test_moved_showings(self):
        r = self.make((1, 30, "Taxi"), (3, 30, "Taxi"))
        self.follow(r)
        r.guide.show((1.1, 30, "Taxi"), (6, 30, "Taxi"))
        r.plan()
        self.assertEqual(self.times(r), [1.1, 6])
        r.guide.shows = {}          # listings that failed don't cancel anything
        r.plan()
        self.assertEqual(self.times(r), [1.1, 6])

    def test_turning_down_one_showing(self):
        r = self.make((1, 30, "Taxi"), (3, 30, "Taxi"))
        self.follow(r)
        r.stop(next(i["id"] for i in r.items.values() if i["start"] == self.now + HOUR))
        r.plan()
        self.assertEqual(self.times(r), [3])

    def test_deleting_one_that_is_still_on(self):
        r = self.make((-0.2, 60, "Taxi"))
        self.follow(r)
        item = next(iter(r.items.values()))
        item["status"] = h.DONE
        self.assertTrue(r.delete(item["id"])[0])
        r.plan()
        self.assertEqual(r.items, {})

    def test_one_already_set_joins_the_show(self):
        r = self.make((1, 30, "Taxi"), (3, 30, "Taxi"))
        r.add({"url": "http://x/a.m3u8", "title": "Taxi", "channel": "C", "channel_id": "c", "start": self.now + HOUR, "finish": self.now + HOUR + 1800})
        ident = self.follow(r)
        self.assertEqual(self.times(r), [1, 3])
        self.assertEqual({i["series"] for i in r.items.values()}, {ident})
        self.assertEqual(r.followed()[0]["next"], self.now + HOUR)

    def test_no_longer_following(self):
        r = self.make((1, 30, "Taxi"), (3, 30, "Taxi"))
        ident = self.follow(r)
        self.finish(r, 1)
        r.unfollow(ident)
        r.plan()
        self.assertEqual([i["status"] for i in r.items.values()], [h.DONE])
        self.assertEqual(r.listing()[0]["series"], ident)     # what it has stays together
        self.assertTrue(r.followed()[0]["ended"])
        self.follow(r)
        self.assertEqual((len(r.series), r.followed()[0]["ended"], self.times(r)), (1, False, [3]))
        r.unfollow(ident)
        r.delete(r.listing()[0]["id"])
        self.assertEqual((r.series, r.items), ({}, {}))

    def test_keeping_the_newest(self):
        r = self.make((1, 30, "Taxi"), (2, 30, "Taxi"), (3, 30, "Taxi"), (4, 30, "Taxi"))
        ident = self.follow(r)
        done = [self.finish(r, n) for n in (1, 2, 3)]
        r.wanted = {i["id"]: time.time() + 60 for i in done}
        r.keep(ident, 2)            # someone may still be watching, so not at once
        self.assertEqual(len(self.times(r, h.DONE)), 3)
        r.wanted.clear()
        r.plan()
        self.assertEqual(self.times(r, h.DONE), [2, 3])
        self.assertEqual([i["id"] in r.items for i in done], [False, True, True])
        self.assertEqual(self.times(r), [4])

    def test_a_folder_for_each_show(self):
        r = self.make((1, 30, "Taxi", "Pilot", "1.1"), (2, 30, "Taxi", "S1 E2", "1.2"), (4, 30, "Taxi: Live?"))
        r.add({"url": "http://x/a.m3u8", "title": "Taxi", "channel": "C", "channel_id": "c", "start": self.now + HOUR, "finish": self.now + HOUR + 1800})
        one = self.finish(r, 1)
        one["file"] = one["file"] or str(Path(self.folder, h.FOLDER, "one.mp4"))
        Path(one["file"]).parent.mkdir(exist_ok=True)
        Path(one["file"]).write_bytes(b"x")
        self.follow(r)
        r.wanted.clear()
        r.file_away()
        where = Path(one["file"])
        self.assertEqual((where.parent.name, where.parent.parent.name, where.exists()), ("Taxi", h.FOLDER, True))
        self.assertTrue(where.name.startswith("Taxi "))
        two = next(i for i in r.items.values() if i.get("key") == "1.2")
        self.assertEqual(r.episode_name(two, next(iter(r.series.values()))), "Taxi - S01E02")
        two["key"], two["episode"] = "12.104", "A/B: C?"
        self.assertEqual(r.episode_name(two, next(iter(r.series.values()))), "Taxi - S12E104 - A B C")
        self.assertEqual(os.path.basename(r.show_folder("/x", {"title": "Taxi: Live?"})), "Taxi Live")
        r.delete(one["id"])
        self.assertFalse(where.parent.exists())

    def test_idle(self):
        r = self.make((1, 30, "Taxi"))
        self.follow(r)
        self.assertTrue(r.idle())
        r.served = time.time()
        self.assertFalse(r.idle())
        r.served = 0
        next(iter(r.items.values()))["start"] = time.time() + 60
        self.assertFalse(r.idle())

    def check(self, *broken):
        c = h.Checker(self.folder, "", lambda url: "No." if url in broken else "")
        c.PAUSE = 0
        c.channels = lambda: {n: {"id": n, "name": n.upper(), "live_url": n} for n in "abcde"}
        return c

    def test_checking_channels(self):
        c = self.check("b")
        self.assertEqual(c.due(), 1)
        c.check()
        self.assertEqual([d["name"] for d in c.report()["down"]], ["B"])
        self.assertEqual(datetime.datetime.fromtimestamp(c.due()).hour, 4)
        self.assertLess(0, c.due() - time.time())
        self.assertLessEqual(c.due() - time.time(), 90000)
        again = self.check()
        self.assertEqual((list(again.down), again.last), (["b"], c.last))
        again.try_down()
        self.assertEqual(again.down, {})
        self.assertTrue(again.set("weekly")[0])
        self.assertGreater(again.due() - time.time(), 5 * 86400)
        self.assertEqual(self.check().every, "weekly")
        again.set("off")
        self.assertEqual(again.due(), 0)
        self.assertFalse(again.set("hourly")[0])

    def test_internet_down_blames_nobody(self):
        c = self.check("a", "b", "c")
        c.check()
        self.assertEqual((c.down, c.last), ({}, 0))
        self.assertGreater(c.due(), time.time())

    def test_what_counts_as_loading(self):
        web = {"/ok.m3u8": b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nlow/a.m3u8\n", "/low/a.m3u8": b"#EXTM3U\n#EXTINF:6,\nold.ts\n#EXTINF:6,\nnew.ts\n",
               "/low/new.ts": b"video", "/gone.m3u8": b"#EXTM3U\n#EXTINF:6,\nmissing.ts\n", "/none.m3u8": b"#EXTM3U\n#EXT-X-VERSION:3\n",
               "/page.m3u8": b"<!DOCTYPE html><html>", "/loop.m3u8": b"#EXTM3U\n#EXT-X-STREAM-INF:X=1\nloop.m3u8\n"}

        class Web(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path in web else 404)
                self.end_headers()
                self.wfile.write(web.get(self.path, b""))

            def log_message(self, *args):
                pass
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Web) as s:
            threading.Thread(target=s.serve_forever, daemon=True).start()
            os.environ["no_proxy"] = "127.0.0.1"
            at = "http://127.0.0.1:%d/" % s.server_port
            self.assertEqual(h.why_not(at + "ok.m3u8"), "")
            for name in ("gone", "none", "page", "loop", "absent"):
                self.assertNotEqual(h.why_not(at + name + ".m3u8"), "", name)
            s.shutdown()
        self.assertNotEqual(h.why_not("file:///etc/passwd"), "")

    def test_remembered_after_a_restart(self):
        r = self.make((1, 30, "Taxi"))
        self.follow(r)
        again = self.make((1, 30, "Taxi"), (2, 30, "Taxi"))
        again.plan()
        self.assertEqual(self.times(again), [1, 2])

    def test_places(self):
        r = self.make()
        now = int(time.time())
        r.marks.merge({"now": now, "items": {"Pod:A": [100, now - 50], "old": [9, 1]}})
        first = r.marks.edition
        r.marks.merge({"now": now, "items": {"pod:a": [70, now - 90]}})        # older: ignored
        self.assertEqual((r.marks.marks["pod:a"][0], r.marks.edition), (100, first))
        r.marks.merge({"now": now + 5000, "items": {"pod:a": [0, now + 4990]}})     # a Roku with its clock fast
        self.assertEqual(r.marks.marks["pod:a"], [0, now - 10])
        self.assertNotEqual(r.marks.edition, first)
        self.assertEqual(self.make().marks.marks, r.marks.marks)
        r.marks.merge({"items": {"x": "bad", "y": [1], "": [1, 2]}})
        self.assertEqual(set(r.marks.marks), {"pod:a", "old"})
        self.assertFalse(r.marks.merge({"items": []})[0])


if __name__ == "__main__":
    h.log = lambda *words: None
    unittest.main()
