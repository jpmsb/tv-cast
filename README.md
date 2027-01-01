# TV Cast

TV Cast connects a Linux computer to an LG webOS TV. It casts the screen, plays videos on the TV, turns the phone into a remote control and sends to the TV what you play in Kodi.

Everything happens on your home network. There is no account, no cloud service and nothing to install on the TV.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/overview-dark.webp">
  <img src="docs/images/overview-light.webp" alt="The TV Cast window with the remote control of the TV and, next to it, the page open on a phone">
</picture>

**For now, only LG TVs with webOS are compatible.** Contributions for other brands are welcome, see [CONTRIBUTING.md][contributing].

## Use of artificial intelligence

Parts of this application, including entire files, were created with artificial intelligence tools.

## What it does

**Cast the screen.** Mirror the desktop, use the TV as an extra virtual monitor or send a single window, with the sound of the computer. There are three ways to send it:

| Mode | When to use it |
|---|---|
| WebRTC | Short delay, in the TV browser. Needs a helper that comes in the ready package |
| fMP4 / MSE | Compatible mode, in the TV browser. Nothing to build |
| AirPlay 2 | Short delay, with the AirPlay receiver of the TV. Needs an optional part |

**Play on the TV.** Send a file, a link or a page such as YouTube. The TV plays the video by itself, so the quality does not depend on a screen capture. Formats that the TV rejects are converted on the computer. Subtitles can be resized, moved and delayed.

**Control the TV.** Remote control, touchpad, keyboard, apps, inputs, volume and power, from the window on the computer or from the phone. Global keyboard shortcuts work from any program.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/desktop-dark.webp">
  <img src="docs/images/desktop-light.webp" alt="Two tabs of the TV Cast window: casting the screen and controlling the TV">
</picture>

**Use the phone.** A web page for the phone, with nothing to install, that controls the TV and Kodi. On the phones you authorize, it also opens the files of the computer and can control it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/phone-dark.webp">
  <img src="docs/images/phone-light.webp" alt="Four screens of the phone page: TV remote, touchpad of the computer, Kodi menus and files of the computer">
</picture>

The same page also opens in the browser of a computer, with the tabs on the side.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/browser-dark.webp">
  <img src="docs/images/browser-light.webp" alt="The page open in the browser of a computer, with the Kodi menu">
</picture>

**Use Kodi.** With the add-on, a video started in Kodi plays on the TV while Kodi stays on the computer. The phone shows the Kodi menus and lists, unfinished videos and the torrents of Elementum.

**Media controls.** What plays on the TV appears in the media controls of the desktop and answers to the media keys of the keyboard. With [KDE Connect][kdeconnect], it also reaches the lock screen of an Android phone. For the apps of the TV, only the name of the app is known, not the title or the time.

KDE Connect pauses the media of the computer when the phone gets a call, and now this includes the TV. You can turn this off in the settings of KDE Connect, or turn off the media controls in TV Cast.

**Receive AirPlay.** An iPhone, iPad or Mac can mirror its screen and play sound on the computer. Needs an optional part.

## Requirements

- An LG TV with webOS, on the same network as the computer. TV Cast was developed and tested with one model, the LG 43UQ7500PSF. Others may behave differently.
- Linux with KDE Plasma on Wayland. On other desktops, casting the screen and controlling the computer may not work.
- Python 3.11 or newer, PyQt6, GStreamer with PipeWire, and FFmpeg with the H.264 encoder.
- To build the optional parts yourself, Go and the tools that the installer shows. The ready package for x86_64 does not need them.

The installer checks all of this, shows the commands that install what is missing and can run them if you agree. It knows the package names of openSUSE, Fedora, Debian, Ubuntu and Arch. The installation was tested on openSUSE Tumbleweed, Fedora, Debian 13, Ubuntu 24.04 and Arch. Daily use was only tested on openSUSE, so corrections for the others are welcome.

## Install

Download `tvcast-<version>-linux-x86_64.tar.gz` from the Releases page, extract it, open a terminal in its folder and run:

    ./install.sh

The package brings the programs of the WebRTC and AirPlay modes already built. You can also clone this repository, and then the installer offers to build them.

For the sound over AirPlay, some TVs also need the fdk-aac library of your system. It is not in the package because its license does not cover the patents of the format. The installer shows how to get it.

