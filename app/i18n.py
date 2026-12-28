"""Texts of the app. The code has them in English, and locale/<language>/*.json holds the translations, with the English text as the key.

tr("Copied {n} of {total}", n=1, total=2) and trn("{n} file", "{n} files", n)."""
import json, locale, os
from pathlib import Path

DIR = Path(__file__).resolve().parent.parent / "locale"
CFG = Path.home() / ".config" / "tvcast.json"
LANG = "en"
_texts = {}


def languages(): return ["en", *sorted(p.name for p in DIR.iterdir() if p.is_dir())]


def pick(want):
    """The language to use for a choice. "auto" follows the system: the same language first, then any variant of it."""
    have = languages()
    if want in have: return want
    sysl = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or locale.getlocale()[0] or "en").split(".")[0].replace("_", "-")
    return sysl if sysl in have else next((x for x in have if x.split("-")[0] == sysl.split("-")[0]), "en")


def choice():
    try: v = json.loads(CFG.read_text()).get("lang")
    except (OSError, ValueError, AttributeError): v = None
    return v if isinstance(v, str) else "auto"


def texts(lang, part="*"):
    out = {}
    for p in sorted((DIR / lang).glob(part + ".json")): out.update(json.loads(p.read_text(encoding="utf-8")))
    return out


def load(lang=None):
    """Child processes receive the language in TVCAST_LANG."""
    global LANG, _texts
    LANG = pick(lang or os.environ.get("TVCAST_LANG") or choice()); _texts = texts(LANG) if LANG != "en" else {}


def tr(text, **kw):
    s = _texts.get(text) or text
    return s.format(**kw) if kw else s


def trn(one, many, n, **kw): return tr(one if n == 1 else many, n=n, **kw)


load()
