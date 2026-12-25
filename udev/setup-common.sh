# Shared by install.sh and uninstall.sh; not run by itself.
# Sets who we install for, and where things go.
die() { echo "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "Run it with sudo:  sudo $0"
user=${SUDO_USER:-}
if [ -z "$user" ] || [ "$user" = root ]; then
    die "Run it with sudo from your own account, not as root: ns2ds5 belongs to a user."
fi
uid=$(id -u "$user")
home=$(getent passwd "$user" | cut -d: -f6)

command=$home/.local/bin/ns2ds5
unit=$home/.config/systemd/user/ns2ds5.service
rules=/etc/udev/rules.d/70-ns2ds5.rules
module=/etc/modules-load.d/ns2ds5.conf

# Everything in the home folder is done as its owner, never as root.
as_user() {
    setpriv --reuid "$uid" --regid "$(id -g "$user")" --init-groups -- \
        env HOME="$home" XDG_RUNTIME_DIR="/run/user/$uid" USER="$user" \
        DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@"
}
user_systemd() { as_user systemctl --user "$@"; }
sed_text() { printf '%s' "$1" | sed 's/[&|]/\\&/g'; }
