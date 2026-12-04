"""Read an app-owned runtime JSON without following symlinks."""
import json
import os
import stat

MAX_CONFIG_BYTES = 1024 * 1024


def read_runtime_config(app_dir):
    # Hold the directory descriptor so renames cannot redirect the file lookup.
    directory = os.open(app_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        descriptor = os.open('runtime_config.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_CONFIG_BYTES:
                raise ValueError('runtime_config.json 必须是小于 1MB 的普通文件')
            raw = stream.read(MAX_CONFIG_BYTES + 1)
            if len(raw) > MAX_CONFIG_BYTES:
                raise ValueError('runtime_config.json 超过 1MB')
        try:
            config = json.loads(raw.decode('utf-8-sig'))
        except (UnicodeError, json.JSONDecodeError):
            raise ValueError('runtime_config.json 不是有效的 UTF-8 JSON')
        if not isinstance(config, dict):
            raise ValueError('runtime_config.json 顶层必须是 JSON 对象')
        return config
    finally:
        os.close(directory)
