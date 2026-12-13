import unittest

from app.services.log_presentation import admin_audit_record


class AuditDashboardProjectionTests(unittest.TestCase):
    def test_login_record_has_account_ip_and_result(self):
        row = admin_audit_record('[2026-12-12 12:00:00] AUDIT user=alice ip=192.0.2.1 action=login result=success role=admin')
        self.assertEqual((row['account'], row['ip'], row['action'], row['result']),
                         ('alice', '192.0.2.1', '账号登录', '成功'))

    def test_app_record_shows_actor_and_result_without_inventing_ip(self):
        row = admin_audit_record('[2026-12-12 12:00:00] AUDIT {"actor":2,"app":"demo","action":"start","result":"success"}')
        self.assertEqual((row['account'], row['ip'], row['action'], row['result']),
                         ('用户 #2', '未记录', '启动应用', '成功'))
        self.assertEqual(row['app_id'], 'demo')

    def test_microapp_visit_has_account_and_app_without_claiming_completion(self):
        row = admin_audit_record('[2026-12-12 12:00:00] AUDIT user=alice action=access_app app_id=demo method=GET')
        self.assertEqual((row['account'], row['app_id'], row['action'], row['result']),
                         ('alice', 'demo', '访问应用', '已授权'))

    def test_untrusted_fields_are_not_reflected(self):
        row = admin_audit_record('[2026-12-12 12:00:00] AUDIT {"actor":2,"app":"PRIVATE_SECRET","action":"container_create","result":"success"}')
        self.assertEqual(row['app'], '—')
        self.assertNotIn('container_create', str(row))
        self.assertEqual(row['ip'], '未记录')
        self.assertEqual(admin_audit_record('[2026-12-12 12:00:00] AUDIT {"actor":2,"app":"demo","action":[],"result":"success"}')['result'], '未记录')


if __name__ == '__main__':
    unittest.main()
