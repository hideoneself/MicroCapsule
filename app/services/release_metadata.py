"""Read installed release metadata without requiring Git or a valid manifest."""
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re


@dataclass(frozen=True)
class ReleaseMetadata:
    version: str
    commit: str
    asset_version: str
    key_id: str
    installed_at: str


def _text_field(manifest: dict, name: str, limit: int, default: str = '') -> str:
    value = manifest.get(name)
    return value if isinstance(value, str) and 0 < len(value) <= limit else default


def _asset_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for relative in ('static/js/app.js', 'static/css/style.css'):
        try:
            digest.update((root / relative).read_bytes())
        except OSError:
            # Older or incomplete installs may not contain both static assets.
            continue
    return digest.hexdigest()


def _installed_at(root: Path, manifest: dict) -> str:
    try:
        with (root / '.installed.json').open(encoding='utf-8') as source:
            metadata = json.loads(source.read(4097))
        if not isinstance(metadata, dict):
            return ''
        for field in ('version', 'commit', 'asset_version', 'key_id'):
            if not manifest.get(field) or metadata.get(field) != manifest[field]:
                return ''
        value = _text_field(metadata, 'installed_at', 64)
        parsed = datetime.fromisoformat(value)
        return value if parsed.tzinfo is not None else ''
    except (OSError, ValueError):
        return ''


def load_release_metadata(root: Path) -> ReleaseMetadata:
    """Load bounded strings; derive a safe asset token when the manifest cannot."""
    try:
        manifest = json.loads((root / 'release.json').read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeError):
        manifest = {}
    if not isinstance(manifest, dict):
        manifest = {}

    asset_version = _text_field(manifest, 'asset_version', 64)
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', asset_version):
        asset_version = _asset_digest(root)

    return ReleaseMetadata(
        version=_text_field(manifest, 'version', 64, 'unknown'),
        commit=_text_field(manifest, 'commit', 64),
        asset_version=asset_version,
        key_id=_text_field(manifest, 'key_id', 128),
        installed_at=_installed_at(root, manifest)
        or (_text_field(manifest, 'installed_at', 64) if manifest.get('format') != 2 else ''),
    )
