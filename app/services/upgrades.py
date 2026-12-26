"""Validate complete code archives before transactional replacement.

Database restoration is an offline operation, never performed while requests
or scheduler threads have live connections.
"""
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import tarfile
import tempfile
import threading
import zipfile
import logging
from app.services.operations import check_disk

UPGRADE_LOCK = threading.Lock()
PROTECTED = {'apps','data','uploads','logs','backups','venv','.venv','.git','config.ini','wheels','runtime-debs',
             'trust','release-trust','etc'}
REQUIRED = {'app/main.py','app/run.py','app/services/bubblewrap.py','app/services/operations.py',
            'app/services/maintenance.py','app/services/upgrades.py','requirements.lock.txt'}
MAX_EXPANDED = 512*1024*1024
logger = logging.getLogger("microcapsule.upgrades")


def _name(name, *, signed_release=True):
    if '\\' in name or name.startswith('/') or '..' in PurePosixPath(name).parts:
        raise ValueError('Unsafe archive path: '+name)
    parts=list(PurePosixPath(name).parts)
    if parts and parts[0]=='backend': parts.pop(0)
    if not parts: return None
    if parts[0] in PROTECTED or any(p.startswith('.') for p in parts):
        raise ValueError('Archive includes protected runtime data: '+name)
    rel='/'.join(parts)
    if signed_release and (tuple(parts[:2]) == ('deploy','systemd') or rel.endswith(('.service','.path','.socket','.timer'))):
        raise ValueError('Archive includes protected system files: '+name)
    return rel


def _extract_archive(archive, stage, *, signed_release):
    stage=Path(stage); stage.mkdir(parents=True, exist_ok=True)
    seen=set(); total=0
    def put(name, size, stream):
        nonlocal total
        rel=_name(name, signed_release=signed_release)
        if rel is None: return
        total += size
        if total>MAX_EXPANDED or len(seen)>=10000: raise ValueError('Archive expansion limit exceeded')
        if rel in seen: raise ValueError('Duplicate archive member: '+rel)
        seen.add(rel)
        target=stage/rel; target.parent.mkdir(parents=True,exist_ok=True)
        check_disk(stage,size)
        with target.open('xb') as dest: shutil.copyfileobj(stream,dest,1024*1024)
        if target.stat().st_size != size: raise ValueError('Archive size mismatch')
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            if len(z.infolist())>10000: raise ValueError('Too many archive members')
            for entry in z.infolist():
                _name(entry.filename, signed_release=signed_release)
                file_type=(entry.external_attr>>16)&0o170000
                if file_type not in (0, 0o100000, 0o040000): raise ValueError('Links/devices not permitted')
                if not entry.is_dir():
                    with z.open(entry) as stream: put(entry.filename,entry.file_size,stream)
    else:
        with tarfile.open(archive,'r:*') as t:
            for index,entry in enumerate(t):
                if index>=10000: raise ValueError('Too many archive members')
                _name(entry.name, signed_release=signed_release)
                if entry.isdir(): continue
                if not entry.isfile(): raise ValueError('Links/devices not permitted')
                with t.extractfile(entry) as stream: put(entry.name,entry.size,stream)
    if not REQUIRED.issubset(seen): raise ValueError('Upgrade missing required files: '+str(sorted(REQUIRED-seen)))
    for path in stage.rglob('*.py'): compile(path.read_bytes(),str(path),'exec')
    return len(seen)


def stage_archive(archive, stage, trust_store, **verification_options):
    """Extract and require a trusted format-2 release; no unsigned bypass exists."""
    from app.services.release_trust import ReleaseVerificationError, verify_release
    try:
        _extract_archive(archive, stage, signed_release=True)
        return verify_release(Path(stage), trust_store, **verification_options)
    except ReleaseVerificationError:
        raise
    except Exception:
        logger.warning("release verification failed code=archive_structure_invalid")
        raise ReleaseVerificationError() from None


def stage_snapshot_archive(archive, stage):
    """Extract an internal code snapshot, never a web-uploaded release."""
    return _extract_archive(archive, stage, signed_release=False)


