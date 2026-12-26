"""Checks recording every episode of a show, and the shared places. Run: python3 recorder/test_recorder.py"""
import json
import shutil
import tempfile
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
        self.assertEqual(r.listing()[0]["series"], "")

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
