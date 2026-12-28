# Optional improvements for Elementum

[Elementum][el] and [Elementum Burst][burst] are Kodi add-ons by **elgatito**, released under the MIT License. They are not part of TV Cast and are not distributed here. This folder only has small patches for them, and TV Cast works without these patches.

| Patch | What it changes |
|---|---|
| `plugin.video.elementum-0.1.121.patch` | Shows the countries in Brazilian Portuguese, recognizes the Portuguese of Kodi, revises the Brazilian Portuguese texts and counts down the seconds on the button of the questions that close by themselves |
| `script.elementum.burst-0.0.104.patch` | Revises the Brazilian Portuguese texts |

The version in the name is the one the patch was made for.

## Apply and undo

TV Cast never changes Elementum without asking. The app and the installer offer the improvements when Kodi is in Brazilian Portuguese and Elementum does not have them yet.

You can apply or undo them at any time, in the **Play media** tab on the computer or in **Settings** > **Improvements for Elementum** on the phone. Restart Kodi afterwards.

An update of Elementum replaces the changed files. TV Cast notices it and offers the improvements again. If a new version is too different, nothing is changed.

## Licenses

The patches contain parts of the original files, so they stay under the MIT License of each project: `LICENSE.elementum` and `LICENSE.burst`.

[el]: https://github.com/elgatito/plugin.video.elementum
[burst]: https://github.com/elgatito/script.elementum.burst
