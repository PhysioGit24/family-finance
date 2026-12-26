#!/usr/bin/env bash
# Creates an encrypted volume (LUKS2 in a file) for the app's data, without touching
# the rest of the disk. Run once, as root:  sudo ./deploy/setup-encrypted-volume.sh
set -euo pipefail

IMG=${IMG:-/var/lib/finance-volume.img}
SIZE=${SIZE:-2G}
NAME=finance-data
MNT=${MNT:-/srv/finance}

[[ $EUID -eq 0 ]] || { echo "Run with sudo."; exit 1; }
command -v cryptsetup >/dev/null || apt-get install -y cryptsetup

if [[ -e $IMG ]]; then
  echo "$IMG already exists; not touching it."; exit 1
fi

echo "Creating $SIZE encrypted volume at $IMG, mounted at $MNT."
echo "You will choose a passphrase. Store it in your password manager: without it the data is unrecoverable."
# A mistyped passphrase must not leave the new file behind, or the next run refuses. Only reached
# when this run creates it.
trap 'rm -f "$IMG"' EXIT
fallocate -l "$SIZE" "$IMG"
chmod 600 "$IMG"
cryptsetup luksFormat --type luks2 "$IMG"
cryptsetup open "$IMG" "$NAME"
trap - EXIT
mkfs.ext4 -q -L finance "/dev/mapper/$NAME"
mkdir -p "$MNT"
mount "/dev/mapper/$NAME" "$MNT"

# App data owned by the container's user (uid 10001); nobody else can read it.
install -d -m 700 -o 10001 -g 10001 "$MNT/data" "$MNT/data/backup" "$MNT/data/import"
touch "$MNT/data/.finance-volume" && chown 10001:10001 "$MNT/data/.finance-volume"

cat <<MSG

Done. The volume is open and mounted at $MNT.

After a reboot it is locked. Unlock it with:
  sudo ./deploy/unlock.sh

Optional, if this machine has a TPM chip (check: ls /dev/tpmrm0), you can let it unlock
automatically at boot; see "Automatic unlock" in deploy/SETUP.md.
MSG
