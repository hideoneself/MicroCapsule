import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
import test_integration as environment
from app.services import bubblewrap

class OperationsTests(unittest.TestCase):
    def test_service_cpu_budget_is_unlimited(self):
        from app.services.operations import cpu_budget
        self.assertEqual(cpu_budget(types.SimpleNamespace(execution_mode='service', max_cpu_time_s=300)), 0)
        self.assertEqual(cpu_budget(types.SimpleNamespace(execution_mode='task', max_cpu_time_s=30)), 30)

    def test_zero_cpu_budget_keeps_other_limits(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'cgroup.procs').touch()
            with mock.patch.object(bubblewrap.sys, 'platform', 'linux'), mock.patch.object(bubblewrap.resource, 'setrlimit') as limits, mock.patch.object(bubblewrap.ctypes, 'CDLL') as libc:
                libc.return_value.prctl.return_value = 0
                bubblewrap.apply_limits(d, 0)
                self.assertFalse(any(c.args[0] == bubblewrap.resource.RLIMIT_CPU for c in limits.call_args_list))
                self.assertTrue(any(c.args[0] == bubblewrap.resource.RLIMIT_NOFILE for c in limits.call_args_list))

    def test_failed_process_is_not_ready(self):
        from app.services.operations import wait_ready
        with self.assertRaisesRegex(RuntimeError, '退出'):
            wait_ready(types.SimpleNamespace(poll=lambda: 1), 5000, 1)

    def test_disk_usage_does_not_follow_symlinks(self):
        from app.services.operations import directory_bytes
        with tempfile.TemporaryDirectory() as d:
            root=Path(d, 'app'); root.mkdir()
            Path(d,'secret').write_bytes(b'x'*100)
            (root/'link').symlink_to(Path(d,'secret'))
            (root/'own').write_bytes(b'123')
            self.assertEqual(directory_bytes(root),3)

    def test_insufficient_memory_rejects_launch(self):
        from app.services.operations import check_memory
        with mock.patch('app.services.operations.available_memory_mb', return_value=300):
            with self.assertRaisesRegex(RuntimeError, '内存'):
                check_memory(256, reserve_mb=256)


class UpgradeTests(unittest.TestCase):
    def test_archive_traversal_is_rejected_without_writes(self):
        import zipfile
        from app.services.upgrades import stage_snapshot_archive
        with tempfile.TemporaryDirectory() as d:
            archive=Path(d,'bad.zip')
            with zipfile.ZipFile(archive,'w') as z: z.writestr('../outside','bad')
            with self.assertRaises(ValueError): stage_snapshot_archive(archive,Path(d,'stage'))
            self.assertFalse(Path(d,'outside').exists())

    def test_partial_apply_restores_old_files_and_removes_new(self):
        from app.services.upgrades import apply_files
        import os
        with tempfile.TemporaryDirectory() as d:
            root=Path(d,'root'); stage=Path(d,'stage'); backup=Path(d,'backup')
            root.mkdir(); stage.mkdir()
            (root/'a').write_text('old'); (stage/'a').write_text('new'); (stage/'b').write_text('added')
            original=os.replace
            def fail(source,target):
                if str(target)==str(root/'b'): raise OSError('disk full')
                return original(source,target)
            with mock.patch('app.services.upgrades.os.replace',side_effect=fail):
                with self.assertRaises(OSError): apply_files(stage,root,backup)
            self.assertEqual((root/'a').read_text(),'old')
            self.assertFalse((root/'b').exists())

