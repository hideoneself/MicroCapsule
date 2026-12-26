"""Exercise the NAS recovery migration against an existing storage table."""
import importlib.util
import unittest
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


class NasRecoveryMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_existing_rows(self):
        engine = sa.create_engine('sqlite:///:memory:')
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE nas_storage ('
                                 'key VARCHAR(32) PRIMARY KEY, app_id VARCHAR(128) NOT NULL, '
                                 'host VARCHAR(15) NOT NULL, protocol VARCHAR(4) NOT NULL, '
                                 'share TEXT NOT NULL, username TEXT NOT NULL, secret TEXT NOT NULL, '
                                 'enabled BOOLEAN NOT NULL, readonly BOOLEAN NOT NULL)')
            conn.exec_driver_sql("INSERT INTO nas_storage VALUES "
                                 "('key', 'sample', '10.10.10.7', 'smb', 'Down', 'user', "
                                 "'encrypted', 1, 0)")
            module_path = Path(__file__).resolve().parents[1] / 'alembic/versions/021_nas_recovery_status.py'
            spec = importlib.util.spec_from_file_location('nas_migration_under_test', module_path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                module.upgrade()
            columns = {column['name'] for column in sa.inspect(conn).get_columns('nas_storage')}
            self.assertTrue({'last_error', 'last_checked_at', 'last_recovered_at'} <= columns)
            self.assertEqual(conn.exec_driver_sql('SELECT last_error FROM nas_storage').scalar_one(), '')
            with Operations.context(context):
                module.downgrade()
            self.assertNotIn('last_error', {column['name'] for column in sa.inspect(conn).get_columns('nas_storage')})
            self.assertEqual(conn.exec_driver_sql('SELECT secret FROM nas_storage').scalar_one(), 'encrypted')
        engine.dispose()


if __name__ == '__main__':
    unittest.main()
