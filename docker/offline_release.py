"""Portable, fail-closed Docker release packaging. Never downloads or invokes Docker.

Digests establish byte identity, not publisher identity. Inputs must come from a
trusted Ubuntu build/apt capture; clean-host acceptance remains a separate gate.
"""
import argparse
import configparser
import contextlib
import ctypes
import ctypes.util
import gzip
import hashlib
import io
import importlib.util
import json
import lzma
import os
import posixpath
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import zipfile
import zlib

COMPONENTS = ('platform', 'runtime-agent', 'python-runner')
ENGINE_PACKAGES = {'docker-ce', 'docker-ce-cli', 'containerd.io', 'docker-buildx-plugin', 'docker-compose-plugin'}
SCRIPTS = ('install', 'migrate-to', 'upgrade', 'backup', 'restore', 'uninstall')
VERSION = '1.1.0'
READER_VERSION = '1.2.0'
HEX = re.compile(r'[a-f0-9]{64}')
MAX_FILE = 16 * 1024**3
MAX_TOTAL = 64 * 1024**3
MAX_MEMBERS = 100000
MAX_JSON = 4 * 1024**2
MAX_DEB_CONTROL = 16 * 1024**2
MAX_DEB_DATA = 4 * 1024**3
MAX_DECODER_MEMORY = 128 * 1024**2
MAX_READER_MEMBERS = 10000


class Invalid(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def sha(stream):
    result = hashlib.sha256()
    for block in iter(lambda: stream.read(1024**2), b''):
        result.update(block)
    return result.hexdigest()


def file_sha(path):
    with regular(path) as stream:
        return sha(stream)


def safe_name(name, *, layer=False):
    require(isinstance(name, str) and name and len(name) <= 1024, 'invalid archive path')
    if layer:
        name = name.removeprefix('./').rstrip('/')
        if not name:
            return '.'
    require(not name.startswith('/') and '\\' not in name and not any(ord(c) < 32 or ord(c) == 127 for c in name), 'unsafe archive path')
    require(all(p not in ('', '.', '..') for p in name.split('/')), 'unsafe archive path')
    return name


def regular(path):
    """Open only single-link regular inputs, checking every ancestor for symlinks."""
    path = Path(os.path.abspath(path))
    for current in (path, *path.parents):
        require(not current.is_symlink(), 'symlink in input path')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, 'rb')
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
        stream.close()
        raise Invalid('input must be a bounded regular file without hardlinks')
    return stream


def read(path, limit=MAX_JSON):
    with regular(path) as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, 'metadata exceeds size limit')
    return raw


def json_doc(raw):
    require(len(raw) <= MAX_JSON, 'JSON exceeds size limit')
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'duplicate JSON key')
            result[key] = value
        return result
    def invalid(_):
        raise Invalid('invalid JSON number')
    doc = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
    return doc


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode()


def checksum(path, expected=None):
    body = read(str(path) + '.sha256', 2048).decode()
    match = re.fullmatch(r'([a-f0-9]{64})  ([^\n]+)\n', body)
    require(match and match[2] == Path(path).name, 'invalid checksum sidecar')
    require(match[1] == (expected or file_sha(path)), 'checksum mismatch')


def tree_files(root):
    root = Path(root)
    require(root.is_dir() and not root.is_symlink(), 'input directory missing or linked')
    result = set()
    for parent, directories, files in os.walk(root, followlinks=False):
        for name in directories:
            path = Path(parent) / name
            require(not path.is_symlink(), 'symlink in input directory')
            safe_name(path.relative_to(root).as_posix())
        for name in files:
            path = Path(parent) / name
            rel = path.relative_to(root).as_posix()
            safe_name(rel)
            with regular(path):
                pass
            result.add(rel)
    return result


_POLICY = None


