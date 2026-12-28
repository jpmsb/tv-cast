"""Config file: concurrent writers must never lose a key."""
import json, os, subprocess, sys, tempfile, threading, unittest
from pathlib import Path

os.environ["TVCAST_LANG"] = "en"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import tvcast

WRITER = """
import sys; sys.path.insert(0, sys.argv[1])
import tvcast; from pathlib import Path
tvcast.CFG = Path(sys.argv[2])
for i in range(150): tvcast.save_cfg(**{sys.argv[3] + str(i): i})
"""


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.addCleanup(self.dir.cleanup)
        old = tvcast.CFG; self.addCleanup(setattr, tvcast, "CFG", old)
        tvcast.CFG = Path(self.dir.name) / "cfg" / "tvcast.json"

    def test_threads_and_processes_keep_every_key(self):
        tvcast.save_cfg(key="pairing", web_token="phone")
        errors, bad_reads, done = [], [], threading.Event()

        def write(name):
            try:
                for i in range(150): tvcast.save_cfg(**{f"{name}{i}": i})
            except Exception as e: errors.append(e)

        def read():
            while not done.is_set():
                if tvcast.load_cfg().get("key") != "pairing": bad_reads.append(1)
        ts = [threading.Thread(target=write, args=(n,)) for n in "ab"]; reader = threading.Thread(target=read); reader.start()
        ps = [subprocess.Popen([sys.executable, "-c", WRITER, str(ROOT / "app"), str(tvcast.CFG), n]) for n in "cd"]
        for t in ts: t.start()
        for t in ts: t.join()
        codes = [p.wait(60) for p in ps]; done.set(); reader.join()
        c = tvcast.load_cfg()
        self.assertEqual((errors, bad_reads, codes), ([], [], [0, 0]))
        self.assertEqual(len(c), 2 + 4 * 150)
        self.assertEqual((c["key"], c["web_token"]), ("pairing", "phone"))
        self.assertEqual(sorted(os.listdir(tvcast.CFG.parent)), ["tvcast.json", "tvcast.lock"])
        self.assertEqual(tvcast.CFG.stat().st_mode & 0o777, 0o600)

    def test_damaged_file_is_kept_aside(self):
        tvcast.CFG.parent.mkdir(); tvcast.CFG.write_text('{"key": "pair')
        self.assertEqual(tvcast.load_cfg(), {})
        tvcast.save_cfg(ip="10.0.0.2")
        self.assertEqual(json.loads(tvcast.CFG.read_text()), {"ip": "10.0.0.2"})
        self.assertEqual(tvcast.CFG.with_suffix(".broken.json").read_text(), '{"key": "pair')

    def test_unchanged_value_does_not_rewrite(self):
        tvcast.save_cfg(ip="10.0.0.2"); before = tvcast.CFG.stat().st_ino
        tvcast.save_cfg(ip="10.0.0.2")
        self.assertEqual(tvcast.CFG.stat().st_ino, before)


if __name__ == "__main__": unittest.main()
