#!/bin/sh
# Remove ns2ds5:  sudo ./uninstall.sh
# Your button mappings and this folder stay. To remove the mappings too:
#                 sudo ./uninstall.sh --all
set -eu
here=$(dirname "$(readlink -f "$0")")
. "$here/udev/setup-common.sh"
case ${1:-} in
    ''|--all) ;;
    *) die "usage: sudo ./uninstall.sh [--all]" ;;
esac

user_systemd stop ns2ds5.service 2>/dev/null || true
as_user rm -f "$unit"
user_systemd daemon-reload 2>/dev/null || true
# Only the command we made: a link to some copy of bin/ns2ds5.
case $(readlink "$command" 2>/dev/null || true) in
    */bin/ns2ds5) as_user rm -f "$command" ;;
esac
rm -f "$rules" "$module"
udevadm control --reload || true
udevadm trigger --subsystem-match=misc --sysname-match=uhid || true

if [ "${1:-}" = --all ]; then
    as_user rm -rf "$home/.config/ns2ds5" "$home/.local/state/ns2ds5"
    echo "ns2ds5 is removed, with your button mappings."
else
    echo "ns2ds5 is removed. Your button mappings are kept in $home/.config/ns2ds5"
fi
# A game started through a command that is gone does not start at all.
if as_user grep -qs "ns2ds5 wrap" "$home"/.local/share/Steam/userdata/*/config/localconfig.vdf; then
    echo "NOTE: a Steam game still has 'ns2ds5 wrap' in its launch options."
    echo "      Remove it there, or that game will not start."
fi
