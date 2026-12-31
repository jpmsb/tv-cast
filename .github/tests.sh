#!/bin/sh
# Installs what the tests need on Ubuntu and runs them: .github/tests.sh app|page
# The tests of the page need Chrome, which the machines of GitHub already have.
cd "$(dirname "$0")/.."
SUDO=$([ "$(id -u)" = 0 ] || echo sudo)
$SUDO apt-get update -qq
$SUDO apt-get install -qq -y --no-install-recommends desktop-file-utils ffmpeg git gir1.2-gst-plugins-base-1.0 gir1.2-gstreamer-1.0 iproute2 openssl \
    python3-dbus python3-gi python3-pyqt6 python3-pyqt6.qtqml python3-pyqt6.qtsvg > /dev/null || exit 1
export QT_QPA_PLATFORM=offscreen
fail=0
for t in tests/test_*.py; do
    case "$1:$t" in page:tests/test_page.py) ;; page:*|*:tests/test_page.py) continue ;; esac
    echo "== $t"; /usr/bin/python3 -W ignore "$t" || fail=1
done
exit $fail
