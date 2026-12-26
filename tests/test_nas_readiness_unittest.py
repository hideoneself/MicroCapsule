"""Focused regressions for start diagnostics and credential-safe NAS status."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.services import app_preflight, nas


class Query:
    def __init__(self, row):
        self.row = row

    def filter_by(self, **_):
        return self

    def first(self):
        return self.row


class DB:
    def __init__(self, row=None):
        self.row = row
        self.commits = 0

    def query(self, _):
        return Query(self.row)

    def commit(self):
        self.commits += 1


class ReadinessTests(unittest.TestCase):
    def test_dependency_check_avoids_root_only_polkit_directory(self):
        def file_exists(path):
            if '/etc/polkit-1/' in str(path):
                raise PermissionError('root-only directory')
            return True

        with patch.object(nas.shutil, 'which', return_value='/usr/bin/tool'), \
             patch.object(nas.Path, 'is_file', file_exists), \
             patch.object(nas.Path, 'is_dir', return_value=True):
            self.assertEqual(nas.system_dependencies(), [])

    def test_missing_wheels_and_disabled_nas_are_actionable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'sample'
            root.mkdir()
            (root / 'main.py').write_text('print(1)')
            (root / 'requirements.txt').write_text('openpyxl==3.1.5\n')
            app = SimpleNamespace(app_id='sample', runtime_type='python',
                                  runtime_config=json.dumps({}), status='stopped',
                                  max_memory_mb=256)
            stored = SimpleNamespace(enabled=False)
            with patch.object(app_preflight.settings, 'apps_dir', tmp), \
                 patch.object(app_preflight.settings, 'docker_enabled', False), \
                 patch.object(app_preflight, 'allocate_port', return_value=5000), \
                 patch.object(app_preflight, 'check_memory'), \
                 patch.object(app_preflight, 'check_disk'):
                result = app_preflight.check_app_start(app, DB(stored))
            self.assertFalse(result['ready'])
            errors = {item['name']: item['message'] for item in result['checks']
                      if item['status'] == 'error'}
            self.assertIn('离线依赖', errors)
            self.assertIn('NAS 存储', errors)

    def test_failure_status_never_contains_secret(self):
        row = SimpleNamespace(host='10.10.10.7', protocol='smb', secret='sensitive-password',
                              last_error='', last_checked_at=None, last_recovered_at=None)
        db = DB()
        with patch.object(nas, 'system_dependencies', return_value=[]), \
             patch.object(nas, 'reachable', return_value=True):
            message = nas.failure_reason(row, RuntimeError('sensitive-password'))
        self.assertNotIn('sensitive-password', message)
        nas.record_status(db, row, error=message)
        self.assertEqual(db.commits, 1)
        self.assertEqual(row.last_error, message)
        nas.record_status(db, row, recovered=True)
        self.assertEqual(row.last_error, '')
        self.assertIsNotNone(row.last_recovered_at)


if __name__ == '__main__':
    unittest.main()