class PolicyTests(unittest.TestCase):
    def test_web_app_cannot_select_disconnected_network(self):
        from app.services.operations import validate_app_options
        with self.assertRaises(ValueError): validate_app_options({'execution_mode':'service','network_mode':'none'})
        self.assertEqual(validate_app_options({'execution_mode':'task','network_mode':'none'})['network_mode'],'none')

    def test_report_capability_requires_explicit_service_declaration(self):
        from app.services.operations import validate_app_options
        self.assertFalse(validate_app_options({'execution_mode':'service'})['report_enabled'])
        self.assertTrue(validate_app_options({'execution_mode':'service','report_enabled':True})['report_enabled'])
        for config in ({'report_enabled':'true'}, {'execution_mode':'task','report_enabled':True}):
            with self.assertRaises(ValueError): validate_app_options(config)

    def test_bad_resource_limits_are_rejected(self):
        from app.services.operations import validate_app_options
        for config in ({'max_memory_mb':-1},{'restart_limit':999},{'health_path':'//attacker/'},{'max_disk_mb':True}):
            with self.assertRaises(ValueError): validate_app_options(config)

    def test_upload_never_deletes_an_existing_destination(self):
        import asyncio
        from app.services.operations import save_upload
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d,'existing'); dest.write_text('keep')
            with self.assertRaises(FileExistsError):
                asyncio.run(save_upload(None,dest,10))
            self.assertEqual(dest.read_text(),'keep')

    def test_streaming_upload_removes_partial_file_on_limit(self):
        import asyncio
        from app.services.operations import save_upload
        chunks=iter([b'123',b'456',b''])
        async def read(size): return next(chunks)
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d,'upload')
            with self.assertRaises(ValueError): asyncio.run(save_upload(types.SimpleNamespace(read=read),dest,4))
            self.assertFalse(dest.exists())

    def test_database_backup_is_consistent_and_private(self):
        import sqlite3
        from app.services.upgrades import backup_database
        with tempfile.TemporaryDirectory() as d:
            source=Path(d,'source.db'); dest=Path(d,'backup.db')
            with sqlite3.connect(source) as db:
                db.execute('create table x (v text)'); db.execute("insert into x values ('saved')")
            backup_database('sqlite:///'+str(source),dest)
            with sqlite3.connect(dest) as db: self.assertEqual(db.execute('select v from x').fetchone()[0],'saved')
            self.assertEqual(dest.stat().st_mode&0o777,0o600)

    def test_unsigned_v1_release_is_rejected(self):
        import hashlib,json,zipfile
        from app.services.upgrades import stage_archive,REQUIRED
        from app.services.release_trust import TrustStore
        with tempfile.TemporaryDirectory() as d:
            files={name:b'# valid source\n' for name in REQUIRED}
            meta={'format':1,'ubuntu':'24.04','python':'3.12','files':{k:hashlib.sha256(v).hexdigest() for k,v in files.items()}}
            arc=Path(d,'release.zip')
            with zipfile.ZipFile(arc,'w') as z:
                for name,value in files.items(): z.writestr('backend/'+name,value)
                z.writestr('backend/release.json',json.dumps(meta))
            with self.assertRaises(ValueError):
                stage_archive(arc,Path(d,'bad'),TrustStore({},Path(d)))

class ReadinessTests(unittest.TestCase):
    def test_http_readiness_requires_success_without_redirect(self):
        import http.server, threading
        from app.services.operations import wait_ready
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path=='/health' else 302)
                self.send_header('Location','http://127.0.0.1:1/never-follow')
                self.end_headers()
            def log_message(self,*args): pass
        server=http.server.HTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            process=types.SimpleNamespace(poll=lambda: None)
            wait_ready(process,server.server_port,0,'/health')
            with self.assertRaisesRegex(RuntimeError,'超时'): wait_ready(process,server.server_port,0,'/redirect')
        finally:
            server.shutdown(); server.server_close(); thread.join()

