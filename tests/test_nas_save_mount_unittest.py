"""Save must mount immediately and leave failed mounts disabled."""
import importlib.util
import os
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException


class FakeQuery:
    def __init__(self, db, model, module):
        self.db = db
        self.model = model
        self.module = module

    def filter_by(self, **_kwargs):
        return self

    def first(self):
        return self.db.app if self.model is self.module.MicroApp else self.db.row


class FakeDB:
    def __init__(self, module):
        self.module = module
        self.app = SimpleNamespace(app_id='sample', status='stopped', runtime_type='python')
        self.row = None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def query(self, model):
        return FakeQuery(self, model, self.module)

    def add(self, row):
        self.row = row

    def commit(self):
        pass


class NasSaveMountTests(unittest.TestCase):
    def setUp(self):
        path = Path(os.environ.get('NAS_MODULE_PATH', 'app/api/nas.py'))
        spec = importlib.util.spec_from_file_location('nas_under_test', path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.db = FakeDB(self.module)
        self.mounted = False
        self.operations = []
        self.body = dict(action='save', app_id='sample', protocol='nfs',
                         host='10.10.10.7', share='export', readonly=False)
        self.request = SimpleNamespace(url=SimpleNamespace(scheme='http'))
        self.user = SimpleNamespace(role='admin', id=1)

    def _patches(self, fail=False):
        def operate(_row, action):
            self.operations.append(action)
            if fail and action == 'mount':
                raise RuntimeError('test mount failure')
            self.mounted = action == 'mount'

        return [
            patch.object(self.module, 'SessionLocal', return_value=self.db),
            patch.object(self.module, 'app_operation_lock', side_effect=lambda _id: nullcontext()),
            patch.object(self.module, 'uses_docker_python', return_value=False),
            patch.object(self.module, 'mounted', side_effect=lambda _row: self.mounted),
            patch.object(self.module, 'operate', side_effect=operate),
            patch.object(self.module, 'record_status'),
            patch.object(self.module, 'failure_reason', return_value='NAS 挂载失败'),
            patch.object(self.module, 'storage_dir', side_effect=lambda row: '/storage' if row.enabled and self.mounted else (_ for _ in ()).throw(ValueError('not mounted'))),
        ]

    def _call(self, fail=False):
        patches = self._patches(fail)
        for item in patches:
            item.start()
        try:
            return self.module.change(self.body, self.request, self.user)
        finally:
            for item in reversed(patches):
                item.stop()

    def test_save_mounts_and_enables(self):
        response = self._call()
        self.assertEqual(response['message'], '配置已保存并挂载')
        self.assertEqual(self.operations, ['mount'])
        self.assertTrue(self.db.row.enabled)

    def test_save_failure_keeps_configuration_disabled(self):
        with self.assertRaises(HTTPException) as error:
            self._call(fail=True)
        self.assertEqual(error.exception.status_code, 503)
        self.assertIn('配置已保存', error.exception.detail)
        self.assertEqual(self.operations, ['mount', 'unmount'])
        self.assertFalse(self.db.row.enabled)


if __name__ == '__main__':
    unittest.main()
