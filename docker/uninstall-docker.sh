#!/bin/sh
set -eu
case "$0" in */*) ;; *) echo 'Invoke this script through its path' >&2; exit 1 ;; esac
directory=$(CDPATH= cd -P -- "${0%/*}" && pwd -P)
exec /usr/bin/python3 -I - "$directory" "$0" uninstall "$@" <<'BOOTSTRAP'
import os
from pathlib import Path
import runpy
import stat
import sys

directory=Path(sys.argv[1])
entry=Path(os.path.abspath(sys.argv[2]))
anchor=Path('/')
owner=0
for target in (entry,directory/'deployment_ops.py',directory/'compose.yaml'):
    if target.resolve()!=target:
        raise SystemExit('Unsafe release package path')
    for path in (target,*target.parents):
        info=path.lstat()
        if info.st_uid!=owner or info.st_mode & 0o022:
            raise SystemExit('Release package and ancestors must be root-owned and privately writable')
        if path==target:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                raise SystemExit('Unsafe release package file')
        elif not stat.S_ISDIR(info.st_mode):
            raise SystemExit('Unsafe release package directory')
        if path==anchor:
            break
sys.argv=[str(directory/'deployment_ops.py'),*sys.argv[3:]]
runpy.run_path(sys.argv[0],run_name='__main__')
BOOTSTRAP
