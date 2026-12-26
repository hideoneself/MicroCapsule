#!/bin/bash
set -Eeuo pipefail

test "$(id -u)" = 0
script_dir=$(cd "$(dirname "$0")" && pwd -P)
release=$(cd "$script_dir/../.." && pwd -P)
test "$release" = "$(readlink -f /opt/microcapsule/current)" || {
    echo 'Install NAS helper only from the active signed release' >&2; exit 1;
}
test "$(stat -c %u "$release")" = 0
test "$(stat -c %u "$script_dir/mount.py")" = 0
test "$(stat -c %u "$release/app/services/nas_policy.py")" = 0
id micro >/dev/null
for x in mount.cifs mount.nfs4 systemctl; do
    command -v "$x" >/dev/null || { echo "Missing NAS component: $x" >&2; exit 1; }
done
test -d /etc/polkit-1/rules.d
test ! -L /mnt/microcapsule
if [ -e /mnt/microcapsule ]; then
    test -d /mnt/microcapsule
    test "$(stat -c %u /mnt/microcapsule)" = 0
    test "$(stat -c %a /mnt/microcapsule)" = 755
fi

helper=/usr/local/lib/microcapsule-nas
unit=/etc/systemd/system/microcapsule-nas-action.service
rule=/etc/polkit-1/rules.d/49-microcapsule-nas.rules
tmpfiles=/etc/tmpfiles.d/microcapsule-nas.conf
for target in "$helper/mount.py" "$helper/nas_policy.py" "$unit" "$rule" "$tmpfiles"; do
    test ! -e "$target" || { echo "NAS helper already installed: $target" >&2; exit 1; }
done

cleanup() {
    rm -f "$helper/mount.py" "$helper/nas_policy.py" "$unit" "$rule" "$tmpfiles"
    systemctl daemon-reload || true
}
trap cleanup ERR
install -d -m 0755 -o root -g root "$helper" /mnt/microcapsule
install -m 0644 -o root -g root "$script_dir/mount.py" "$release/app/services/nas_policy.py" "$helper/"
printf '%s\n' 'd /run/microcapsule-nas 0700 micro - -' > "$tmpfiles"
systemd-tmpfiles --create "$tmpfiles"
cat > "$unit" <<'UNIT'
[Unit]
Description=MicroCapsule single NAS mount operation
[Service]
Type=oneshot
User=root
Group=root
UMask=0077
NoNewPrivileges=yes
CapabilityBoundingSet=CAP_SYS_ADMIN CAP_DAC_OVERRIDE CAP_DAC_READ_SEARCH
RestrictSUIDSGID=yes
LockPersonality=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
TimeoutStartSec=32
ExecStart=/usr/bin/python3 -ISB /usr/local/lib/microcapsule-nas/mount.py
UNIT
cat > "$rule" <<'RULE'
polkit.addRule(function(action, subject) {
    if (subject.user == "micro" && action.id == "org.freedesktop.systemd1.manage-units" &&
        action.lookup("unit") == "microcapsule-nas-action.service" &&
        action.lookup("verb") == "start") return polkit.Result.YES;
});
RULE
chmod 0644 "$unit" "$rule" "$tmpfiles"
systemctl daemon-reload
trap - ERR
echo 'NAS helper installed'
