"""Shared by the web process and the isolated, root-owned mount entry point."""
import ipaddress
import re
from pathlib import Path

ROOT = Path('/mnt/microcapsule')
NETWORKS = tuple(map(ipaddress.ip_network, ['10.0.0.0/8','172.16.0.0/12','192.168.0.0/16']))


def validate(d):
    if d.get('action') not in (None, 'mount', 'unmount'):
        raise ValueError('无效操作')
    host = ipaddress.IPv4Address(d['host'])
    if not any(host in n for n in NETWORKS):
        raise ValueError('只允许局域网 IPv4 地址')
    if not re.fullmatch('[a-f0-9]{32}', d['key']):
        raise ValueError('无效设备编号')
    if d['protocol'] not in ('smb','nfs'):
        raise ValueError('协议无效')
    if not isinstance(d['share'], str) or len(d['share'].encode('utf-8')) > 512:
        raise ValueError('共享路径过长')
    parts = d['share'].split('/')
    if len(parts) > (1 if d['protocol']=='smb' else 12) or any(
            not re.fullmatch(r'[\w-][\w.-]{0,99}', p) for p in parts):
        raise ValueError('共享名或导出路径无效，请去掉首尾斜杠')
    if d['protocol']=='smb':
        for k in ('username','password'):
            if not 1 <= len(d[k]) <= 256 or any(c in d[k] for c in '\r\n\0'):
                raise ValueError('请检查 SMB 凭据')
    if type(d.get('readonly', False)) is not bool:
        raise ValueError('只读选项无效')
    return ROOT / d['key']


def source(d):
    return ('//{host}/{share}' if d['protocol']=='smb' else '{host}:/{share}').format(**d)


def mounted(d):
    dest = str(ROOT / d['key'])
    for line in Path('/proc/self/mountinfo').read_text(errors='replace').splitlines():
        if line.split()[4] == dest:
            fs, remote = line.split(' - ',1)[1].split()[:2]
            if fs != ('cifs' if d['protocol']=='smb' else 'nfs4') or remote != source(d):
                raise ValueError('挂载来源不匹配')
            return True
    return False
