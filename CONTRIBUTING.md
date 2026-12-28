# Contributing

Bug reports, corrections and translations are welcome. For a bug, tell the TV model, the Linux distribution and what you did before it happened. Remove the link of the phone page from anything you paste, since it contains the secret key.

Code, comments, documentation and commit messages are written in English.

## Run from the source

    python3 app/tvcast_qt.py

The source and the installed copy share the same settings, and only one of them can be open at a time. Running from the source also points the menu and the start with the system to that folder. To keep those of the installed copy, use:

    TVCAST_NO_LAUNCHER=1 python3 app/tvcast_qt.py

The optional parts are built by their own scripts: `rtc/build.sh`, `airplay/build.sh` and `airplay-rx/build.sh`.

## How the code is organized

| Files | What they do |
|---|---|
| `app/tvcast_qt.py` | Window, tray icon and the glue between the other parts |
| `app/tv/` | What the app needs from a TV, in `__init__.py`, and how LG does it, in `webos.py` |
| `app/phone.py` | What the page of the phone can see and ask |
| `app/tvcast.py` | Settings and screen casting. Also works alone, in the terminal |
| `app/gstrun.py`, `app/vasync.py`, `rtc/`, `airplay/` | Video pipeline and the ways to send it |
| `app/playto.py` | Files, links and pages played by the TV itself |
| `app/webui.py`, `web/index.html` | Server and page for the phone |
| `kodi/service.tvcast/` | Add-on that runs inside Kodi |
| `app/kodilink.py`, `app/kodinav.py`, `app/kodiwidget.py`, `app/kodidown.py`, `app/koditv.py` | Kodi side of the app |
| `app/pcremote.py`, `app/pcapps.py`, `app/pcfiles.py`, `app/pcscreen.py`, `app/pwfocus.py` | Control of the computer and its files |
| `app/airrecv.py`, `airplay-rx/` | AirPlay receiver |
| `app/elempatch.py`, `elementum/` | Optional improvements for Elementum |
| `app/installer.py`, `app/entries.py` | Installation, menu and start with the system |
| `app/i18n.py`, `locale/` | Translations |
| `app/gshort.py`, `app/ytkb.py`, `app/netlog.py`, `app/qrcode_min.py` | Global shortcuts, typing in the YouTube app, network log and QR code |

The app has no dependencies from PyPI. It uses only the standard library and the packages of the distribution, and the page for the phone is a single file without a build step. Please keep it that way.

## Tests

Each file in `tests` runs alone:

    python3 tests/test_player.py

To run all of them:

    python3 -m unittest discover -s tests

The tests do not need a TV or Kodi. Those of the page need Chrome or Chromium and are skipped without it. Those of the WebRTC key need `rtc/tvcast-rtc`.

A fix or a new feature should come with a test. On GitHub, `.github/tests.sh` runs them all at every push.

## TVs of other brands

Only LG TVs with webOS work for now. Support for another brand is a class in its own file inside `app/tv/`, with the functions that `app/tv/__init__.py` describes, and the class attribute `brand` of the window chooses it. The casting page and the formats in `app/playto.py` were also measured on an LG TV and will need adjustments. Open an issue before you start, and have a TV of that brand to test.

## Translations

The code holds the texts in English, inside `tr` and `trn`. The English text is the key of the translations in `locale/<language>/*.json`.

To add a language, copy `locale/pt-BR` to a folder with the code of the new language and translate the values. The app finds the folder by itself.

- Use a hyphen in the code of the language, such as `es` or `pt-PT`.
- In `desktop.json`, the value of `English` is the name of the new language in that language, such as `Español`.
- Keep the names between braces, such as `{name}`, as they are.
- The texts of the Kodi add-on are in `kodi/service.tvcast/resources/language`.

To see the result, run `TVCAST_LANG=es python3 app/tvcast_qt.py`.

`tests/test_texts.py` finds texts of the Python code without a translation. It does not check `web.json` nor the Kodi add-on, so compare those with the existing files.

## Commit messages

    :<gitmoji>: <action> (<scope>): <message in English, ending with a period>.

For example:

    :bug: fix (config): Prevent lost settings on concurrent saves.

The most common ones are:

| Gitmoji | Action | Use for |
|---|---|---|
| `:sparkles:` | `feat` | New feature |
| `:globe_with_meridians:` | `feat` | Translations |
| `:bug:` | `fix` | Bug fix |
| `:lock:` | `fix` | Security or privacy |
| `:zap:` | `perf` | Performance |
| `:recycle:` | `refactor` | Change with no visible effect |
| `:fire:` | `refactor` | Removed code |
| `:memo:` | `docs` | Documentation |
| `:white_check_mark:` | `test` | Tests |
| `:wrench:` | `chore` | Tools and configuration |

Common scopes are `airplay`, `addon`, `cast`, `computer`, `config`, `connection`, `desktop`, `elementum`, `files`, `i18n`, `installer`, `keyboard`, `kodi`, `phone`, `player`, `repo`, `rtc`, `shortcuts`, `stream`, `tv` and `web`.

Change one file per commit whenever the program still works at each step. This makes it easy to follow the history of a file.

## Releases

A tag such as `v1.0.0` makes GitHub run `.github/release.sh`, which builds the three programs, packs them with the app and leaves a draft release for review. To try it on your computer:

    podman run --rm -v "$PWD:/src:z" golang:1.25-bookworm /src/.github/release.sh 1.0.0 /src/dist

## Comments

Explain why, not what, and only where the code does not make it clear. Write short sentences, without emojis, dashes or parentheses.
