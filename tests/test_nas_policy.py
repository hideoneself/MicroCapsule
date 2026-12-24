import unittest
from unittest.mock import patch
from app.services.nas_policy import validate, mounted, source


class PolicyTests(unittest.TestCase):
    d = dict(key='a'*32,protocol='smb',host='192.168.1.100',share='公共',username='user',password='pass')

    def test_valid(self):
        self.assertEqual(validate(self.d).name, 'a'*32)
        self.assertEqual(source(self.d), '//192.168.1.100/公共')
        nfs = dict(self.d,protocol='nfs',share='volume/data')
        validate(nfs)
        self.assertEqual(source(nfs), '192.168.1.100:/volume/data')

    def test_rejections(self):
        for k,values in dict(key=['../foo','0'*33],host=['127.0.0.1','8.8.8.8','169.254.169.254'],
                share=['a/b','a b','..','data,exec','/tmp'],password=['','a\nfoo'],protocol=['ftp']).items():
            for v in values:
                with self.subTest(k=k,v=v), self.assertRaises(ValueError):
                    validate(dict(self.d,**{k:v}))
        with self.assertRaises(ValueError):
            validate(dict(self.d,protocol='nfs',share='a/../b'))

    def test_mount_identity(self):
        line = f'1 2 0:3 / {validate(self.d)} rw - cifs {source(self.d)} rw'
        with patch('pathlib.Path.read_text',return_value=line):
            self.assertTrue(mounted(self.d))
            self.assertFalse(mounted(dict(self.d,key='b'*32)))
            with self.assertRaises(ValueError):
                mounted(dict(self.d,share='other'))

    def test_root_request_rejects_unknown_action_and_readonly_type(self):
        for change in ({'action': 'format'}, {'readonly': 'false'}, {'share': 'a' * 513}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate(dict(self.d, **change))
