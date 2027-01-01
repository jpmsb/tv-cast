# AirPlay sender

The AirPlay 2 mode uses [doubletake][doubletake], an AirPlay sender for Linux under the LGPL-3.0-or-later license. This folder has the changes TV Cast needs and the script that builds it. The program itself is not included.

    ./build.sh

The script downloads the revision written in `.rev`, applies `tvcast.patch` and creates the `doubletake` file here. It needs git, Go and gcc. The installer can do this for you.

## What the patch changes

- Sends the sound in AAC-ELD, the only format that worked on the TV used for testing. Set `TVCAST_AIRPLAY_AACELD=0` to go back to ALAC.
- Opens the fdk-aac library of the system when the sound starts, instead of being built with it. Without the library, only the picture is sent.
- Uses the screen capture already opened by TV Cast, which allows the virtual monitor and avoids a second permission dialog.
- Waits up to 5 seconds when the network or the TV stops receiving, and tells the app, which then reconnects.
- Uses small sound buffers, so the sender does not discard the sound as late.
- Lowers the bitrate when the network falls behind and raises it again later.
- Changes how the picture is captured and encoded, to avoid graphics driver problems found in testing.
- Accepts TV events without a sequence number.

## Pairing

The TV shows a PIN the first time. The pairing is kept in `~/.config/tvcast-airplay.json`. Delete this file to pair again.

## Problems with the sound

TV Cast asks for a delay of 250 ms, since shorter values cut the sound on the 2.4 GHz Wi-Fi used for testing. To try another value, quit TV Cast in the tray icon and open it with:

    TVCAST_AIRPLAY_EXTRA="-target-latency-ms 400" ~/.local/bin/tvcast

[doubletake]: https://github.com/alchemy/doubletake