def apply_files(stage, root, backup):
    stage,root,backup=map(Path,(stage,root,backup))
    backup.mkdir(parents=True,exist_ok=True)
    applied=[]
    files=sorted(p for p in stage.rglob('*') if p.is_file())
    check_disk(root,sum(p.stat().st_size for p in files)*2)
    try:
        for source in files:
            rel=source.relative_to(stage); target=root/rel
            if any((root/Path(*rel.parts[:i])).is_symlink() for i in range(1,len(rel.parts)+1)): raise ValueError('Target contains symlink')
            existed=target.exists()
            saved=backup/rel
            if existed:
                saved.parent.mkdir(parents=True,exist_ok=True); shutil.copy2(target,saved)
            target.parent.mkdir(parents=True,exist_ok=True)
            fd,temp=tempfile.mkstemp(dir=target.parent,prefix='.upgrade-'); os.close(fd)
            try:
                shutil.copy2(source,temp)
                os.replace(temp,target)
                applied.append((target,saved,existed))
            finally: Path(temp).unlink(missing_ok=True)
        (backup/'changes.json').write_text(json.dumps([{'path':str(t.relative_to(root)),'existed':e} for t,_,e in applied]))
    except Exception:
        for target,saved,existed in reversed(applied):
            if existed: shutil.copy2(saved,target)
            else: target.unlink(missing_ok=True)
        raise
    return len(applied)


def backup_database(connection, destination):
    from sqlalchemy.engine import make_url
    from tools.postgresql_cli import pg_cli
    url=make_url(connection)
    if url.drivername == "postgresql+psycopg":
        import subprocess
        with Path(destination).open("xb") as output:
            os.fchmod(output.fileno(), 0o600)
            command, env = pg_cli(connection, "/usr/lib/postgresql/19/bin/pg_dump", "-Fc", "-w")
            subprocess.run(command, env=env, stdout=output, check=True, timeout=300)
        subprocess.run(["/usr/lib/postgresql/19/bin/pg_restore", "-f", "/dev/null", str(destination)],
                       check=True, timeout=300)
        return
    if url.get_backend_name()!='sqlite' or not url.database or url.database==':memory:':
        raise ValueError('Automatic database backup currently requires file-backed SQLite')
    dest=Path(destination)
    check_disk(dest.parent,Path(url.database).stat().st_size)
    with sqlite3.connect(url.database) as source, sqlite3.connect(dest) as target:
        source.backup(target)
        if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise ValueError('Database backup integrity failed')
    dest.chmod(0o600)


def prune_backups(root, keep=3, budget_bytes=1024*1024*1024):
    """Retain recent complete automatic backups; never touch operator full backups."""
    from app.services.operations import directory_bytes
    root=Path(root)
    candidates=[]
    for path in root.iterdir():
        if path.is_symlink():
            continue
        complete_dir = path.is_dir() and path.name.startswith(('backup_','pre_rollback_')) and (
            (path/'code/changes.json').is_file() or (path/'changes.json').is_file())
        snapshot = path.is_file() and path.name.startswith('snapshot_') and path.name.endswith('.tar.gz')
        if complete_dir or snapshot:
            candidates.append((path.stat().st_mtime,path,directory_bytes(path) if complete_dir else path.stat().st_size))
    candidates.sort(reverse=True)
    total=sum(size for _,_,size in candidates)
    while len(candidates)>1 and (len(candidates)>keep or total>budget_bytes):
        _,path,size=candidates.pop()
        if path.is_dir(): shutil.rmtree(path)
        else: path.unlink()
        total-=size


def undo_applied(root, backup):
    """Undo a successfully applied file transaction if a later DB commit fails."""
    root, backup = Path(root), Path(backup)
    for entry in reversed(json.loads((backup/'changes.json').read_text())):
        rel = _name(entry['path'])
        if rel is None:
            raise ValueError('Invalid rollback journal')
        target = root/rel
        if entry['existed']:
            shutil.copy2(backup/rel, target)
        else:
            target.unlink(missing_ok=True)
