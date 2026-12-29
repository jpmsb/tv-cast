"""Screen or video over AirPlay: the shape of the picture and the order of what the TV tells."""
import sys, time, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import airkind

W, H = 960, 540


def picture(x0, y0, x1, y1): return b"".join(bytes(200 if y0 <= y < y1 and x0 <= x < x1 else 6 for x in range(W)) for y in range(H))


class Test(unittest.TestCase):
    def setUp(self):
        self.a = airkind.AirKind(); p = mock.patch.object(airkind, "EVERY", 0); p.start(); self.addCleanup(p.stop)

    def feed(self, play, *ids, look=""):
        n = self.a.looks; done = []; r = self.a.feed(play, ids, lambda: (done.append(1), look)[1])
        if self.a.looks != n: time.sleep(.03); self.assertEqual(done, [1])
        return r

    def test_shapes(self):
        for box, want in (((0, 0, 0, 0), "black"), ((355, 0, 605, 540), "phone"), ((356, 0, 603, 525), "phone"), ((328, 0, 633, 540), ""), ((0, 0, 960, 540), ""), ((40, 413, 926, 504), ""), ((100, 0, 350, 540), "")):
            self.assertEqual(airkind.shape(picture(*box), W, H, W), want, box)

    def test_only_a_video_pauses(self): self.assertEqual([self.feed("playing", "a"), self.feed("paused", "a"), self.feed("playing", "a")], ["", "video", "video"])

    def test_a_screen_with_sound_has_two_medias(self): self.assertEqual([self.feed("playing", "a", "b"), self.feed("playing", "a", "c"), self.feed("playing", "a")], ["", "screen", "screen"])

    def test_the_picture_decides_when_nothing_else_does(self):
        self.feed("playing", "a", look="phone"); self.assertEqual(self.feed("playing", "a"), "screen")
        self.feed("playing", "b", look="black"); self.assertEqual(self.feed("playing", "b", look="black"), ""); self.assertEqual(self.feed("playing", "b"), "video")

    def test_another_media_starts_over_and_the_captures_end(self):
        self.feed("paused", "a"); self.assertEqual(self.feed("playing", "b"), "")
        for _ in range(20): self.feed("playing", "b")
        self.assertEqual(self.a.looks, airkind.LOOKS)


if __name__ == "__main__": unittest.main()
