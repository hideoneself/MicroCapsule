#!/bin/bash
# Run on a networked Ubuntu 24.04 machine matching the destination architecture.
set -euo pipefail
[ "$#" = 0 ] || {
    echo 'Run without signing keys or arguments. Sign with build_dist.py on the offline build machine.' >&2; exit 1;
}
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
. /etc/os-release
[ "${ID:-}" = ubuntu ] && [ "${VERSION_ID:-}" = 24.04 ] || {
    echo 'Use Ubuntu 24.04 matching the destination architecture.' >&2; exit 1;
}
python3 -c 'import sys; assert sys.version_info[:2] == (3, 12), "Python 3.12 required"'
STAGE=$(mktemp -d "$SCRIPT_DIR/.wheels-build.XXXXXX")
trap 'rm -rf "$STAGE"' EXIT
python3 -m venv "$STAGE/venv"
"$STAGE/venv/bin/python" -m pip download --only-binary=:all: \
    -r "$SCRIPT_DIR/requirements.lock.txt" -d "$STAGE/wheels"
# Prove the complete set resolves without the network, including native wheels.
"$STAGE/venv/bin/python" -m pip install --no-index --only-binary=:all: \
    --find-links="$STAGE/wheels" -r "$SCRIPT_DIR/requirements.lock.txt"
"$STAGE/venv/bin/python" -m pip check
"$STAGE/venv/bin/python" - "$STAGE/wheels" <<'PY'
import hashlib, json, pathlib, platform, sys
root = pathlib.Path(sys.argv[1])
(root / 'target.json').write_text(json.dumps({
    'ubuntu': '24.04', 'python': '3.12', 'architecture': platform.machine(),
}, indent=2) + '\n')
with (root / 'SHA256SUMS').open('w') as checksums:
    for file in sorted(root.glob('*.whl')):
        checksums.write(hashlib.sha256(file.read_bytes()).hexdigest() + '  ' + file.name + '\n')
PY
# Resolve OS packages against an empty dpkg status so packages already installed
# on this preparation host do not silently disappear from the signed bundle.
DEBS="$STAGE/wheels/os-packages"
mkdir -p "$DEBS/partial"
sudo apt-get update
sudo apt-get -y --download-only --no-install-recommends -o Dir::State::status=/dev/null \
    -o "Dir::Cache::archives=$DEBS" install python3-venv bubblewrap ca-certificates apparmor zstd postgresql-19 systemd-sysv cifs-utils nfs-common polkitd
touch "$STAGE/wheels/postgresql-19"
sudo chown -R "$(id -u):$(id -g)" "$DEBS"
rmdir "$DEBS/partial"
rm -f "$DEBS/lock"
# Check that the supplied deb set resolves with downloads prohibited.
sudo apt-get --simulate --no-download --no-install-recommends -o Dir::State::status=/dev/null \
    -o "Dir::Cache::archives=$DEBS" install "$DEBS/"*.deb
if [ -e "$SCRIPT_DIR/wheels" ]; then
    mv "$SCRIPT_DIR/wheels" "$SCRIPT_DIR/wheels.backup.$(date +%Y%m%d%H%M%S)"
fi
mv "$STAGE/wheels" "$SCRIPT_DIR/wheels"
echo 'Offline dependencies prepared in backend/wheels. Transfer to the offline signing machine and run build_dist.py there.'
