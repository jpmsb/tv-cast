"""Every text of the app has a translation, and the source has no text in another language."""
import ast, json, re, string, subprocess, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = [p for d in ("*.py", "tv/*.py") for p in (ROOT / "app").glob(d) if p.name != "i18n.py"]
fields = lambda s: {f for _, f, _, _ in string.Formatter().parse(s) if f}


def used():
    for p in FILES:
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("tr", "trn"):
                for a in n.args[:1 if n.func.id == "tr" else 2]: yield p.name, n.lineno, a


class TextTest(unittest.TestCase):
    def setUp(self): self.langs = {d.name: {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in d.glob("*.json")} for d in (ROOT / "locale").iterdir()}

    def test_every_text_is_translated_with_the_same_fields(self):
        for lang, parts in self.langs.items():
            have = {k: v for part, d in parts.items() if part != "web" for k, v in d.items()}
            for name, line, a in used():
                if not isinstance(a, ast.Constant): continue
                with self.subTest(f"{lang} {name}:{line}"): self.assertIn(a.value, have); self.assertTrue(have[a.value].strip())
            for part, d in parts.items():
                for k, v in d.items():
                    with self.subTest(f"{lang} {part}", key=k):
                        if re.search(r"\{\w+\}", k): self.assertEqual(fields(k), fields(v))

    def test_one_text_has_one_translation(self):
        for lang, parts in self.langs.items():
            seen = {}
            for part, d in parts.items():
                for k, v in d.items():
                    with self.subTest(f"{lang} {part}", key=k): self.assertEqual(seen.setdefault(k, v), v)

    def test_source_is_in_english(self):
        files = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True, check=True).stdout.split("\n")
        for f in files:
            if f.endswith((".py", ".js", ".html", ".css", ".go", ".sh", ".xml", ".json", ".toml")) and not re.search(r"locale/|_locales/|^elementum/|^tests/|^web/xterm/", f):
                for n, line in enumerate((ROOT / f).read_text(encoding="utf-8").split("\n"), 1):
                    if 'lang="pt_BR"' in line: continue
                    with self.subTest(f"{f}:{n}"): self.assertNotRegex(line, r"[ãõçáàâêéíóôúÃÕÇÁÂÊÉÍÓÔÚ]|\b(não|nao|para|pela|pelo|quando|também|uma|dos|das|arquivo|pasta|tela|senha|legenda)\b")


if __name__ == "__main__": unittest.main()