def policy():
    """Reuse the deployment loader's bounded raw-tar and Docker-config grammar."""
    global _POLICY
    if _POLICY is None:
        spec = importlib.util.spec_from_file_location('microcapsule_release_policy', Path(__file__).with_name('deployment_ops.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _POLICY = module
    return _POLICY


def raw_preflight(stream, *, layer=False):
    module = policy()
    try:
        module.raw_tar_preflight(stream, layer=layer)
    except module.Failure:
        raise Invalid('unsafe raw tar structure') from None


def tar_index(tar, *, layer=False):
    result = {}
    total = 0
    for member in tar:
        name = safe_name(member.name, layer=layer)
        require(name not in result and len(result) < MAX_MEMBERS, 'duplicate archive path or member quota exceeded')
        require(not member.sparse and member.size <= MAX_FILE and member.size >= 0, 'invalid archive member size')
        total += member.size
        require(total <= MAX_TOTAL, 'expanded archive exceeds quota')
        if layer:
            require(member.isfile() or member.isdir() or member.issym() or member.islnk(), 'unsupported image layer member')
            if member.islnk():
                safe_name(member.linkname, layer=True)
            if member.issym():
                require(member.linkname and '\0' not in member.linkname, 'invalid layer symlink')
        else:
            require(member.isfile() or member.isdir(), 'archive links and special files are forbidden')
            require(not member.mode & 0o7000, 'archive has special permission bits')
        result[name] = member
    # Reject regular file ancestors (including symlink parents within image layers).
    for name in result:
        for parent in PurePosixPath(name).parents:
            if str(parent) != '.' and str(parent) in result:
                require(result[str(parent)].isdir(), 'archive path conflicts with a file or link')
    return result


def member_read(tar, member, limit=MAX_JSON):
    require(member.isfile() and member.size <= limit, 'invalid archive metadata')
    raw = tar.extractfile(member).read(limit + 1)
    require(len(raw) == member.size, 'truncated archive member')
    return raw


def private_name(name):
    parts = PurePosixPath(name).parts
    base = parts[-1].lower()
    return (base in {'.env', '.git-credentials', 'credentials', 'credentials.json', 'auth.json', 'id_rsa', 'id_ed25519',
                     'config.ini', 'runtime_config.json', 'agent-secret', 'runtime-agent.key'}
            or base.endswith(('.db', '.db-wal', '.db-shm', '.sqlite', '.sqlite3'))
            or any(part in ('.ssh', '.aws', '.docker', '.git') for part in parts)
            or any(name.startswith(prefix) for prefix in ('srv/microcapsule/data/', 'srv/microcapsule/apps/',
                'srv/microcapsule/uploads/', 'srv/microcapsule/logs/', 'opt/microcapsule-docker/secrets/')))


def scan_bytes(raw):
    require(not raw.startswith(b'SQLite format 3\0'), 'live SQLite data is forbidden')
    require(not re.search(rb'-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----', raw), 'private key material is forbidden')


def scan_metadata(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if re.search(r'(?i)(password|passwd|token|secret|credential|private.?key)', key):
                # A *_FILE reference is a location, not embedded secret bytes.
                require(key.upper().endswith('_FILE') or item in ('', None, [], {}), 'embedded credential metadata')
            scan_metadata(item)
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and '=' in item:
                key, val = item.split('=', 1)
                if re.search(r'(?i)(password|passwd|token|secret|credential|private.?key)', key):
                    require(key.upper().endswith('_FILE') or not val, 'embedded credential environment')
            scan_metadata(item)


def layer_check(tar, member, diff):
    with tempfile.TemporaryFile() as raw:
        source = tar.extractfile(member)
        first = source.read(2)
        source.seek(0)
        contents = gzip.GzipFile(fileobj=source) if first == b'\x1f\x8b' else source
        total = 0
        result = hashlib.sha256()
        for block in iter(lambda: contents.read(1024**2), b''):
            total += len(block)
            require(total <= MAX_FILE, 'expanded image layer exceeds quota')
            result.update(block)
            raw.write(block)
        require('sha256:' + result.hexdigest() == diff, 'image layer digest mismatch')
        raw.seek(0)
        raw_preflight(raw, layer=True)
        with tarfile.open(fileobj=raw, mode='r:') as layer:
            entries = tar_index(layer, layer=True)
            for name, item in entries.items():
                # Base OS images contain legitimate filesystem links; they are never
                # extracted on the builder host. Live application data is forbidden.
                require(not private_name(name) or item.issym() and name == 'srv/microcapsule/config.ini', 'image contains credentials or live runtime data')
                if item.isfile():
                    with layer.extractfile(item) as content:
                        scan_bytes(content.read(min(item.size, 1024**2)))
        return total


def tags(version):
    return {c: f'microcapsule/{c}:' + ('3.12-' if c == 'python-runner' else '') + version for c in COMPONENTS}


def image_check(path, entry, reference, *, normalize=None):
    require(set(entry) <= {'file', 'reference', 'image_id', 'sha256', 'base_image', 'source_sha256'}, 'unsupported image metadata')
    require(entry.get('reference') == reference, 'image must use the exact release version')
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', entry.get('image_id', '')), 'missing immutable image digest')
    require(HEX.fullmatch(entry.get('sha256', '')), 'missing image archive checksum')
    require(re.fullmatch(r'python:3\.12\.12-slim-bookworm@sha256:[a-f0-9]{64}', entry.get('base_image', '')), 'release base must be digest pinned')
    require(file_sha(path) == entry['sha256'], 'image archive checksum mismatch')
    with regular(path) as stream, contextlib.ExitStack() as stack:
        raw_preflight(stream)
        tar = stack.enter_context(tarfile.open(fileobj=stream, mode='r:'))
        entries = tar_index(tar)
        def meta(name):
            require(name in entries, 'missing image metadata')
            return json_doc(member_read(tar, entries[name]))
        manifest = meta('manifest.json')
        require(isinstance(manifest, list) and len(manifest) == 1 and isinstance(manifest[0], dict), 'image archive must contain one image')
        image = manifest[0]
        require(set(image) == {'Config', 'RepoTags', 'Layers'} and image['RepoTags'] == [reference], 'unexpected image tag or manifest field')
        config = image['Config']
        safe_name(config)
        require(config in entries, 'missing image configuration')
        raw = member_read(tar, entries[config])
        image_id = 'sha256:' + hashlib.sha256(raw).hexdigest()
        require(image_id == entry['image_id'] and config in (image_id[7:] + '.json', 'blobs/sha256/' + image_id[7:]), 'image configuration digest mismatch')
        doc = json_doc(raw)
        try:
            policy().validate_image_config(doc)
        except policy().Failure:
            raise Invalid('invalid Docker image configuration') from None
        require(doc.get('os') == 'linux' and doc.get('architecture') == 'amd64', 'image must declare linux/amd64')
        scan_metadata(doc.get('config', {}))
        scan_metadata(doc.get('container_config', {}))
        require(not re.search(r'(?i)(?:password|token|secret|credential)\s*=\s*[^\s"\']+', json.dumps(doc.get('history', []))), 'image history contains credential assignment')
        layers = image['Layers']
        rootfs = doc.get('rootfs', {})
        diffs = rootfs.get('diff_ids', [])
        require(rootfs.get('type') == 'layers' and isinstance(layers, list) and len(layers) == len(set(layers))
                and len(diffs) == len(layers) and layers, 'invalid image layer inventory')
        total = 0
        for name, diff in zip(layers, diffs):
            safe_name(name)
            require(name in entries and entries[name].isfile() and re.fullmatch(r'sha256:[a-f0-9]{64}', diff), 'missing image layer or digest')
            total += layer_check(tar, entries[name], diff)
            require(total <= MAX_TOTAL, 'expanded image exceeds quota')
        if 'repositories' in entries:
            repos = meta('repositories')
            repo, tag = reference.split(':')
            require(isinstance(repos, dict) and list(repos) == [repo] and list(repos[repo]) == [tag], 'unexpected legacy image tag')
        if 'index.json' in entries:
            index = meta('index.json')
            descriptors = index.get('manifests', [])
            require(len(descriptors) == 1, 'multiple OCI image descriptors')
            for key, val in descriptors[0].get('annotations', {}).items():
                if key in ('org.opencontainers.image.ref.name', 'io.containerd.image.name'):
                    require(val in (reference, 'docker.io/' + reference), 'unexpected OCI image tag')
        if normalize:
            canonical_tar(normalize, [(name, entries[name].size, lambda name=name: tar.extractfile(entries[name]), 0o644)
                                      for name in ['manifest.json', config, *layers]])
    return image_id


def canonical_tar(path, files):
    """No source names, ownership, timestamps, ordering or gzip clock in output."""
    with Path(path).open('xb') as stream, tarfile.open(fileobj=stream, mode='w', format=tarfile.USTAR_FORMAT) as tar:
        for name, size, opener, mode in sorted(files):
            safe_name(name)
            info = tarfile.TarInfo(name)
            info.size = size
            info.mode = mode
            info.uid = info.gid = info.mtime = 0
            with opener() as source:
                tar.addfile(info, source)


def compressed_chunks(stream, size):
    while size:
        block = stream.read(min(size, 1024**2))
        require(block, 'truncated Debian compressed member')
        size -= len(block)
        yield block


def zstd_frame_check(stream, size):
    """Accept one standard frame, including exactly its blocks and checksum.

    Frame grammar: facebook/zstd doc/zstd_compression_format.md. This boundary
    check is independent of decoders that silently discard skippable frames.
    """
    start = stream.tell()
    end = start + size
    def field(length):
        require(stream.tell() + length <= end, 'truncated zstd frame field')
        body = stream.read(length)
        require(len(body) == length, 'truncated zstd frame field')
        return int.from_bytes(body, 'little')
    try:
        require(field(4) == 0xFD2FB528, 'zstd requires a standard non-skippable frame')
        descriptor = field(1)
        require(not descriptor & 0x18, 'unsupported zstd frame descriptor')
        single = bool(descriptor & 0x20)
        if not single:
            window = field(1)
            base = 1 << (10 + (window >> 3))
            window_size = base + (base // 8) * (window & 7)
        field((0, 1, 2, 4)[descriptor & 3])
        flag = descriptor >> 6
        content_size = field((1 if single else 0, 2, 4, 8)[flag]) + (256 if flag == 1 else 0)
        if single:
            window_size = content_size
        require(window_size <= MAX_DECODER_MEMORY, 'zstd window exceeds memory quota')
        for _ in range(MAX_MEMBERS):
            block = field(3)
            last, kind, length = bool(block & 1), (block >> 1) & 3, block >> 3
            require(kind != 3 and length <= min(window_size, 128 * 1024), 'invalid zstd block')
            payload = 1 if kind == 1 else length
            require(stream.tell() + payload <= end, 'truncated zstd block payload')
            stream.seek(payload, 1)
            if last:
                if descriptor & 4:
                    field(4)
                require(stream.tell() == end, 'trailing, concatenated or skippable zstd frame')
                return
        raise Invalid('zstd block count exceeds quota')
    finally:
        stream.seek(start)


def zstd_blocks(stream, size):
    """Use Ubuntu's system libzstd; a bounded CLI fallback supports other hosts."""
    zstd_frame_check(stream, size)
    library = ctypes.util.find_library('zstd')
    if not library:
        executable = shutil.which('zstd')
        require(executable, 'zstd compressed Debian members require system libzstd or zstd')
        with tempfile.TemporaryFile() as compressed:
            for block in compressed_chunks(stream, size):
                compressed.write(block)
            compressed.seek(0)
            with subprocess.Popen([executable, '-d', '-q', '-c', '-M128MB'], stdin=compressed,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                try:
                    while True:
                        block = process.stdout.read(1024**2)
                        if not block:
                            break
                        yield block
                    require(process.wait(timeout=60) == 0, 'invalid zstd member')
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
        return

    # Public libzstd streaming API, with its documented maximum window parameter.
    class Buffer(ctypes.Structure):
        _fields_ = [('data', ctypes.c_void_p), ('size', ctypes.c_size_t), ('pos', ctypes.c_size_t)]
    lib = ctypes.CDLL(library)
    lib.ZSTD_createDStream.restype = ctypes.c_void_p
    lib.ZSTD_freeDStream.argtypes = [ctypes.c_void_p]
    lib.ZSTD_initDStream.argtypes = [ctypes.c_void_p]
    lib.ZSTD_initDStream.restype = ctypes.c_size_t
    lib.ZSTD_DCtx_setParameter.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.ZSTD_DCtx_setParameter.restype = ctypes.c_size_t
    lib.ZSTD_isError.argtypes = [ctypes.c_size_t]
    lib.ZSTD_isError.restype = ctypes.c_uint
    lib.ZSTD_decompressStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(Buffer), ctypes.POINTER(Buffer)]
    lib.ZSTD_decompressStream.restype = ctypes.c_size_t
    decoder = lib.ZSTD_createDStream()
    require(decoder, 'zstd decoder allocation failed')
    remaining = size
    complete = False
    output = ctypes.create_string_buffer(1024**2)
    try:
        require(not lib.ZSTD_isError(lib.ZSTD_initDStream(decoder)), 'zstd initialization failed')
        require(not lib.ZSTD_isError(lib.ZSTD_DCtx_setParameter(decoder, 100, 27)), 'zstd memory limit unavailable')
        for block in compressed_chunks(stream, size):
            remaining -= len(block)
            source = ctypes.create_string_buffer(block)
            inp = Buffer(ctypes.cast(source, ctypes.c_void_p), len(block), 0)
            while True:
                out = Buffer(ctypes.cast(output, ctypes.c_void_p), len(output), 0)
                before = inp.pos
                status = lib.ZSTD_decompressStream(decoder, ctypes.byref(out), ctypes.byref(inp))
                require(not lib.ZSTD_isError(status), 'invalid zstd compressed member')
                if out.pos:
                    yield output.raw[:out.pos]
                if status == 0:
                    require(inp.pos == inp.size and remaining == 0, 'trailing zstd frame or payload')
                    complete = True
                    break
                require(inp.pos != before or out.pos, 'zstd decoder made no progress')
                if inp.pos == inp.size and out.pos < out.size:
                    break
        require(complete, 'truncated zstd compressed member')
    finally:
        lib.ZSTD_freeDStream(decoder)


def decoded_blocks(stream, size, suffix):
    if suffix == 'zst':
        yield from zstd_blocks(stream, size)
        return
    decoder = (zlib.decompressobj(16 + zlib.MAX_WBITS) if suffix == 'gz' else
               lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=MAX_DECODER_MEMORY))
    remaining = size
    for block in compressed_chunks(stream, size):
        remaining -= len(block)
        while True:
            output = decoder.decompress(block, 1024**2)
            if output:
                yield output
            if decoder.eof:
                require(not decoder.unused_data and remaining == 0, 'trailing compressed Debian payload')
                break
            if suffix == 'gz':
                block = decoder.unconsumed_tail
                if not block:
                    break
            else:
                if decoder.needs_input:
                    break
                block = b''
    require(decoder.eof, 'truncated compressed Debian member')


def deb_tar_check(stream, size, name):
    limit = MAX_DEB_CONTROL if name.startswith('control.') else MAX_DEB_DATA
    require(size <= limit, 'compressed Debian member exceeds quota')
    with tempfile.TemporaryFile() as raw:
        total = 0
        blocks = decoded_blocks(stream, size, name.rsplit('.', 1)[1])
        try:
            for block in blocks:
                total += len(block)
                require(total <= limit, 'expanded Debian member exceeds quota')
                raw.write(block)
        finally:
            blocks.close()
        raw.seek(0)
        raw_preflight(raw, layer=True)
        with tarfile.open(fileobj=raw, mode='r:') as tar:
            entries = tar_index(tar, layer=True)
            require(entries, 'empty Debian tar payload')
            control = name.startswith('control.')
            for path, item in entries.items():
                require(path != '.' or item.isdir(), 'Debian root entry must be a directory')
                require(not item.name.endswith('/') or item.isdir(), 'Debian file has directory spelling')
                if control:
                    require(item.isfile() or item.isdir(), 'Debian control links and special files forbidden')
                elif item.issym() or item.islnk():
                    target = item.linkname
                    require(target and '\\' not in target and not any(ord(c) < 32 for c in target), 'unsafe Debian link target')
                    if item.islnk():
                        target = safe_name(target, layer=True)
                        require(target in entries and entries[target].isfile(), 'invalid Debian hardlink target')
                    else:
                        resolved = posixpath.normpath(target.lstrip('/') if target.startswith('/') else posixpath.join(posixpath.dirname(path), target))
                        require(resolved not in ('.', '..') and not resolved.startswith('../'), 'Debian symlink escapes package root')
                        safe_name(resolved)
            if control:
                require('control' in entries, 'missing Debian control')
                return member_read(tar, entries['control'], 1024**2).decode()


def deb_control(path):
    with regular(path) as stream:
        require(stream.read(8) == b'!<arch>\n', 'invalid Debian package')
        parts = set()
        body = None
        while True:
            header = stream.read(60)
            if not header:
                break
            require(len(header) == 60 and header[-2:] == b'`\n', 'invalid Debian ar header')
            name = header[:16].decode('ascii').strip().removesuffix('/')
            size = int(header[48:58])
            require(name not in parts and name in {'debian-binary', 'control.tar.gz', 'control.tar.xz', 'control.tar.zst',
                    'data.tar.gz', 'data.tar.xz', 'data.tar.zst'}, 'unsupported Debian ar member')
            require(0 <= size <= MAX_DEB_DATA, 'Debian member exceeds quota')
            parts.add(name)
            if name == 'debian-binary':
                require(size == 4 and stream.read(4) == b'2.0\n', 'invalid Debian binary version')
            else:
                text = deb_tar_check(stream, size, name)
                if name.startswith('control.'):
                    body = text
            if size % 2:
                require(stream.read(1) == b'\n', 'invalid Debian ar padding')
    require(len(parts) == 3 and 'debian-binary' in parts and body is not None
            and sum(n.startswith('data.') for n in parts) == 1, 'incomplete Debian package')
    result = {}
    current = None
    for line in body.splitlines():
        if line.startswith((' ', '\t')):
            require(current is not None, 'invalid Debian continuation')
            result[current] += ' ' + line.strip()
        elif line:
            current, separator, val = line.partition(':')
            require(separator and current not in result, 'duplicate or invalid Debian control field')
            result[current] = val.strip()
    return result


def deb_compare(first, second):
    """Debian policy version ordering (epoch, upstream, revision, tilde)."""
    def split(value):
        epoch, sep, rest = value.partition(':')
        epoch, rest = (int(epoch), rest) if sep else (0, value)
        upstream, dash, revision = rest.rpartition('-')
        return epoch, upstream if dash else rest, revision if dash else '0'
    def part(a, b):
        def order(char):
            return -1 if char == '~' else 0 if not char else ord(char) if char.isalpha() else ord(char) + 256
        while a or b:
            while a and not a[0].isdigit() or b and not b[0].isdigit():
                ac = a[0] if a and not a[0].isdigit() else ''
                bc = b[0] if b and not b[0].isdigit() else ''
                if order(ac) != order(bc):
                    return -1 if order(ac) < order(bc) else 1
                a = a[bool(ac):]
                b = b[bool(bc):]
            an = re.match(r'\d*', a)[0]
            bn = re.match(r'\d*', b)[0]
            av, bv = int(an or '0'), int(bn or '0')
            if av != bv:
                return -1 if av < bv else 1
            a, b = a[len(an):], b[len(bn):]
        return 0
    ae, au, ar = split(first)
    be, bu, br = split(second)
    return (-1 if ae < be else 1) if ae != be else part(au, bu) or part(ar, br)


def package_version(value):
    return isinstance(value, str) and bool(re.fullmatch(r'(?:\d+:)?\d[A-Za-z0-9.+:~\-]*', value))


def packages_check(folder, doc):
    require(doc.get('schema') == 1 and doc.get('ubuntu') == '24.04' and doc.get('architecture') == 'amd64', 'packages must target Ubuntu 24.04 amd64')
    require(isinstance(doc.get('packages'), list) and isinstance(doc.get('baseline'), list), 'missing package inventory or clean-host baseline')
    available = {}
    for item in [*doc['baseline'], *doc['packages']]:
        name = item.get('package', '')
        require(re.fullmatch(r'[a-z0-9][a-z0-9+.-]*', name) and name not in available
                and package_version(item.get('version')) and item.get('architecture') in ('amd64', 'all'), 'invalid, mutable or duplicate package metadata')
        available[name] = item['version']
    required_files = {'packages.json'}
    controls = []
    delivered = set()
    for item in doc['packages']:
        name = item.get('file', '')
        require(re.fullmatch(r'[A-Za-z0-9_+.:~\-]+\.deb', name), 'unsafe Debian package filename')
        require(name not in required_files and HEX.fullmatch(item.get('sha256', '')), 'duplicate package path or missing checksum')
        required_files.add(name)
        require(file_sha(folder / name) == item['sha256'], 'Debian package checksum mismatch')
        control = deb_control(folder / name)
        for key in ('Package', 'Version', 'Architecture'):
            require(control.get(key) == item[key.lower()], 'Debian metadata differs from inventory')
        if item['package'] in ('docker-ce', 'docker-ce-cli'):
            require('ubuntu.24.04' in item['version'] and 'noble' in item['version'], 'Docker Engine package is not for Ubuntu noble')
        controls.append(control)
        delivered.add(item['package'])
    require(ENGINE_PACKAGES <= delivered, 'missing Docker Engine/CLI/containerd/Buildx/Compose offline packages')
    require(tree_files(folder) == required_files, 'unexpected or missing package input')
    for control in controls:
        for field in ('Pre-Depends', 'Depends'):
            for group in filter(None, control.get(field, '').split(',')):
                valid = False
                for alternative in group.split('|'):
                    match = re.fullmatch(r'\s*([a-z0-9][a-z0-9+.-]*)(?::(?:any|native|amd64))?(?:\s*\((<<|<=|=|>=|>>)\s*([^()\s]+)\))?\s*', alternative)
                    require(match, 'unsupported Debian dependency syntax; capture a resolved amd64 package set')
                    package, operator, wanted = match.groups()
                    if package in available:
                        comparison = deb_compare(available[package], wanted) if wanted else 0
                        valid |= not operator or {'<<': comparison < 0, '<=': comparison <= 0, '=': comparison == 0,
                                                  '>=': comparison >= 0, '>>': comparison > 0}[operator]
                require(valid, 'offline dependency closure is incomplete or version-incompatible')
    return required_files


def reader_directory_check(stream):
    """Bound central-directory allocation before ZipFile builds its member list."""
    size = os.fstat(stream.fileno()).st_size
    require(size <= 100 * 1024**2, 'reader ZIP exceeds upload size limit')
    stream.seek(max(0, size - 65557))
    tail = stream.read(65557)
    offset = tail.rfind(b'PK\x05\x06')
    require(offset >= 0 and len(tail) - offset >= 22, 'missing ZIP directory')
    _, disk, central_disk, local_count, count, length, start, comment = struct.unpack_from('<4s4H2LH', tail, offset)
    require(disk == central_disk == 0 and local_count == count <= MAX_READER_MEMBERS
            and length <= 4 * 1024**2 and start + length == size - len(tail) + offset
            and len(tail) - offset == 22 + comment, 'unsafe ZIP directory or unsupported ZIP64')
    stream.seek(start)
    total = actual = 0
    while total < length:
        header = stream.read(46)
        require(len(header) == 46 and header[:4] == b'PK\x01\x02', 'invalid ZIP central header')
        name, extra, note = struct.unpack_from('<HHH', header, 28)
        total += 46 + name + extra + note
        actual += 1
        require(total <= length and actual <= MAX_READER_MEMBERS, 'ZIP member quota exceeded')
        stream.seek(name + extra + note, 1)
    require(total == length and actual == count, 'inconsistent ZIP member count')
    stream.seek(0)
    return start


def reader_member_spans(stream, entries, central_start):
    """Validate exact local/central agreement and nonoverlapping byte ownership."""
    result = {}
    spans = []
    for name, item in entries.items():
        offset = item.header_offset
        require(0 <= offset <= central_start - 30, 'invalid ZIP local offset')
        stream.seek(offset)
        header = stream.read(30)
        require(len(header) == 30, 'truncated ZIP local header')
        signature, version, flags, method, _, _, crc, compressed, expanded, length, extra = struct.unpack('<4s5H3I2H', header)
        require(signature == b'PK\x03\x04' and version in (10, 20)
                and (method != zipfile.ZIP_DEFLATED or version == 20), 'unsupported ZIP local header')
        require(flags == item.flag_bits and not flags & ~0x806
                and (method != zipfile.ZIP_STORED or not flags & 6),
                'ZIP descriptors, encryption or unsupported flags forbidden')
        require(method == item.compress_type and crc == item.CRC and compressed == item.compress_size
                and expanded == item.file_size, 'ZIP local/central metadata mismatch')
        require(extra == 0 and not item.extra, 'Reader ZIP extra fields unsupported')
        require(0 < length <= 1024 and offset + 30 + length <= central_start, 'invalid ZIP local name')
        require(stream.read(length) == item.filename.encode('ascii'), 'ZIP local/central filename mismatch')
        data_start = stream.tell()
        data_end = data_start + compressed
        require(data_end <= central_start, 'ZIP member overlaps central directory')
        spans.append((offset, data_end))
        result[name] = data_start
    previous = 0
    for start, end in sorted(spans):
        require(start == previous and end >= start, 'ZIP overlap, prefix or unreferenced byte gap')
        previous = end
    require(previous == central_start, 'ZIP trailing local payload gap')
    return result


def reader_blocks(stream, item):
    """Decode raw member bytes without ZipExtFile's declared-size stopping rule."""
    if item.compress_type == zipfile.ZIP_STORED:
        require(item.compress_size == item.file_size, 'stored ZIP sizes must match')
        yield from compressed_chunks(stream, item.compress_size)
        return
    decoder = zlib.decompressobj(-zlib.MAX_WBITS)
    remaining = item.compress_size
    produced = 0
    limit = min(item.file_size, 100 * 1024**2)
    for block in compressed_chunks(stream, item.compress_size):
        remaining -= len(block)
        while True:
            output = decoder.decompress(block, 1024**2)
            if output:
                produced += len(output)
                require(produced <= limit, 'raw deflate expansion exceeds declared size or quota')
                yield output
            if decoder.eof:
                require(not decoder.unused_data and not decoder.unconsumed_tail and remaining == 0,
                        'trailing raw deflate bytes or concatenated ZIP stream')
                break
            block = decoder.unconsumed_tail
            if not block:
                break
    # A full output block can leave zlib with buffered literals/end bits even
    # when unconsumed_tail is empty. Never use max_length=0 (it is unbounded).
    while not decoder.eof:
        output = decoder.decompress(b'', min(1024**2, limit - produced + 1))
        produced += len(output)
        require(produced <= limit, 'raw deflate expansion exceeds declared size or quota')
        if output:
            yield output
        require(decoder.eof or output, 'truncated raw deflate ZIP stream made no progress')
    require(not decoder.unused_data and not decoder.unconsumed_tail and remaining == 0,
            'trailing raw deflate bytes or concatenated ZIP stream')


def reader_check(path):
    require(Path(path).name == f'mysql-reader-{READER_VERSION}.zip', 'use the latest checked-in MySQL reader version')
    with regular(path) as stream:
        central_start = reader_directory_check(stream)
        with zipfile.ZipFile(stream) as archive:
            entries = {}
            portable = set()
            path_types = {}
            total = 0
            for item in archive.infolist():
                name = safe_name(item.filename[:-1] if item.is_dir() else item.filename)
                require(item.orig_filename == item.filename and name.isascii()
                        and all(not part.endswith(('.', ' ')) and ':' not in part
                                and part.split('.')[0].upper() not in {'CON', 'PRN', 'AUX', 'NUL',
                                    *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}
                                for part in name.split('/')), 'nonportable Reader ZIP path')
                folded = name.casefold()
                require(folded not in portable and len(entries) < MAX_READER_MEMBERS, 'duplicate or case-conflicting Reader ZIP member')
                portable.add(folded)
                kind = stat.S_IFMT(item.external_attr >> 16)
                require(kind in (0, stat.S_IFREG, stat.S_IFDIR) and not item.flag_bits & 1, 'reader ZIP links/special/encrypted members forbidden')
                require(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), 'unsupported Reader ZIP compression')
                require(kind != stat.S_IFDIR or item.is_dir(), 'directory entry lacks directory spelling')
                require(not item.is_dir() or kind != stat.S_IFREG, 'regular file has directory spelling')
                require(not item.external_attr & 0x10 or item.is_dir(), 'DOS directory attribute conflicts with filename')
                require(not item.is_dir() or item.file_size == 0, 'directory member carries file data')
                require(not private_name(name), 'reader ZIP contains credentials or runtime data')
                total += item.file_size
                require(total <= 512 * 1024**2 and item.file_size <= 100 * 1024**2, 'reader ZIP expansion exceeds quota')
                entries[name] = item
                parts = name.split('/')
                for index in range(1, len(parts) + 1):
                    path = '/'.join(parts[:index])
                    is_directory = index < len(parts) or item.is_dir()
                    folded = path.casefold()
                    require(folded not in path_types or path_types[folded] == (path, is_directory),
                            'reader file/directory prefix or case conflict')
                    path_types[folded] = (path, is_directory)
            for required in ('main.py', 'config.json'):
                require(required in entries and not entries[required].is_dir(), 'reader ZIP requires regular Python entrypoints')
            require(entries['config.json'].file_size <= MAX_JSON, 'reader config exceeds quota')
            spans = reader_member_spans(stream, entries, central_start)
            actual_total = 0
            config_raw = bytearray()
            for name, item in entries.items():
                actual = 0
                prefix = bytearray()
                crc = 0
                stream.seek(spans[name])
                for block in reader_blocks(stream, item):
                    actual += len(block)
                    crc = zlib.crc32(block, crc)
                    actual_total += len(block)
                    require(actual <= item.file_size and actual <= 100 * 1024**2
                            and actual_total <= 512 * 1024**2, 'actual reader expansion exceeds quota')
                    if len(prefix) < 1024**2:
                        prefix.extend(block[:1024**2 - len(prefix)])
                    if name == 'config.json':
                        config_raw.extend(block)
                require(actual == item.file_size and crc & 0xffffffff == item.CRC, 'Reader member length or CRC mismatch')
                scan_bytes(prefix)
            config = json_doc(bytes(config_raw))
            require(config.get('app_id') == 'mysql-reader' and config.get('version') == READER_VERSION, 'reader config version mismatch')
            scan_metadata(config)
    return set(entries)


def compose_check(raw, version):
    doc = json_doc(raw)
    expected = tags(version)
    require(set(doc['services']) == {'platform', 'runtime-agent'}, 'unexpected Compose services')
    for component in ('platform', 'runtime-agent'):
        service = doc['services'][component]
        require(service['image'] == expected[component], 'Compose image version mismatch')
        require(service.get('read_only') and service.get('cap_drop') == ['ALL'] and not service.get('privileged'), 'unsafe Compose policy')
        require(service.get('network_mode') != 'host', 'unsafe Compose network')
        require(service['environment']['MICROCAPSULE_RUNNER_IMAGE'] == expected['python-runner'], 'Compose runner mismatch')
    require(doc['x-python-runner']['image'] == expected['python-runner'], 'Compose runner version mismatch')
    require(not any('docker.sock' in str(v) for v in doc['services']['platform']['volumes']), 'platform may not receive Docker Socket')
    return doc


def payload_files():
    names = {'docker/compose.yaml', 'docker/deployment_ops.py', 'docker/offline_release.py',
             'docker/build-offline-docker-release.sh', 'docker/verify-offline-docker-release.sh',
             'docker/entrypoint-platform.sh', 'docker/entrypoint-agent.sh',
             'docker/platform.Dockerfile', 'docker/runtime-agent.Dockerfile', 'docker/python-runner.Dockerfile',
             'docs/docker-deployment.md', 'docs/offline-docker-release.md',
             'docs/repairs/2026-11-03-docker-validation-report.md'}
    names.update(f'docker/{name}-docker.sh' for name in SCRIPTS)
    return names


def write(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    path.chmod(0o755 if path.suffix == '.sh' else 0o644)


def build(inputs, reader, version, output_dir, source=None):
    require(version == VERSION, 'release version must match committed Compose topology')
    inputs = Path(os.path.abspath(inputs))
    reader = Path(os.path.abspath(reader))
    source = Path(source or Path(__file__).resolve().parents[1])
    images = json_doc(read(inputs / 'images/image-digests.json'))
    packages = json_doc(read(inputs / 'packages/packages.json'))
    require(images.get('schema') == 1 and images.get('version') == version and images.get('os') == 'linux'
            and images.get('architecture') == 'amd64' and set(images.get('images', {})) == set(COMPONENTS), 'invalid image manifest target or components')
    package_names = packages_check(inputs / 'packages', packages)
    expected_inputs = {'images/image-digests.json', *(f'images/{c}.tar' for c in COMPONENTS),
                       *('packages/' + n for n in package_names)}
    require(tree_files(inputs) == expected_inputs, 'unexpected inputs; credentials and runtime data are forbidden')
    checksum(reader)
    reader_check(reader)
    archive_name = f'MicroCapsule-docker-offline-ubuntu24.04-amd64-{version}.tar.gz'
    output_dir = Path(os.path.abspath(output_dir))
    require(not output_dir.is_symlink() and not any(p.is_symlink() for p in output_dir.parents), 'linked output directory')
    require(not (output_dir / archive_name).exists() and not (output_dir / (archive_name + '.sha256')).exists(), 'release output already exists')
    # All work remains private and temporary until a complete verified candidate exists.
    with tempfile.TemporaryDirectory(prefix='microcapsule-offline-build-') as tmp:
        stage = Path(tmp).resolve() / 'stage'
        stage.mkdir()
        for name in payload_files():
            write(stage / name, read(source / name, 4 * 1024**2))
        compose_raw = read(source / 'docker/compose.yaml')
        compose_check(compose_raw, version)
        # Root topology is convenient for config inspection; installers use the exact
        # committed docker/compose.yaml adjacent to deployment_ops.py.
        write(stage / 'compose.yaml', compose_raw)
        config = configparser.ConfigParser()
        config.read_string(read(source / 'config.ini.example').decode())
        config['docker'].update({'enabled': 'true', 'network_name': 'microcapsule-apps', 'python_runner_image': tags(version)['python-runner']})
        require(not config.get('server', 'secret_key', fallback='').strip(), 'config template contains a secret')
        buffer = io.StringIO()
        config.write(buffer)
        write(stage / 'config.ini.example', buffer.getvalue().encode())
        write(stage / 'environment.example', b'MICROCAPSULE_INSTANCE_ID=default\nMICROCAPSULE_APP_GATEWAY_ORIGIN=\n')
        for component in COMPONENTS:
            entry = images['images'][component]
            require(entry.get('file') == component + '.tar', 'image archive filename mismatch')
            dest = stage / 'images' / entry['file']
            dest.parent.mkdir(exist_ok=True)
            image_check(inputs / 'images' / entry['file'], entry, tags(version)[component], normalize=dest)
            entry['source_sha256'] = entry['sha256']
            entry['sha256'] = file_sha(dest)
            write(Path(str(dest) + '.sha256'), f"{entry['sha256']}  {dest.name}\n".encode())
        write(stage / 'images/image-digests.json', json_bytes(images))
        for name in package_names - {'packages.json'}:
            dest = stage / 'packages' / name
            dest.parent.mkdir(exist_ok=True)
            with regular(inputs / 'packages' / name) as inp, dest.open('xb') as out:
                shutil.copyfileobj(inp, out, 1024**2)
        write(stage / 'packages/packages.json', json_bytes(packages))
        dest = stage / 'examples' / reader.name
        dest.parent.mkdir()
        with regular(reader) as inp, dest.open('xb') as out:
            shutil.copyfileobj(inp, out, 1024**2)
        write(Path(str(dest) + '.sha256'), f'{file_sha(dest)}  {dest.name}\n'.encode())
        write(stage / 'release.json', json_bytes({'schema': 1, 'version': version, 'ubuntu': '24.04', 'os': 'linux',
            'architecture': 'amd64', 'reader_version': READER_VERSION, 'acceptance': 'pending-ubuntu24.04-amd64'}))
        names = tree_files(stage)
        write(stage / 'SHA256SUMS', ''.join(f'{file_sha(stage / n)}  {n}\n' for n in sorted(names)).encode())
        candidate = Path(tmp).resolve() / archive_name
        plain = Path(tmp).resolve() / 'release.tar'
        files = [(n, (stage / n).stat().st_size, lambda n=n: regular(stage / n),
                  0o755 if n.endswith('.sh') else 0o644) for n in tree_files(stage)]
        canonical_tar(plain, files)
        with plain.open('rb') as inp, candidate.open('xb') as out, gzip.GzipFile(filename='', fileobj=out, mode='wb', mtime=0) as zipped:
            shutil.copyfileobj(inp, zipped, 1024**2)
        write(Path(str(candidate) + '.sha256'), f'{file_sha(candidate)}  {candidate.name}\n'.encode())
        verify(candidate)
        output_dir.mkdir(parents=True, exist_ok=True)
        # Exclusive final writes preserve existing releases, including concurrent ones.
        created = []
        try:
            for path in (candidate, Path(str(candidate) + '.sha256')):
                final = output_dir / path.name
                with path.open('rb') as inp, final.open('xb') as out:
                    created.append(final)
                    shutil.copyfileobj(inp, out, 1024**2)
        except BaseException:
            for path in created:
                path.unlink()
            raise
    return output_dir / archive_name


def verify(archive):
    archive = Path(os.path.abspath(archive))
    checksum(archive)
    # Extraction is manual into a private temporary directory after the complete
    # outer index has rejected all aliases, links, special files and conflicts.
    with regular(archive) as stream, tempfile.TemporaryDirectory(prefix='microcapsule-offline-verify-') as tmp:
        root = Path(tmp).resolve()
        plain = root / 'payload.tar'
        with gzip.GzipFile(fileobj=stream) as inp, plain.open('xb') as out:
            total = 0
            for block in iter(lambda: inp.read(1024**2), b''):
                total += len(block)
                require(total <= MAX_TOTAL, 'release expansion exceeds quota')
                out.write(block)
        with plain.open('rb') as raw:
            raw_preflight(raw)
        with tarfile.open(plain, mode='r:') as tar:
            entries = tar_index(tar)
            require('SHA256SUMS' in entries and len(entries) > 1, 'missing recursive inventory')
            inventory = member_read(tar, entries['SHA256SUMS'], 16 * 1024**2).decode()
            hashes = {}
            for line in inventory.splitlines():
                match = re.fullmatch(r'([a-f0-9]{64})  (.+)', line)
                require(match, 'invalid recursive inventory')
                name = safe_name(match[2])
                require(name not in hashes and name != 'SHA256SUMS', 'duplicate inventory entry')
                hashes[name] = match[1]
            require(set(hashes) == {n for n, m in entries.items() if m.isfile() and n != 'SHA256SUMS'}, 'recursive inventory does not cover exact payload')
            stage = root / 'stage'
            stage.mkdir()
            for name, expected in hashes.items():
                member = entries[name]
                dest = stage / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as inp, dest.open('xb') as out:
                    result = hashlib.sha256()
                    for block in iter(lambda: inp.read(1024**2), b''):
                        result.update(block)
                        out.write(block)
                require(result.hexdigest() == expected, 'recursive checksum mismatch')
        release = json_doc(read(stage / 'release.json'))
        require(release == {'schema': 1, 'version': VERSION, 'ubuntu': '24.04', 'os': 'linux', 'architecture': 'amd64',
                           'reader_version': READER_VERSION, 'acceptance': 'pending-ubuntu24.04-amd64'}, 'invalid release metadata or false acceptance claim')
        require(archive.name == f'MicroCapsule-docker-offline-ubuntu24.04-amd64-{VERSION}.tar.gz', 'unsafe or mismatched release filename')
        images = json_doc(read(stage / 'images/image-digests.json'))
        require(images.get('schema') == 1 and images.get('version') == VERSION and images.get('os') == 'linux'
                and images.get('architecture') == 'amd64' and set(images.get('images', {})) == set(COMPONENTS), 'invalid image manifest')
        package_names = packages_check(stage / 'packages', json_doc(read(stage / 'packages/packages.json')))
        expected_names = payload_files() | {'compose.yaml', 'config.ini.example', 'environment.example', 'release.json',
            'images/image-digests.json', f'examples/mysql-reader-{READER_VERSION}.zip', f'examples/mysql-reader-{READER_VERSION}.zip.sha256'}
        expected_names.update('packages/' + n for n in package_names)
        for component in COMPONENTS:
            entry = images['images'][component]
            require(entry.get('file') == component + '.tar', 'image filename mismatch')
            path = stage / 'images' / entry['file']
            checksum(path)
            image_check(path, entry, tags(VERSION)[component])
            expected_names.update((f'images/{component}.tar', f'images/{component}.tar.sha256'))
        require(set(hashes) == expected_names, 'unexpected or missing release files; runtime data and credentials forbidden')
        require(read(stage / 'compose.yaml') == read(stage / 'docker/compose.yaml'), 'root and installer Compose mismatch')
        compose_check(read(stage / 'docker/compose.yaml'), VERSION)
        config = configparser.ConfigParser()
        config.read_string(read(stage / 'config.ini.example').decode())
        require(not config.get('server', 'secret_key', fallback='').strip()
                and config.get('database', 'connection', fallback='') == 'sqlite:///./data/platform.db',
                'config template embeds a secret or external database credential')
        env = read(stage / 'environment.example')
        require(env == b'MICROCAPSULE_INSTANCE_ID=default\nMICROCAPSULE_APP_GATEWAY_ORIGIN=\n', 'unexpected environment credentials')
        reader = stage / 'examples' / f'mysql-reader-{READER_VERSION}.zip'
        checksum(reader)
        reader_check(reader)
    return release


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    build_parser = sub.add_parser('build', help='package verified prebuilt Ubuntu inputs without network access')
    build_parser.add_argument('--inputs', required=True, type=Path)
    build_parser.add_argument('--reader', required=True, type=Path)
    build_parser.add_argument('--version', required=True)
    build_parser.add_argument('--output-dir', type=Path, default=Path('offline-release'))
    verify_parser = sub.add_parser('verify', help='validate all archive bytes without Docker or host mutation')
    verify_parser.add_argument('archive', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            path = build(args.inputs, args.reader, args.version, args.output_dir)
            print(f'Packaged and byte-verified: {path}\nUbuntu connected/disconnected acceptance: PENDING (not a released offline package)')
        else:
            verify(args.archive)
            print('Archive bytes, images, packages and inventory verified. Ubuntu acceptance remains PENDING.')
        return 0
    except (Invalid, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, tarfile.TarError, zipfile.BadZipFile, EOFError, lzma.LZMAError, zlib.error, subprocess.SubprocessError) as error:
        # Never print untrusted values, file contents or exception strings.
        print(f'Release validation failed ({type(error).__name__}); no host installation performed.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
