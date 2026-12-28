"""Finds, in the files of the Kodi skin, which lists and buttons each window has. Kodi does not offer this to add-ons:
it only answers about a control whose number is known."""
import os
import re
import xml.etree.ElementTree as ET

import xbmc
import xbmcvfs

LISTS = {"list", "fixedlist", "wraplist", "panel"}
PRESS = {"button", "radiobutton", "togglebutton", "edit", "colorbutton"}


class Skin:
    def __init__(self):
        self.key = None
        self.windows = {}

    def load(self):
        """Reads once the reusable parts of the skin in use: include and expression."""
        key = xbmcvfs.translatePath("special://skin/")
        if key == self.key:
            return
        self.key, self.windows, self.inc, self.exp, self.dir = key, {}, {}, {}, ""
        for d in sorted(os.listdir(key)):
            if os.path.isfile(os.path.join(key, d, "Home.xml")):
                self.dir = os.path.join(key, d)
        for f in sorted(os.listdir(self.dir)) if self.dir else ():
            if f.lower().endswith(".xml"):
                try:
                    root = ET.parse(os.path.join(self.dir, f)).getroot()
                except (ET.ParseError, OSError):
                    continue
                if root.tag == "includes":
                    for e in root:
                        if e.tag == "include" and e.get("name"):
                            self.inc[e.get("name")] = e
                        elif e.tag == "expression" and e.get("name"):
                            self.exp[e.get("name")] = (e.text or "").strip()

    def controls(self, xml):
        """Type, number and visibility conditions of each control of the window described in the file `xml`, in the order of the skin."""
        self.load()
        if xml not in self.windows:
            out = []
            path = xml if os.path.isabs(xml) else os.path.join(self.dir, xml)
            try:
                self.walk(ET.parse(path).getroot(), {}, (), out, 0)
            except (ET.ParseError, OSError):
                pass
            seen = set()
            self.windows[xml] = [c for c in out if not (c[1] in seen or seen.add(c[1]))]
        return self.windows[xml]

    @staticmethod
    def sub(t, par):
        return re.sub(r"\$PARAM\[([^\]]*)\]", lambda m: par.get(m.group(1), ""), t or "").strip()

    def cond(self, t, par):
        t = self.sub(t, par)
        for _ in range(5):
            n = re.sub(r"\$EXP\[([^\]]*)\]", lambda m: "[" + self.exp.get(m.group(1), "false") + "]", t)
            if n == t:
                break
            t = n
        return t

    def include(self, e, par):
        """Part, parameters and condition of an <include>, or None."""
        d = self.inc.get(self.sub(e.get("content") or e.text, par))
        if d is None:
            return None
        new = {p.get("name"): self.sub(p.get("default") or p.get("value") or p.text, par) for p in d.findall("param")}
        new.update({p.get("name"): self.sub(p.get("value") or p.text, par) for p in e.findall("param")})
        body = d.find("definition")
        return (d if body is None else body), new, self.cond(e.get("condition"), par)

    def visible(self, e, par, depth=0):
        """The <visible> conditions of a control, including the ones that come from its <include>."""
        out = []
        for ch in e:
            if ch.tag == "visible":
                out.append(self.cond(ch.text, par))
            elif ch.tag == "include" and depth < 6:
                r = self.include(ch, par)
                if r and not r[2]:
                    out += self.visible(r[0], r[1], depth + 1)
        return [c for c in out if c]

    def walk(self, e, par, conds, out, depth):
        if depth > 60 or len(out) > 600:
            return
        for ch in e:
            if ch.tag == "include":
                r = self.include(ch, par)
                if r:
                    self.walk(r[0], r[1], conds + ((r[2],) if r[2] else ()), out, depth + 1)
            elif ch.tag == "control":
                kind, cid = self.sub(ch.get("type"), par), self.sub(ch.get("id"), par)
                cs = conds + tuple(self.visible(ch, par))
                if cid.isdigit() and 0 < int(cid) < 1000000 and (kind in LISTS or kind in PRESS):
                    out.append((kind, int(cid), cs))
                if kind not in LISTS:
                    self.walk(ch, par, cs, out, depth + 1)
            elif ch.tag in ("controls", "window", "definition"):
                self.walk(ch, par, conds, out, depth + 1)

    def shown(self, xml):
        """Lists in view and buttons in view of the window, in the order of the skin."""
        memo = {}

        def ok(c):
            if c not in memo:
                memo[c] = xbmc.getCondVisibility(c)
            return memo[c]
        ls, bs = [], []
        for kind, cid, cs in self.controls(xml):
            if all(ok(c) for c in cs) and xbmc.getCondVisibility("Control.IsVisible(%d)" % cid):
                if kind in LISTS:
                    ls.append(cid)
                elif xbmc.getCondVisibility("Control.IsEnabled(%d)" % cid):
                    bs.append(cid)
        return ls, bs
