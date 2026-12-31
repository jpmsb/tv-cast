#!/bin/sh
# Builds the three programs that TV Cast uses and packs them with the app, ready for install.sh, and their sources apart.
# Runs as root in the image golang:1.26-bookworm: .github/release.sh VERSION FOLDER
# An older system than the ones of the users, so that the programs work on newer ones.
set -e
VERSION=$(printf %s "$1" | tr / -); OUT="$2"
cd "$(dirname "$0")/.."
NAME="tvcast-$VERSION-linux-$(uname -m)"
WORK=$(mktemp -d)
sed -i 's/^Components: main$/Components: main non-free/; s/^Types: deb$/Types: deb deb-src/' /etc/apt/sources.list.d/debian.sources
apt-get update -qq
apt-get install -qq -y --no-install-recommends autoconf automake cmake g++ git libtool pkg-config python3 python3-dbus dpkg-dev libfdk-aac-dev libssl-dev \
    libgstreamer1.0-dev libgstreamer-plugins-base1.0-dev libavahi-compat-libdnssd-dev libdbus-1-dev libx11-dev libxext-dev > /dev/null
# The version of these two libraries changes between distributions, so they go inside the programs.
rm /usr/lib/*/libfdk-aac.so
mkdir -p "$WORK/src"
(cd "$WORK/src" && apt-get source -qq fdk-aac libplist > /dev/null)
(cd "$WORK"/src/libplist-*/ && NOCONFIGURE=1 ./autogen.sh && ./configure --prefix=/usr/local --disable-shared --enable-static --with-pic --without-cython && make -j "$(nproc)" install) > "$WORK/libplist.log" 2>&1 || { tail -30 "$WORK/libplist.log"; exit 1; }
cat "$WORK"/src/libplist-*/debian/copyright "$WORK"/src/libplist-*/COPYING.LESSER > "$WORK/LICENSE.libplist"
rm -r "$WORK"/src/*/
git config --global --add safe.directory "$PWD"
mkdir -p "$WORK/$NAME" "$OUT"
git archive HEAD | tar -x -C "$WORK/$NAME"
cd "$WORK/$NAME"
rtc/build.sh
CGO_LDFLAGS="-lm" SOURCES="$WORK/src/doubletake" airplay/build.sh
SOURCES="$WORK/src/uxplay" airplay-rx/build.sh -DNO_MARCH_NATIVE=ON
cp /usr/share/doc/libfdk-aac-dev/copyright airplay/LICENSE.fdk-aac
cp "$WORK/LICENSE.libplist" airplay-rx/
PYTHONPATH=app python3 -B -c "
import installer as i
for part, (name, *_) in i.PARTS.items(): (i.SRC / part / (name + '.sources')).write_text(i.sources(i.SRC, part))"
(cd "$WORK/src/doubletake" && go mod vendor)
cp -r rtc "$WORK/src/tvcast-rtc" && (cd "$WORK/src/tvcast-rtc" && rm -f tvcast-rtc tvcast-rtc.sources && go mod vendor)
# The licenses of what is built into the programs go next to them.
modules() { (cd "$1" && echo "Go" && cat "$(go env GOROOT)/LICENSE" && cd vendor && find . -type f \( -name 'LICENSE*' -o -name 'COPYING*' -o -name 'NOTICE*' -o -name 'PATENTS*' \) | sort | while read -r f; do printf '\n%s\n\n' "${f#./}"; cat "$f"; done); }
modules "$WORK/src/tvcast-rtc" > rtc/LICENSE.modules
modules "$WORK/src/doubletake" > airplay/LICENSE.modules
cp "$WORK/src/uxplay/lib/llhttp/LICENSE-MIT" airplay-rx/LICENSE.llhttp
tar -C "$WORK" -czf "$OUT/$NAME.tar.gz" "$NAME"
tar -C "$WORK" --exclude-vcs --transform "s/^src/tvcast-$VERSION-sources/" -cJf "$OUT/tvcast-$VERSION-sources.tar.xz" src
cd "$OUT" && sha256sum "$NAME.tar.gz" "tvcast-$VERSION-sources.tar.xz" > SHA256SUMS
