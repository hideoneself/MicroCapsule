#!/bin/bash
# Run this installer and its adjacent deploy/systemd files from a trusted checkout.
set -Eeuo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SYSTEM_PYTHON="${SYSTEM_PYTHON:-/usr/bin/python3}"
INSTALL_DIR=/opt/microcapsule
CONFIG_FILE="$INSTALL_DIR/data/config.ini"
SERVICE_NAME=microcapsule
PLATFORM_USER=micro
ALLOW_ONLINE="${ALLOW_ONLINE:-0}"
PACKAGE="${SCRIPT_DIR}/../platform_dist.tar.gz"
UPDATER_HOME=/usr/local/lib/microcapsule-updater
UPDATER_VAR=/var/lib/microcapsule-updater
TRUST_DIR=/etc/microcapsule/release-trust
DB_ADMIN_CREDENTIALS=/etc/microcapsule/db-admin-credentials
UNIT_DIR=/etc/systemd/system
UNITS=(microcapsule-updater.service microcapsule-updater.path microcapsule-updater.timer)
UPDATER_MODULES=(operations upgrades release_signing release_trust update_jobs update_engine)
UPDATER_TOOLS=(updater healthcheck postgresql_cli)
PROFILE_SOURCE="$SCRIPT_DIR/deploy/apparmor/microcapsule"
log() { printf '[INFO] %s\n' "$*"; }
fail() { printf '[ERROR] %s\n' "$*" >&2; exit 1; }
usage() {
    fail 'Usage: install.sh [--check-package archive | --package archive] --trust-key-id KEY_ID --trust-key /path/to/out-of-band.pub [--db-admin-client CLIENT_IP_OR_CIDR] [--setup-config ROOT_ONLY_JSON]'
}

CHECK_ONLY=0
KEY_ID=""
TRUST_KEY=""
DB_ADMIN_CLIENT=""
SETUP_CONFIG=""
while [ "$#" -gt 0 ]; do
    [ "$#" -ge 2 ] || usage
    case "$1" in
        --check-package) CHECK_ONLY=1; PACKAGE="$2" ;;
        --package) PACKAGE="$2" ;;
        --trust-key-id) KEY_ID="$2" ;;
        --trust-key) TRUST_KEY="$2" ;;
        --db-admin-client) DB_ADMIN_CLIENT="$2" ;;
        --setup-config) SETUP_CONFIG="$2" ;;
        *) usage ;;
    esac
    shift 2
done
[ -n "$KEY_ID" ] && [ -n "$TRUST_KEY" ] || usage
if [ "$CHECK_ONLY" = 0 ]; then
    [ "$(id -u)" = 0 ] || fail 'Run with sudo.'
    SYSTEM_PYTHON=/usr/bin/python3
    export PATH=/usr/sbin:/usr/bin:/sbin:/bin
    umask 022
    . /etc/os-release
    [ "${ID:-}" = ubuntu ] && [ "${VERSION_ID:-}" = 24.04 ] || fail 'This installer targets Ubuntu 24.04 only.'
    "$SYSTEM_PYTHON" -I -c 'import sys; assert sys.version_info[:2] == (3, 12), "Python 3.12 required"'
fi

if [ "$CHECK_ONLY" = 1 ]; then
    STAGE=$(mktemp -d)
else
    STAGE=$(mktemp -d -p /tmp)
fi
trap 'rm -rf -- "$STAGE"' EXIT

# OpenSSL is part of the bootstrap host. Never use Python modules or wheels
# obtained from the archive to establish whether they are safe to install.
"$SYSTEM_PYTHON" -I - "$PACKAGE" "$TRUST_KEY" "$KEY_ID" "$STAGE" <<'PY'
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile


def verify(package, public_file, key_id, stage):
    token = r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
    if not re.fullmatch(token, key_id):
        raise ValueError("Invalid trust key ID")
    fd = os.open(public_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Public key must be a regular file")
        raw_key = stream.read(257)
    if len(raw_key) > 256:
        raise ValueError("Public key exceeds size limit")
    public_text = raw_key.strip()
    public = base64.b64decode(public_text, validate=True)
    if len(public) != 32 or base64.b64encode(public) != public_text:
        raise ValueError("Trust key must be a base64 Ed25519 public key")
    forbidden = {
        "apps", "data", "uploads", "logs", "backups", "venv", "config.ini",
        "runtime-debs", "trust", "release-trust", "etc",
    }
    root = stage / "backend"
    root.mkdir()
    sizes = {"release.json": 1024**2, "release.sig": 88}
    files = {}
    seen = set()
    total = 0
    fd = os.open(package, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as package_stream, tarfile.open(fileobj=package_stream, mode="r|gz") as archive:
        info = os.fstat(package_stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 1024**3:
            raise ValueError("Invalid release archive type or size")
        for member in archive:
            name = member.name
            parts = name.split("/")
            if (len(seen) >= 10002 or name in seen or parts[0] != "backend"
                    or any(not part or part.startswith(".") for part in parts)
                    or "\\" in name or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
                    or (len(parts) == 1 and not member.isdir())
                    or (len(parts) > 1 and parts[1] in forbidden)
                    or parts[1:3] == ["deploy", "systemd"]
                    or name.endswith((".service", ".path", ".socket", ".timer"))
                    or not (member.isfile() or member.isdir()) or member.issparse()):
                raise ValueError("Unsafe or duplicate archive path")
            seen.add(name)
            if member.isdir():
                if member.size:
                    raise ValueError("Invalid archive directory size")
                continue
            relative = "/".join(parts[1:])
            total += member.size
            if member.size < 0 or total > 8 * 1024**3 or member.size > sizes.get(relative, 2 * 1024**3):
                raise ValueError("Archive expansion limit exceeded")
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as source, destination.open("xb") as output:
                shutil.copyfileobj(source, output, 1024 * 1024)
            if destination.stat().st_size != member.size:
                raise ValueError("Archive size mismatch")
            if relative not in sizes:
                with destination.open("rb") as stream:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                    files[relative] = digest.hexdigest()

    manifest_path = root / "release.json"
    raw = manifest_path.read_bytes()
    manifest = json.loads(raw)
    fields = {"format", "ubuntu", "python", "built_at", "version", "commit",
              "migration_head", "asset_version", "key_id", "files"}
    if (not isinstance(manifest, dict) or set(manifest) != fields
            or type(manifest["format"]) is not int or manifest["format"] != 2
            or json.dumps(manifest, sort_keys=True, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8") != raw
            or manifest["ubuntu"] != "24.04" or manifest["python"] != "3.12"
            or manifest["key_id"] != key_id):
        raise ValueError("Unsupported release metadata or untrusted release key ID")
    for field in ("version", "commit", "migration_head"):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}", manifest[field]):
            raise ValueError("Invalid release metadata")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", manifest["asset_version"]):
        raise ValueError("Invalid asset version")
    if not manifest["built_at"].endswith("Z"):
        raise ValueError("Invalid release build time")
    datetime.datetime.fromisoformat(manifest["built_at"][:-1] + "+00:00")
    signature_text = (root / "release.sig").read_bytes()
    signature = base64.b64decode(signature_text, validate=True)
    if len(signature) != 64 or base64.b64encode(signature) != signature_text:
        raise ValueError("Invalid release signature encoding")
    (stage / "release.der").write_bytes(bytes.fromhex("302a300506032b6570032100") + public)
    (stage / "release.signature").write_bytes(signature)
    result = subprocess.run(
        ["openssl", "pkeyutl", "-verify", "-pubin", "-keyform", "DER", "-rawin",
         "-inkey", stage / "release.der", "-in", manifest_path, "-sigfile", stage / "release.signature"],
        capture_output=True,
    )
    if result.returncode:
        raise ValueError("Release signature verification failed")
    required = {
        "requirements.lock.txt", "app/main.py", "app/run.py", "config.ini.example",
        "alembic.ini", "deploy/apparmor/microcapsule", "tools/check_bubblewrap.py",
        "tools/healthcheck.py", "tools/updater.py", "tools/postgresql_cli.py", "tools/offline_setup_config.py", "app/services/bubblewrap.py",
        "app/services/app_lifecycle.py", "app/services/container_runtime.py",
        "app/services/maintenance.py", "app/services/sandbox_check.py",
        "app/services/operations.py", "app/services/upgrades.py", "app/services/release_trust.py",
        "app/services/release_signing.py", "app/services/update_jobs.py", "app/services/update_engine.py",
    }
    if not required.issubset(files) or manifest["files"] != files:
        raise ValueError("Incomplete release or file inventory/checksum mismatch")
    (stage / "verified.pub").write_bytes(public_text + b"\n")


try:
    verify(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
except (OSError, ValueError, TypeError, AttributeError, tarfile.TarError) as exc:
    sys.exit(f"Release package rejected: {exc}")
print("Signed package validation passed")
PY
[ "$CHECK_ONLY" = 0 ] || exit 0
PAYLOAD="$STAGE/backend"
DB_ADMIN_USERNAME=microcapsule_db_admin
DB_ADMIN_PASSWORD=""
DB_REMOTE=0
DB_MODE=local
EXTERNAL_DB_HOST=""
EXTERNAL_DB_PORT=5432
EXTERNAL_DB_NAME=""
EXTERNAL_DB_USERNAME=""
EXTERNAL_DB_PASSWORD=""
PLATFORM_PORT=8080
if [ -n "$SETUP_CONFIG" ]; then
    install -m 0600 /dev/null "$STAGE/setup-fields"
    "$SYSTEM_PYTHON" -I "$SCRIPT_DIR/tools/offline_setup_config.py" emit "$SETUP_CONFIG" > "$STAGE/setup-fields" ||
        fail 'Invalid root-only web installer configuration.'
    mapfile -d '' -t SETUP_FIELDS < "$STAGE/setup-fields"
    rm -f "$STAGE/setup-fields"
    [ "${#SETUP_FIELDS[@]}" = 13 ] || fail 'Incomplete web installer configuration.'
    PLATFORM_PORT="${SETUP_FIELDS[2]}"
    DB_REMOTE="${SETUP_FIELDS[3]}"
    DB_ADMIN_CLIENT="${SETUP_FIELDS[4]}"
    DB_ADMIN_USERNAME="${SETUP_FIELDS[5]}"
    DB_ADMIN_PASSWORD="${SETUP_FIELDS[6]}"
    DB_MODE="${SETUP_FIELDS[7]}"
    EXTERNAL_DB_HOST="${SETUP_FIELDS[8]}"
    EXTERNAL_DB_PORT="${SETUP_FIELDS[9]}"
    EXTERNAL_DB_NAME="${SETUP_FIELDS[10]}"
    EXTERNAL_DB_USERNAME="${SETUP_FIELDS[11]}"
    EXTERNAL_DB_PASSWORD="${SETUP_FIELDS[12]}"
    unset SETUP_FIELDS
elif [ -n "$DB_ADMIN_CLIENT" ]; then
    DB_REMOTE=1
fi
if [ -d "$PAYLOAD/wheels" ]; then
    "$SYSTEM_PYTHON" -I - "$PAYLOAD/wheels/target.json" <<'PYTARGET'
import json
from pathlib import Path
import platform
import sys

target = json.loads(Path(sys.argv[1]).read_text())
if target != {"ubuntu": "24.04", "python": "3.12", "architecture": platform.machine()}:
    sys.exit("Signed offline dependencies target a different system")
PYTARGET
fi

install_system_packages() {
    local debs=()
    local selected=()
    local apt_options=(
        -o Dir::Etc::sourcelist=/dev/null
        -o Dir::Etc::sourceparts=-
        --no-remove --no-install-recommends
    )
    local deb package arch query installed state
    shopt -s nullglob
    debs=("$PAYLOAD/wheels/os-packages/"*.deb)
    shopt -u nullglob
    if [ "${#debs[@]}" -gt 0 ]; then
        # These files were checked against the signed release inventory above.
        for deb in "${debs[@]}"; do
            package=$(dpkg-deb -f "$deb" Package)
            if [ "$DB_MODE" = external ] && [ "$package" = postgresql-19 ]; then
                continue
            fi
            arch=$(dpkg-deb -f "$deb" Architecture)
            query="$package"
            if [ "$arch" != all ]; then query="$package:$arch"; fi
            if installed=$(dpkg-query -W -f='${db:Status-Status} ${Version}' "$query" 2>/dev/null); then
                state=${installed%% *}
                # An offline fresh install only needs absent packages. Upgrading every
                # installed base package to the bundle's version can remove Ubuntu
                # server components when exact-version systemd dependencies differ.
                if [ "$state" = installed ]; then
                    continue
                fi
            fi
            selected+=("$deb")
        done
        [ "${#selected[@]}" -gt 0 ] || return 0
        # Disable repository sources while allowing APT to acquire local .deb files.
        apt-get "${apt_options[@]}" --simulate install "${selected[@]}"
        apt-get "${apt_options[@]}" -y install "${selected[@]}"
    elif [ "$ALLOW_ONLINE" = 1 ]; then
        apt-get update
        apt-get install -y "$@"
    else
        fail 'Missing signed OS dependencies. Prepare an offline bundle for this Ubuntu architecture.'
    fi
}

# Package and wheel inputs are authenticated before apt or pip is invoked.
PG19=0
if [ "$DB_MODE" = external ] && [ ! -f "$PAYLOAD/wheels/postgresql-19" ]; then
    fail 'External PostgreSQL mode requires a complete PG19 offline bundle.'
fi
if [ -f "$PAYLOAD/wheels/postgresql-19" ]; then
    PG19=1
    if [ "$DB_REMOTE" = 1 ]; then
        DB_ADMIN_CLIENT=$("$SYSTEM_PYTHON" -I - "$DB_ADMIN_CLIENT" <<'PYIP'
import ipaddress
import sys
try:
    network = ipaddress.ip_network(sys.argv[1], strict=False)
except ValueError as exc:
    raise SystemExit(f'Invalid database admin client IP or CIDR: {exc}')
if (network.network_address.is_multicast or network.network_address.is_unspecified
        or network.prefixlen < (16 if network.version == 4 else 64)):
    raise SystemExit('Database client range is too broad (IPv4 /16, IPv6 /64 minimum)')
print(network)
PYIP
        ) || fail 'Invalid --db-admin-client IP address.'
    fi
    [ ! -e "$INSTALL_DIR" ] && [ ! -L "$INSTALL_DIR" ] ||
        fail 'PostgreSQL bundle requires a fresh installation.'
    if [ "$DB_MODE" = local ]; then
        [ ! -d /etc/postgresql/19/main ] && [ ! -d /var/lib/postgresql/19/main ] ||
            fail 'Existing PostgreSQL cluster detected.'
    fi
    export DEBIAN_FRONTEND=noninteractive
fi
if [ "$PG19" = 1 ] || ! "$SYSTEM_PYTHON" -I -c 'import ensurepip' >/dev/null 2>&1 ||
   ! command -v bwrap >/dev/null || ! command -v apparmor_parser >/dev/null; then
    install_system_packages python3-venv bubblewrap apparmor
fi
if [ "$DB_MODE" = external ]; then
    pg_bin=/usr/lib/postgresql/19/bin
    [ -x "$pg_bin/psql" ] && [ -x "$pg_bin/pg_dump" ] ||
        fail 'PostgreSQL 19 client tools are missing from the offline bundle.'
    DB_CHECK=$(PGPASSWORD="$EXTERNAL_DB_PASSWORD" PGSSLMODE=require PGCONNECT_TIMEOUT=5 \
        timeout 15 "$pg_bin/psql" -XAtw -v ON_ERROR_STOP=1 \
        -h "$EXTERNAL_DB_HOST" -p "$EXTERNAL_DB_PORT" -U "$EXTERNAL_DB_USERNAME" \
        -d "$EXTERNAL_DB_NAME" -c "SELECT current_setting('server_version_num')::int / 10000, (SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()), (SELECT COUNT(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%' AND c.relkind IN ('r','p','v','m','S')), has_schema_privilege(current_user,'public','CREATE')" 2>/dev/null) ||
        fail 'External PostgreSQL connection failed; check IP, TLS, credentials and client access.'
    [ "$DB_CHECK" = '19|t|0|t' ] ||
        fail 'External database must be PostgreSQL 19 over TLS, empty, and writable in public schema.'
    unset DB_CHECK
fi
[ "${ENABLE_APP_USER_ISOLATION:-0}" != 1 ] ||
    fail 'This installer requires Bubblewrap isolation.'
[ -f "$PROFILE_SOURCE" ] || fail 'Trusted AppArmor profile missing.'
for unit in "${UNITS[@]}"; do
    [ -f "$SCRIPT_DIR/deploy/systemd/$unit" ] || fail "Trusted installer unit missing: $unit"
done
for module in "${UPDATER_MODULES[@]}"; do
    [ -f "$SCRIPT_DIR/app/services/$module.py" ] || fail "Trusted updater module missing: $module"
done
for tool in "${UPDATER_TOOLS[@]}"; do
    [ -f "$SCRIPT_DIR/tools/$tool.py" ] || fail "Trusted updater tool missing: $tool"
done

export PIP_CONFIG_FILE=/dev/null
"$SYSTEM_PYTHON" -I -m venv "$STAGE/preflight-venv"
PIP_ARGS=(--only-binary=:all:)
if [ "$ALLOW_ONLINE" != 1 ] || [ -d "$PAYLOAD/wheels" ]; then
    PIP_ARGS+=(--no-index --find-links="$PAYLOAD/wheels")
fi
"$STAGE/preflight-venv/bin/python" -I -m pip --isolated download "${PIP_ARGS[@]}" \
    -r "$PAYLOAD/requirements.lock.txt" -d "$STAGE/resolved-wheels"

if ! id "$PLATFORM_USER" >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$PLATFORM_USER"
fi
PLATFORM_GROUP=$(id -gn "$PLATFORM_USER")
[ "$(id -u "$PLATFORM_USER")" != 0 ] && [ "$(id -g "$PLATFORM_USER")" != 0 ] ||
    fail 'Platform account must be unprivileged.'
APP_PROFILE=/etc/apparmor.d/microcapsule
STATE_DIR="$UPDATER_VAR/state"
declare -a NEW_DIRS=() NEW_FILES=()
APPARMOR_CREATED=0
PLATFORM_STOPPED=0
WAS_ACTIVE=0
WAS_ENABLED=0
NEW_PLATFORM_STARTED=0
PLATFORM_UNIT_REPLACED=0
UPDATER_ENABLE_ATTEMPTED=0
INSTALL_DIR_MODE=""
OLD_VENV=""
NEW_VENV=0
NEW_RELEASE=""
NEW_POINTER=0
CREATED_STORE=""
BACKUP_DATABASE=""
NAS_HELPER_CREATED=0

finish() {
    local code=$?
    trap - EXIT
    set +e
    if [ "$code" != 0 ]; then
        if [ "$NAS_HELPER_CREATED" = 1 ]; then
            rm -f /usr/local/lib/microcapsule-nas/mount.py \
                /usr/local/lib/microcapsule-nas/nas_policy.py \
                /etc/systemd/system/microcapsule-nas-action.service \
                /etc/polkit-1/rules.d/49-microcapsule-nas.rules \
                /etc/tmpfiles.d/microcapsule-nas.conf
            systemctl daemon-reload
        fi
        if [ "$UPDATER_ENABLE_ATTEMPTED" = 1 ]; then
            systemctl disable --now microcapsule-updater.path microcapsule-updater.timer
        fi
        if [ "$NEW_PLATFORM_STARTED" = 1 ]; then
            systemctl stop "$SERVICE_NAME"
        fi
        if [ "$WAS_ENABLED" = 0 ] && [ "$NEW_PLATFORM_STARTED" = 1 ]; then
            systemctl disable "$SERVICE_NAME"
        fi
        if [ -f "$STAGE/platform.unit" ] && [ "$PLATFORM_UNIT_REPLACED" = 1 ]; then
            install -o root -g root -m 0644 "$STAGE/platform.unit" "$UNIT_DIR/$SERVICE_NAME.service"
        fi
        if [ "$NEW_POINTER" = 1 ]; then
            rm -f "$INSTALL_DIR/current"
        fi
        if [ "$NEW_VENV" = 1 ]; then
            rm -rf -- "$INSTALL_DIR/venv"
        fi
        if [ -n "$OLD_VENV" ]; then
            mv -T -- "$OLD_VENV" "$INSTALL_DIR/venv"
        fi
        if [ -n "$NEW_RELEASE" ]; then
            rm -rf -- "$NEW_RELEASE"
        fi
        if [ -n "$CREATED_STORE" ]; then
            rm -rf -- "$CREATED_STORE"
        fi
        for file in "${NEW_FILES[@]}"; do
            rm -f -- "$file"
        done
        if [ "$APPARMOR_CREATED" = 1 ]; then
            apparmor_parser -R "$APP_PROFILE"
            rm -f "$APP_PROFILE"
        fi
        for ((index=${#NEW_DIRS[@]}-1; index>=0; index--)); do
            rmdir -- "${NEW_DIRS[index]}" 2>/dev/null
        done
        if [ -n "$INSTALL_DIR_MODE" ]; then
            chown "$INSTALL_DIR_OWNER" "$INSTALL_DIR"
            chmod "$INSTALL_DIR_MODE" "$INSTALL_DIR"
        fi
        if [ "$PLATFORM_STOPPED" = 1 ]; then
            systemctl daemon-reload
            if [ "$WAS_ACTIVE" = 1 ]; then
                systemctl start "$SERVICE_NAME" ||
                    log 'Previous service did not restart. Inspect its journal and retained database backup.'
            fi
        fi
        if [ -n "$BACKUP_DATABASE" ]; then
            log "Pre-install SQLite backup retained at $BACKUP_DATABASE for offline recovery."
        fi
    fi
    rm -rf -- "$STAGE"
    exit "$code"
}
trap finish EXIT

root_directory() {
    local path="$1" owner="$2" group="$3" mode="$4" info expected
    if [ -e "$path" ] || [ -L "$path" ]; then
        [ -d "$path" ] && [ ! -L "$path" ] || fail "Unsafe directory: $path"
        info=$(stat -c '%u:%g:%a' -- "$path")
        expected="$(id -u "$owner"):$(getent group "$group" | cut -d: -f3):${mode#0}"
        [ "$info" = "$expected" ] || fail "Unexpected ownership or permissions: $path"
    else
        install -d -o "$owner" -g "$group" -m "$mode" "$path"
        NEW_DIRS+=("$path")
    fi
}

root_directory "$UPDATER_VAR" root root 0755
root_directory "$STATE_DIR" root root 0700
LOCK="$STATE_DIR/updater.lock"
[ ! -L "$LOCK" ] && { [ ! -e "$LOCK" ] || [ -f "$LOCK" ]; } || fail 'Unsafe updater lock'
(umask 077; touch -- "$LOCK")
exec 9<>"$LOCK"
flock -n 9 || fail 'Another installer or updater is running.'
root_directory "$UPDATER_VAR/jobs" root "$PLATFORM_GROUP" 0770
root_directory /etc/microcapsule root root 0711
root_directory "$TRUST_DIR" root root 0755

[ ! -L "$INSTALL_DIR" ] || fail 'Installation root must be a physical directory.'
if [ -e "$INSTALL_DIR/current" ] || [ -L "$INSTALL_DIR/current" ]; then
    fail 'A managed release is already installed. Use the signed update console.'
fi
[ ! -e "$UPDATER_HOME" ] && [ ! -L "$UPDATER_HOME" ] ||
    fail "Existing updater found at $UPDATER_HOME."
for unit in "${UNITS[@]}"; do
    [ ! -e "$UNIT_DIR/$unit" ] && [ ! -L "$UNIT_DIR/$unit" ] || fail "Existing unit found: $unit"
done
KEY_PATH="$TRUST_DIR/$KEY_ID.pub"
if [ -e "$KEY_PATH" ] || [ -L "$KEY_PATH" ]; then
    [ -f "$KEY_PATH" ] && [ ! -L "$KEY_PATH" ] &&
        cmp -s "$STAGE/verified.pub" "$KEY_PATH" || fail 'Existing trusted key does not match bootstrap key.'
else
    install -o root -g root -m 0644 "$STAGE/verified.pub" "$KEY_PATH"
    NEW_FILES+=("$KEY_PATH")
fi

# Preserve existing administrator AppArmor policy.
if [ ! -e "$APP_PROFILE" ]; then
    [ ! -L "$APP_PROFILE" ] || fail 'Unsafe AppArmor profile path'
    install -o root -g root -m 0644 "$PROFILE_SOURCE" "$APP_PROFILE"
    APPARMOR_CREATED=1
fi
apparmor_parser -r "$APP_PROFILE"
systemd-run --quiet --wait --pipe --collect --unit="microcapsule-preflight-$$" \
    -p "User=$PLATFORM_USER" -p "Group=$PLATFORM_GROUP" \
    -p NoNewPrivileges=true -p AppArmorProfile=microcapsule -- /usr/bin/bwrap \
    --unshare-user --unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup \
    --disable-userns --cap-drop ALL --die-with-parent --new-session --clearenv \
    --ro-bind /usr /usr --ro-bind-try /lib /lib --ro-bind-try /lib64 /lib64 \
    --proc /proc --dev /dev -- /usr/bin/true

UNIT="$UNIT_DIR/$SERVICE_NAME.service"
[ ! -L "$UNIT" ] || fail 'Existing platform unit is a symlink.'
if [ -f "$UNIT" ]; then
    cp -- "$UNIT" "$STAGE/platform.unit"
fi
if systemctl is-enabled --quiet "$SERVICE_NAME"; then WAS_ENABLED=1; fi
if systemctl is-active --quiet "$SERVICE_NAME"; then WAS_ACTIVE=1; fi
systemctl stop "$SERVICE_NAME" 2>/dev/null || [ "$WAS_ACTIVE" = 0 ]
PLATFORM_STOPPED=1

if [ -e "$INSTALL_DIR" ]; then
    [ -d "$INSTALL_DIR" ] && [ ! -L "$INSTALL_DIR" ] || fail 'Unsafe installation directory'
    INSTALL_DIR_OWNER=$(stat -c '%u:%g' "$INSTALL_DIR")
    INSTALL_DIR_MODE=$(stat -c '%a' "$INSTALL_DIR")
    chown -h root:root "$INSTALL_DIR"
    chmod 0755 "$INSTALL_DIR"
else
    install -d -o root -g root -m 0755 "$INSTALL_DIR"
fi

for shared in data apps uploads logs backups; do
    shared_path="$INSTALL_DIR/$shared"
    [ ! -L "$shared_path" ] || fail "Unsafe shared directory: $shared_path"
    if [ -e "$shared_path" ]; then
        [ -d "$shared_path" ] || fail "Expected shared directory: $shared_path"
    else
        install -d -o "$PLATFORM_USER" -g "$PLATFORM_GROUP" -m 0770 "$shared_path"
    fi
done
root_directory "$INSTALL_DIR/releases" root root 0755
LEGACY_VENV="$INSTALL_DIR/venv"
if [ -e "$LEGACY_VENV" ] || [ -L "$LEGACY_VENV" ]; then
    [ -d "$LEGACY_VENV" ] && [ ! -L "$LEGACY_VENV" ] || fail 'Unsafe existing virtual environment.'
    LEGACY_HOLDER=$(mktemp -d "$INSTALL_DIR/.legacy-venv.XXXXXXXX")
    mv -T -- "$LEGACY_VENV" "$LEGACY_HOLDER/venv"
    OLD_VENV="$LEGACY_HOLDER/venv"
fi
NEW_VENV=1
(umask 022; "$SYSTEM_PYTHON" -I -m venv "$INSTALL_DIR/venv")
PYTHON_BIN="$INSTALL_DIR/venv/bin/python"
(umask 022; "$PYTHON_BIN" -I -m pip --isolated install --no-index --only-binary=:all: \
    --find-links="$STAGE/resolved-wheels" -r "$PAYLOAD/requirements.lock.txt")
runuser -u "$PLATFORM_USER" -- "$PYTHON_BIN" -IB -m pip --isolated check

NEW_RELEASE=$(mktemp -d "$INSTALL_DIR/releases/bootstrap-XXXXXXXX")
# Keep the initial signed dependency inventory intact for historical verification.
cp -R -- "$PAYLOAD/." "$NEW_RELEASE/"
chmod -R a+rX,go-w "$NEW_RELEASE"
chmod 0755 "$NEW_RELEASE"
for shared in data apps uploads logs backups venv; do
    ln -s "../../$shared" "$NEW_RELEASE/$shared"
done
ln -s ../../data/config.ini "$NEW_RELEASE/config.ini"

# Configuration is writable by the platform and must be read as that account.
# Keep legacy configuration intact for the old service and operator recovery.
runuser -u "$PLATFORM_USER" -- "$SYSTEM_PYTHON" -I - "$CONFIG_FILE" "$INSTALL_DIR/config.ini" \
    "$NEW_RELEASE/config.ini.example" <<'PYCONFIG'
import configparser
import io
import os
from pathlib import Path
import stat
import sys

target, legacy, example = map(Path, sys.argv[1:])
try:
    info = target.lstat()
except FileNotFoundError:
    source = legacy if legacy.exists() or legacy.is_symlink() else example
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source_stream:
        if not stat.S_ISREG(os.fstat(source_stream.fileno()).st_mode):
            raise ValueError("Invalid configuration source")
        config = source_stream.read(1024 * 1024 + 1)
    if len(config) > 1024 * 1024:
        raise ValueError("Configuration exceeds size limit")
    if source == legacy:
        settings = configparser.ConfigParser(interpolation=None)
        settings.read_string(config.decode("utf-8"))
        changed = False
        for shared in ("apps", "data", "uploads", "logs"):
            option = shared + "_dir"
            relative = settings.get("platform", option, fallback=None)
            if relative and not Path(relative).is_absolute() and Path(relative) != Path(shared):
                settings.set("platform", option, str(legacy.parent / relative))
                changed = True
        if changed:
            output = io.StringIO()
            settings.write(output)
            config = output.getvalue().encode("utf-8")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(config)
else:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Invalid shared configuration")
PYCONFIG

if [ -n "$SETUP_CONFIG" ]; then
    runuser -u "$PLATFORM_USER" -- "$SYSTEM_PYTHON" -I - "$CONFIG_FILE" "$PLATFORM_PORT" <<'PYPORT'
import configparser
import os
from pathlib import Path
import sys

target = Path(sys.argv[1])
config = configparser.ConfigParser(interpolation=None)
config.read(target, encoding="utf-8")
config.set("server", "port", sys.argv[2])
temporary = target.with_name(target.name + ".setup-tmp")
fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as output:
    config.write(output)
os.replace(temporary, target)
PYPORT
    "$SYSTEM_PYTHON" -I "$SCRIPT_DIR/tools/offline_setup_config.py" admin-file "$SETUP_CONFIG" \
        "$INSTALL_DIR/data/initial-admin-setup.json" "$(id -u "$PLATFORM_USER")" "$(id -g "$PLATFORM_USER")"
fi

if [ "$PG19" = 1 ]; then
  if [ "$DB_MODE" = local ]; then
    [ -f /etc/postgresql/19/main/postgresql.conf ] || pg_createcluster 19 main
    systemctl enable --now postgresql.service
    systemctl start postgresql@19-main.service
    pg_bin=/usr/lib/postgresql/19/bin
    pg_admin() { runuser -u postgres -- "$pg_bin/$1" -h /var/run/postgresql -p 5432 "${@:2}"; }
    [ "$(pg_admin psql -XAtw -d postgres -c "SELECT current_setting('server_version_num')::int / 10000")" = 19 ] ||
        fail 'PostgreSQL 19 must be the local default cluster.'
    pg_admin createuser --no-superuser --no-createdb --no-createrole micro
    pg_admin createdb --owner=micro microcapsule
    runuser -u micro -- "$pg_bin/psql" -Xw -d microcapsule -c 'SELECT current_user'
    runuser -u micro -- sed -i 's|^connection = sqlite:///\./data/platform\.db$|connection = postgresql+psycopg:///microcapsule|' "$CONFIG_FILE"
    grep -Fxq 'connection = postgresql+psycopg:///microcapsule' "$CONFIG_FILE" ||
        fail 'PostgreSQL configuration failed'
    if [ "$DB_REMOTE" = 1 ]; then
        [ "$(pg_admin psql -XAtw -d postgres -c 'SHOW ssl')" = on ] ||
            fail 'PostgreSQL SSL is required for remote database management.'
    fi
    if [ -z "$DB_ADMIN_PASSWORD" ]; then
        DB_ADMIN_PASSWORD=$("$SYSTEM_PYTHON" -I -c 'import secrets; print(secrets.token_urlsafe(36))')
    fi
    DB_ADMIN_PASSWORD_SQL=${DB_ADMIN_PASSWORD//\'/\'\'}
    printf "SET standard_conforming_strings = on;\nCREATE ROLE \"%s\" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD '%s';\nGRANT micro TO \"%s\";\n" "$DB_ADMIN_USERNAME" "$DB_ADMIN_PASSWORD_SQL" "$DB_ADMIN_USERNAME" |
        pg_admin psql -Xw -v ON_ERROR_STOP=1 -d postgres >/dev/null
    unset DB_ADMIN_PASSWORD_SQL
    install -d -o root -g root -m 0711 /etc/microcapsule
    (umask 077; printf 'Host: server IP\nPort: 5432\nDatabase: microcapsule\nUsername: %s\nPassword: %s\nRemote access: %s\nAllowed client range: %s\nSSL mode: require\n' "$DB_ADMIN_USERNAME" "$DB_ADMIN_PASSWORD" "$DB_REMOTE" "$DB_ADMIN_CLIENT" > "$DB_ADMIN_CREDENTIALS")
    chmod 0600 "$DB_ADMIN_CREDENTIALS"
    unset DB_ADMIN_PASSWORD
    if [ "$DB_REMOTE" = 1 ]; then
        DB_ADMIN_CIDR="$DB_ADMIN_CLIENT"
        printf 'hostssl microcapsule %s %s scram-sha-256\n' "$DB_ADMIN_USERNAME" "$DB_ADMIN_CIDR" >> /etc/postgresql/19/main/pg_hba.conf
        pg_conftool 19 main set listen_addresses '*'
        systemctl restart postgresql@19-main.service
        pg_admin psql -XAtw -d postgres -c 'SELECT 1' >/dev/null || fail 'PostgreSQL failed to restart after remote access configuration.'
    fi
    log "Database management credentials saved to $DB_ADMIN_CREDENTIALS"
  else
    "$PYTHON_BIN" -IB - "$CONFIG_FILE" "$SETUP_CONFIG" "$SCRIPT_DIR/tools" <<'PYEXTERNAL'
import configparser
import os
from pathlib import Path
import sys
from sqlalchemy import URL
sys.path.insert(0, sys.argv[3])
from offline_setup_config import read_setup_file

target = Path(sys.argv[1])
external = read_setup_file(Path(sys.argv[2]))
info = target.stat()
config = configparser.ConfigParser(interpolation=None)
config.read(target, encoding="utf-8")
connection = URL.create(
    "postgresql+psycopg", username=external["external_db_username"],
    password=external["external_db_password"], host=external["external_db_host"],
    port=external["external_db_port"], database=external["external_db_name"],
    query={"sslmode": "require", "connect_timeout": "5"},
).render_as_string(hide_password=False)
config.set("database", "connection", connection)
temporary = target.with_name(target.name + ".setup-db-tmp")
fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as output:
    os.fchown(output.fileno(), info.st_uid, info.st_gid)
    config.write(output)
os.replace(temporary, target)
PYEXTERNAL
    unset EXTERNAL_DB_PASSWORD
  fi
fi

CREATED_STORE="$UPDATER_HOME"
install -d -o root -g root -m 0755 "$UPDATER_HOME/app/services" "$UPDATER_HOME/tools"
for module in "${UPDATER_MODULES[@]}"; do
    install -o root -g root -m 0644 "$SCRIPT_DIR/app/services/$module.py" "$UPDATER_HOME/app/services/$module.py"
done
for tool in "${UPDATER_TOOLS[@]}"; do
    install -o root -g root -m 0644 "$SCRIPT_DIR/tools/$tool.py" "$UPDATER_HOME/tools/$tool.py"
done
for unit in "${UNITS[@]}"; do
    install -o root -g root -m 0644 "$SCRIPT_DIR/deploy/systemd/$unit" "$UNIT_DIR/$unit"
    if [ "$DB_MODE" = external ] && [ "$unit" = microcapsule-updater.service ]; then
        printf 'IPAddressAllow=%s\n' "$EXTERNAL_DB_HOST" >> "$UNIT_DIR/$unit"
    fi
    NEW_FILES+=("$UNIT_DIR/$unit")
done
"$SYSTEM_PYTHON" -ISB - "$TRUST_DIR" "$UPDATER_HOME" <<'PYTRUST'
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[2])
from app.services.release_trust import TrustStore
TrustStore.load(Path(sys.argv[1]))
PYTRUST

# Read and back up the SQLite database as the platform account. The backup is
# streamed to a root-owned destination before the first schema write.
CANDIDATE_BACKUP="$STATE_DIR/$(basename "$NEW_RELEASE").sqlite3"
(
    cd "$NEW_RELEASE"
    umask 077
    runuser -u "$PLATFORM_USER" -- env "MICROCAPSULE_CONFIG_FILE=$CONFIG_FILE" "$PYTHON_BIN" -IB - <<'PYBACKUP' > "$CANDIDATE_BACKUP"
import configparser
import contextlib
from pathlib import Path
import os
import shutil
import sqlite3
import sys
import tempfile

from sqlalchemy.engine import make_url
sys.path.insert(0, str(Path.cwd()))

config = configparser.ConfigParser(interpolation=None)
config.read(os.environ["MICROCAPSULE_CONFIG_FILE"], encoding="utf-8")
url = make_url(config.get("database", "connection", fallback="sqlite:///./data/platform.db"))
if url.drivername == "postgresql+psycopg":
    import subprocess
    from tools.postgresql_cli import pg_cli
    command, env = pg_cli(config.get("database", "connection"),
                          "/usr/lib/postgresql/19/bin/pg_dump", "-Fc", "-w")
    subprocess.run(command, env=env, check=True, timeout=300)
    sys.exit(0)
if url.drivername != "sqlite" or not url.database or url.database == ":memory:" or url.query:
    raise ValueError("Native managed install requires local file-backed SQLite")
database = Path(url.database).resolve()
if not database.is_relative_to(Path("/opt/microcapsule/data")):
    raise ValueError("Native managed install requires SQLite under the shared data directory")
if database.exists():
    if not database.is_file():
        raise ValueError("Invalid existing SQLite database")
    with tempfile.TemporaryDirectory(prefix="microcapsule-sqlite-") as directory:
        snapshot = Path(directory) / "database.sqlite3"
        with contextlib.closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as source:
            with contextlib.closing(sqlite3.connect(snapshot)) as target:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Pre-install SQLite backup failed integrity check")
        with snapshot.open("rb") as output:
            shutil.copyfileobj(output, sys.stdout.buffer)
PYBACKUP
)
if [ -s "$CANDIDATE_BACKUP" ]; then
    BACKUP_DATABASE="$CANDIDATE_BACKUP"
    log "Database backup: $BACKUP_DATABASE"
else
    rm -f "$CANDIDATE_BACKUP"
fi

(
    cd "$NEW_RELEASE"
    runuser -u "$PLATFORM_USER" -- env "MICROCAPSULE_CONFIG_FILE=$CONFIG_FILE" "$PYTHON_BIN" -IB - <<'PYDB'
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path.cwd()))

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import inspect

from app.database import Base, engine, init_db

config = Config("alembic.ini")
head = json.loads(Path("release.json").read_text())["migration_head"]
with engine.connect() as connection:
    current = MigrationContext.configure(connection).get_current_revision()
if current:
    command.upgrade(config, head)
else:
    # Pre-updater native installs used ORM initialization and may have no
    # Alembic revision. Complete that schema before recording the baseline.
    init_db()
    with engine.begin() as connection:
        schema = inspect(connection)
        for table in Base.metadata.sorted_tables:
            actual = {column["name"] for column in schema.get_columns(table.name)}
            if set(table.columns.keys()) - actual:
                raise ValueError("ORM baseline schema verification failed")
            for index in table.indexes:
                index.create(connection, checkfirst=True)
    command.stamp(config, head)
with engine.connect() as connection:
    if MigrationContext.configure(connection).get_current_revision() != head:
        raise ValueError("Installed migration head differs from the signed release")
PYDB
)

"$SYSTEM_PYTHON" -I - "$NEW_RELEASE" <<'PYMETADATA'
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
manifest = json.loads((root / "release.json").read_text())
keys = ("version", "commit", "key_id", "asset_version")
metadata = {key: manifest[key] for key in keys}
metadata["installed_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
path = root / ".installed.json"
path.write_text(json.dumps(metadata) + "\n")
path.chmod(0o644)
PYMETADATA
ln -s "releases/$(basename "$NEW_RELEASE")" "$INSTALL_DIR/current"
NEW_POINTER=1

cat > "$STAGE/microcapsule.service" <<EOSERVICE
[Unit]
Description=MicroCapsule
After=network.target
[Service]
Type=simple
User=${PLATFORM_USER}
Group=${PLATFORM_GROUP}
WorkingDirectory=${INSTALL_DIR}/current
Environment=MICROCAPSULE_CONFIG_FILE=${CONFIG_FILE}
Environment=PYTHONNOUSERSITE=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecCondition=/usr/bin/test ! -e /var/lib/microcapsule-updater/transaction
ExecStart=${PYTHON_BIN} -m app.run
ExecStartPost=${PYTHON_BIN} ${INSTALL_DIR}/current/tools/healthcheck.py
Restart=always
RestartSec=5
Delegate=cpu memory pids
DelegateSubgroup=platform
TimeoutStartSec=180
TimeoutStopSec=180
NoNewPrivileges=true
AppArmorProfile=microcapsule
UMask=0027
MemoryMax=75%
[Install]
WantedBy=multi-user.target
EOSERVICE
if [ ! -f "$STAGE/platform.unit" ]; then
    NEW_FILES+=("$UNIT")
fi
PLATFORM_UNIT_REPLACED=1
install -o root -g root -m 0644 "$STAGE/microcapsule.service" "$UNIT"
systemctl daemon-reload
if [ -f "$NEW_RELEASE/deploy/nas/setup.sh" ]; then
    if [ ! -e /usr/local/lib/microcapsule-nas/mount.py ]; then
        bash "$NEW_RELEASE/deploy/nas/setup.sh"
        NAS_HELPER_CREATED=1
    else
        for target in /usr/local/lib/microcapsule-nas/nas_policy.py \
            /etc/systemd/system/microcapsule-nas-action.service \
            /etc/polkit-1/rules.d/49-microcapsule-nas.rules \
            /etc/tmpfiles.d/microcapsule-nas.conf; do
            [ -f "$target" ] || fail "Incomplete NAS helper installation: $target"
        done
    fi
fi
NEW_PLATFORM_STARTED=1
systemctl enable "$SERVICE_NAME"
systemctl start "$SERVICE_NAME"
systemctl is-active --quiet "$SERVICE_NAME"
UPDATER_ENABLE_ATTEMPTED=1
systemctl enable --now microcapsule-updater.path microcapsule-updater.timer
log 'Platform started and health check passed.'
log "Initial administrator password (new installations only): $INSTALL_DIR/data/initial-admin-password.txt"
if [ -n "$OLD_VENV" ]; then log "Previous virtual environment retained at $OLD_VENV"; fi