Run it as your user, not as root. It only asks for the administrator password if you agree to install what is missing. It copies the app to `~/.local/share/tvcast`, adds it to the menu and asks before each optional step: starting with the computer, opening the files of the computer from the phone, building the extra modes and installing the Kodi add-on. If it leaves a part out, install the packages it shows and run it again.

| Command | What it does |
|---|---|
| `./install.sh --check` | Only shows what is missing on this computer |
| `./install.sh --yes` | Asks nothing and uses the default answers. It never installs anything in the system, stops if something required is missing and does not build the AirPlay parts |

To update, run `install.sh` from the newer copy. To remove, run `~/.local/share/tvcast/uninstall.sh`, which asks before deleting your settings.

To run it from the downloaded folder instead, use `python3 app/tvcast_qt.py`. This also adds that copy to the menu and to the programs that start with the system.

## First steps

1. Turn on the TV, open TV Cast and press **Connect**. The app looks for the TV on the network. If it is not found, type its IP address.
2. Accept the pairing request that appears on the TV. This happens only once.
3. In the **Cast** tab, choose the transport and the source and press **Start casting**. If WebRTC was not built, choose fMP4 / MSE. KDE may ask which screen to share.
4. For the phone, press the phone button at the top of the window and point the camera at the QR code.

If the computer has a firewall, the installer shows the command that opens the ports used by the TV and the phone.

### Control the computer and its files from the phone

Both are off by default. The installer asks whether to allow access to the files. You can change both later in the same window as the QR code. The first time, KDE asks whether to allow the control.

Both work only through the secure link and only on authorized phones, which are the ones that opened the link of the QR code and the ones you allow on the computer when they ask.

The certificate of the secure link is made by your own computer, so the browser shows a warning on the first visit. Accept it to go on. On Android, **Settings** > **Install on the phone** explains how to trust the certificate.

### Kodi

Restart Kodi after installing the add-on and turn it on in **Add-ons** > **My add-ons** > **Services** > **TV Cast**. The add-on needs TV Cast running on the same computer.

TV Cast can also apply small optional improvements to Elementum, a Kodi add-on by elgatito. It always asks first and can undo them. See [elementum/README.md][elementum].

## Privacy and security

- The page for the phone is open to the local network and protected by a secret key, which is part of the link in the QR code. Do not share that link.
- The QR code uses HTTPS while file access, computer control or the secure link is on. With all of them off, the link is plain HTTP and the key crosses your network unencrypted. Never expose the ports of TV Cast to the internet.
- The files of the computer are limited to your home folder and to the drives mounted in `/run/media`, `/media` and `/mnt`. Hidden files never appear.
- Deleting a file moves it to the Trash. Two actions delete for good, always after a confirmation: emptying the Trash and deleting torrents.

## Known limits

- Videos protected by DRM, such as those of most streaming services, cannot be played directly on the TV, and their picture does not arrive when an iPhone casts to the computer.
- Miracast is not supported.
- The interface is available in English and Brazilian Portuguese and follows the language of the system. You can choose another one in the appearance settings.

## Contributing

See [CONTRIBUTING.md][contributing] for how the code is organized, how to run the tests and how to add a language.

## License and credits

TV Cast is free software under the GNU General Public License, version 3. See [LICENSE][license].

It works with these projects, which are not in this repository and keep their own licenses. The ready package brings doubletake, UxPlay and Pion WebRTC, and their sources are next to it on the Releases page:

- [doubletake][doubletake], the AirPlay sender, LGPL-3.0-or-later.
- [UxPlay][uxplay], the AirPlay receiver, GPL-3.0.
- [Elementum][el] and [Elementum Burst][burst], Kodi add-ons by elgatito, MIT.
- [yt-dlp][ytdlp], [FFmpeg][ffmpeg], [GStreamer][gst] and [Pion WebRTC][pion].

TV Cast is not affiliated with LG, Apple, Kodi or Elementum.

[elementum]: elementum/README.md
[contributing]: CONTRIBUTING.md
[license]: LICENSE
[kdeconnect]: https://kdeconnect.kde.org
[doubletake]: https://github.com/alchemy/doubletake
[uxplay]: https://github.com/FDH2/UxPlay
[el]: https://github.com/elgatito/plugin.video.elementum
[burst]: https://github.com/elgatito/script.elementum.burst
[ytdlp]: https://github.com/yt-dlp/yt-dlp
[ffmpeg]: https://ffmpeg.org
[gst]: https://gstreamer.freedesktop.org
[pion]: https://github.com/pion/webrtc
