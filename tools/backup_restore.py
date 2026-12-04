#!/usr/bin/env python3
"""Offline full backup/restore with a checksum and complete tree replacement."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
META = '.microcapsule-backup.json'


def ensure_stopped():
    result = subprocess.run(['systemctl', 'is-active', 'microcapsule.service'], capture_output=True, text=True)
    if result.returncode != 3 or result.stdout.strip() not in ('inactive', 'failed'):
        raise RuntimeError('Stop the installed microcapsule.service before backup/restore')


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def backup(output):
    from app.config import settings
    from app.services.upgrades import backup_database
    from app.services.operations import check_disk, directory_bytes
    from sqlalchemy.engine import make_url
    for value in (settings.apps_dir, settings.data_dir, settings.logs_dir, settings.uploads_dir):
        if not Path(value).resolve().is_relative_to(ROOT):
            raise ValueError('Full backup requires data directories inside installation root')
    db_path = Path(make_url(settings.database_connection).database).resolve()
    if not db_path.is_relative_to(ROOT):
        raise ValueError('SQLite database must be inside installation root')
    output = output.resolve()
    if output.is_relative_to(ROOT) or output.exists() or Path(str(output)+'.sha256').exists():
        raise ValueError('Use a new backup filename outside installation root')
    check_disk(output.parent, directory_bytes(ROOT))
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='mc-backup-') as d:
        db = Path(d, 'platform.db')
        backup_database(settings.database_connection, db)
        temporary = Path(d, 'backup.tar.gz')
        with tarfile.open(temporary, 'w:gz') as archive:
            for base, dirs, files in os.walk(ROOT, followlinks=False):
                dirs[:] = [x for x in dirs if x not in ('venv', '.venv', '__pycache__', '.git', 'wheels')]
                for name in dirs + files:
                    path = Path(base, name)
                    if path.is_symlink():
                        raise ValueError('Backup refuses symbolic links: ' + str(path))
                    if path == db_path or str(path) in (str(db_path)+'-wal', str(db_path)+'-shm') or path == ROOT/META:
                        continue
                    if not path.is_dir() and not path.is_file():
                        raise ValueError('Backup refuses special files: ' + str(path))
                    archive.add(path, arcname=str(path.relative_to(ROOT)), recursive=False)
            archive.add(db, arcname=str(db_path.relative_to(ROOT)))
            metadata = Path(d, META)
            metadata.write_text(json.dumps({'format': 1, 'database': str(db_path.relative_to(ROOT))}))
            archive.add(metadata, arcname=META)
        temporary.chmod(0o600)
        # Hard link publishes without overwriting a concurrently created file.
        os.link(temporary, output)
        checksum = Path(str(output)+'.sha256')
        with checksum.open('x') as stream:
            stream.write(digest(output)+'  '+output.name+'\n')
        checksum.chmod(0o600)
    print('Backup includes code, configuration, microapps and data; excludes venv/wheels:', output)


def restore(archive):
    from app.services.operations import check_disk
    archive = archive.resolve()
    if digest(archive) != Path(str(archive)+'.sha256').read_text().split()[0]:
        raise ValueError('Full backup checksum mismatch')
    with tempfile.TemporaryDirectory(dir=ROOT.parent, prefix='restore-stage-') as d:
        stage = Path(d)
        with tarfile.open(archive, 'r:gz') as tar:
            members = tar.getmembers()
            seen = set()
            for member in members:
                name = PurePosixPath(member.name)
                if name.is_absolute() or '..' in name.parts or not (member.isfile() or member.isdir()) or member.name in seen:
                    raise ValueError('Unsafe full backup member')
                seen.add(member.name)
            check_disk(ROOT.parent, sum(m.size for m in members))
            tar.extractall(stage, members=members, filter='data')
        if not (stage/'app/main.py').is_file() or not (stage/'config.ini').is_file():
            raise ValueError('Incomplete backup')
        metadata = json.loads((stage/META).read_text())
        db_file = stage / metadata['database']
        if metadata.get('format') != 1 or not db_file.resolve().is_relative_to(stage.resolve()) or not db_file.is_file():
            raise ValueError('Invalid backup database metadata')
        with sqlite3.connect(db_file.as_uri()+'?mode=ro', uri=True) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError('Backup database is corrupt')
        (stage/META).unlink()
        reverse = ROOT.parent / ('microcapsule-before-restore-'+uuid.uuid4().hex)
        owner = ROOT.stat()
        if (ROOT/'requirements.lock.txt').read_bytes() == (stage/'requirements.lock.txt').read_bytes() and (ROOT/'venv').is_dir():
            check_disk(ROOT.parent, sum(p.stat().st_size for p in (ROOT/'venv').rglob('*') if p.is_file()))
            shutil.copytree(ROOT/'venv', stage/'venv', symlinks=True)
        if os.geteuid() == 0:
            for base, dirs, files in os.walk(stage):
                os.chown(base, owner.st_uid, owner.st_gid)
                for name in files:
                    os.chown(Path(base, name), owner.st_uid, owner.st_gid, follow_symlinks=False)
        stage.chmod(0o750)
        ROOT.rename(reverse)
        try:
            stage.rename(ROOT)
        except Exception:
            reverse.rename(ROOT)
            raise
        print('Restored complete tree; reverse backup:', reverse)
        print('If dependencies changed, rebuild platform venv from matching offline wheels before starting.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['backup', 'restore'])
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    args.archive = args.archive.resolve()
    ensure_stopped()
    os.chdir(ROOT)
    if args.action == 'backup':
        backup(args.archive)
    else:
        restore(args.archive)


if __name__ == '__main__':
    main()
