# AirPlay receiver

To receive the screen and the sound of an iPhone, iPad or Mac, TV Cast uses [UxPlay][uxplay], under the GPL-3.0 license. The program is not included here.

If your distribution has a `uxplay` package, install it and TV Cast will find it. Otherwise, build it:

    ./build.sh

The script downloads the revision written in `.rev` and creates the `uxplay` file here, which TV Cast prefers over the one of the system. It needs git, cmake, make, g++, pkg-config and the development files of libplist, OpenSSL, GStreamer and Avahi. The installer can do this for you and shows the package names.

Then turn on the receiver in the **Receive** tab. The computer appears in the AirPlay list of the devices on the same network.

Behind a firewall, open the ports 7100 to 7102, TCP and UDP, and the mDNS service.

Videos protected by DRM do not appear.

[uxplay]: https://github.com/FDH2/UxPlay
