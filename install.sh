#!/bin/sh
# Install ns2ds5 from this folder, wherever it is. Safe to run again (that is
# also how to update):   sudo ./install.sh
# Remove it again:       sudo ./uninstall.sh
set -eu
here=$(dirname "$(readlink -f "$0")")
. "$here/udev/setup-common.sh"

# Check everything before changing anything.
[ -x /usr/bin/python3 ] || die "Python 3 is missing. Install python3 and run this again."
as_user /usr/bin/python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' ||
    die "Python is too old: 3.11 or newer is needed."
sdl=$(as_user /usr/bin/python3 -I -c '
import sys
sys.path.insert(0, sys.argv[1])
try:
    from ns2ds5 import sdl
except (OSError, AttributeError):       # not there, or lacks functions we use
    print("missing")
else:
    v = sdl.lib.SDL_GetVersion()
    print("ok" if v >= 3004000 else sdl.version())' "$here") ||
    die "$user cannot run ns2ds5 from $here."
case $sdl in
    ok) ;;
    missing) die "SDL3 is missing or too old. Install it (Fedora: sudo dnf install SDL3, Arch: sudo pacman -S sdl3, Debian/Ubuntu: sudo apt install libsdl3-0) and run this again." ;;
    *) die "SDL3 $sdl is too old: 3.4 or newer is needed." ;;
esac
case $here in *[\"\\%\$]*) die "The folder name must not contain \" \\ % or \$: $here" ;; esac
if [ -e "$command" ] && [ ! -L "$command" ]; then
    die "$command exists and is not ours. Move it away and run this again."
fi

# System part: who may create virtual pads, and start when a pad connects.
install -m 644 "$here/udev/70-ns2ds5.rules" "$rules"
install -m 644 "$here/udev/ns2ds5.conf" "$module"
modprobe uhid
udevadm control --reload
udevadm trigger --subsystem-match=misc --sysname-match=uhid
udevadm settle

# User part. The unit is written, not linked: it has to name this folder.
as_user mkdir -p "$home/.local/bin" "$home/.config/systemd/user"
as_user ln -sfn "$here/bin/ns2ds5" "$command"
as_user rm -f "$unit"
sed -e "s|^ExecStart=.*|ExecStart=\"$(sed_text "$here")/bin/ns2ds5\" run --exit-on-disconnect|" \
    -e "s|^Documentation=.*|Documentation=\"file://$(sed_text "$here")/README.md\"|" \
    "$here/systemd/ns2ds5.service" | as_user tee "$unit" >/dev/null
if user_systemd daemon-reload; then
    # Loads the new version, and picks up a pad that is already connected.
    # Without a pad it leaves by itself after a few seconds.
    user_systemd restart --no-block ns2ds5.service || true
else
    echo "Log out and in once, so that your session knows ns2ds5."
fi

echo "ns2ds5 is installed. Connect a gamepad, then run:  ns2ds5 config"
# shellcheck disable=SC2016  # the user's shell expands it, not ours
case ":$(as_user sh -lc 'echo "$PATH"' 2>/dev/null):" in
    *":$home/.local/bin:"*) ;;
    *) echo "(If the command is not found: $command config)" ;;
esac
echo "Keep this folder: ns2ds5 runs from $here"