class LifecycleRegressionTests(unittest.TestCase):
    setUp = environment.IntegrationTests.setUp
    def test_detail_exposes_operations_fields(self):
        self.app.last_error='启动超时'; self.app.execution_mode='task'; self.db.commit()
        response=self.client.get('/api/apps/demo',headers={'Authorization':'Bearer '+self.token})
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['last_error'],'启动超时')
        self.assertEqual(response.json()['execution_mode'],'task')

    def test_policy_update_does_not_replace_app_data(self):
        headers={'Authorization':'Bearer '+self.token}
        self.app.restart_count=1; self.db.commit()
        response=self.client.put('/api/apps/demo/policy',headers=headers,json={'max_memory_mb':128})
        self.assertEqual(response.status_code,200)
        self.db.refresh(self.app)
        self.assertEqual(self.app.status,'running')
        self.assertEqual(self.app.max_memory_mb,128)
        self.assertEqual(self.app.restart_count,1)
        self.app.status='stopped'; self.db.commit()
        response=self.client.put('/api/apps/demo/policy',headers=headers,json={'max_memory_mb':128,'health_path':'/ready'})
        self.assertEqual(response.status_code,200)
        self.db.refresh(self.app)
        self.assertEqual(self.app.max_memory_mb,128)
        self.assertEqual(self.app.health_path,'/ready')
        self.assertEqual(self.app.restart_count,0)

    def test_duplicate_start_preserves_existing_runtime(self):
        from app.services.app_lifecycle import start_app_runtime
        from app.services.sandbox import SandboxError
        with self.assertRaises(SandboxError): start_app_runtime(self.app,self.db)
        self.db.refresh(self.app)
        self.assertEqual(self.app.status,'running')
        self.assertEqual(self.app.port,5099)

class MaintenanceTests(unittest.TestCase):
    setUp = environment.IntegrationTests.setUp

    def test_failed_recovery_consumes_bounded_budget(self):
        from app.services import maintenance,app_lifecycle
        maintenance._stop.clear()
        self.app.status='error'; self.app.restart_limit=2; self.app.restart_count=0; self.db.commit()
        with mock.patch.object(app_lifecycle,'start_app_runtime',side_effect=RuntimeError('fails')) as start:
            for _ in range(4): maintenance.maintain_app(self.app,self.db)
        self.assertEqual(start.call_count,2)
        self.db.refresh(self.app)
        self.assertEqual(self.app.restart_count,2)

    def test_backup_retention_preserves_unknown_and_latest(self):
        from app.services.upgrades import prune_backups
        import os
        with tempfile.TemporaryDirectory() as d:
            for index in range(5):
                path=Path(d,f'snapshot_{index}.tar.gz'); path.write_bytes(b'x'); os.utime(path,(index+1,index+1))
            Path(d,'full-manual.tar.gz').write_bytes(b'keep')
            prune_backups(d,keep=2)
            self.assertEqual({p.name for p in Path(d).iterdir()},{'snapshot_3.tar.gz','snapshot_4.tar.gz','full-manual.tar.gz'})

class FullBackupTests(unittest.TestCase):
    def test_full_restore_replaces_newer_files_and_restores_app_data(self):
        import importlib.util,sqlite3
        from app.config import settings
        script=environment.SOURCE/'tools/backup_restore.py'
        spec=importlib.util.spec_from_file_location('mc_backup_tool',script)
        tool=importlib.util.module_from_spec(spec); spec.loader.exec_module(tool)
        with tempfile.TemporaryDirectory() as d:
            root=Path(d,'platform').resolve(); root.mkdir()
            for name in ('app','apps/demo/data','logs','uploads','data'): (root/name).mkdir(parents=True,exist_ok=True)
            (root/'app/main.py').write_text('# platform')
            (root/'config.ini').write_text('[server]\nsecret_key=test\n')
            (root/'requirements.lock.txt').write_text('# locked')
            (root/'apps/demo/data/result.txt').write_text('saved')
            db_path=root/'data/platform.db'
            with sqlite3.connect(db_path) as db:
                db.execute('create table example (value text)')
                db.execute("insert into example values ('saved')")
            archive=Path(d,'full.tar.gz')
            with mock.patch.object(tool,'ROOT',root), mock.patch.multiple(settings,apps_dir=str(root/'apps'),data_dir=str(root/'data'),logs_dir=str(root/'logs'),uploads_dir=str(root/'uploads'),database_connection='sqlite:///'+str(db_path)):
                tool.backup(archive)
                (root/'new-after-backup').write_text('must disappear')
                (root/'apps/demo/data/result.txt').write_text('new')
                tool.restore(archive)
            self.assertFalse((root/'new-after-backup').exists())
            self.assertEqual((root/'apps/demo/data/result.txt').read_text(),'saved')
            self.assertTrue(list(Path(d).glob('microcapsule-before-restore-*')))

if __name__=='__main__': unittest.main()
