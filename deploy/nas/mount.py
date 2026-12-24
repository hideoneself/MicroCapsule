import json
import os
import pwd
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, '/usr/local/lib/microcapsule-nas')
from nas_policy import ROOT, validate, source, mounted


def main():
    user = pwd.getpwnam('micro')
    for directory in (ROOT.parent, ROOT):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('unsafe NAS mount root')
    fd = os.open('/run/microcapsule-nas/request', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != user.pw_uid or s.st_mode & 0o077:
            raise ValueError
        raw = f.read(8193)
        if len(raw) > 8192:
            raise ValueError('oversize NAS request')
        d = json.loads(raw)
    os.unlink("/run/microcapsule-nas/request")
    dest = validate(d)
    active = mounted(d)
    if d['action'] == 'unmount':
        if active:
            subprocess.run(['/usr/bin/umount', str(dest)], check=True, timeout=20)
        return
    if d['action'] != 'mount' or active:
        return
    dest.mkdir(mode=0o000, exist_ok=True)
    st = dest.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode & 0o777:
        raise ValueError
    with tempfile.TemporaryDirectory(dir='/run') as tmp:
        options = 'nosuid,nodev,noexec,' + ('ro' if d['readonly'] else 'rw')
        if d['protocol']=='smb':
            cred = Path(tmp)/'auth'
            cred.write_text('username={username}\npassword={password}\n'.format(**d))
            options += f',vers=3.0,credentials={cred},uid={user.pw_uid},gid={user.pw_gid},file_mode=0600,dir_mode=0700,nosharesock'
            fs = 'cifs'
        else:
            fs = 'nfs4'
            options += ',vers=4,proto=tcp,hard,retry=0'
        subprocess.run(['/usr/bin/mount','-t',fs,'-o',options,source(d),str(dest)],
                       check=True, timeout=25)
    if not mounted(d):
        raise ValueError


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit('NAS operation failed')
