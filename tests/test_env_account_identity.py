import unittest
from types import SimpleNamespace
from unittest.mock import patch

from maslab.runtime import env_admin as admin


class AccountIdentityTests(unittest.TestCase):
    def test_timed_out_macos_creation_repairs_uid_before_returning(self):
        name = 'maslaba12345678'
        account = SimpleNamespace(pw_uid=502, pw_gid=1600,
                                  pw_gecos='maslab-agent:test', pw_dir='/var/empty')
        def command(args, timeout):
            if 'UniqueID' in args:
                account.pw_uid = int(args[-1])
            return (124, '', '') if args[0].endswith('sysadminctl') else (0, '', '')
        with patch.object(admin, '_linux', return_value=False), \
             patch.object(admin, '_run_bounded', side_effect=command) as run, \
             patch.object(admin, '_user_id', side_effect=lambda _: account.pw_uid), \
             patch.object(admin.pwd, 'getpwnam', return_value=account):
            admin._create_user(name, 1601, 1600, '/var/empty', 'maslab-agent:test')
        self.assertEqual(account.pw_uid, 1601)
        self.assertTrue(any('UniqueID' in c.args[0] for c in run.call_args_list))

    def test_failed_uid_repair_is_not_reported_as_created(self):
        account = SimpleNamespace(pw_uid=502, pw_gid=1600,
                                  pw_gecos='maslab-agent:test', pw_dir='/var/empty')
        with patch.object(admin, '_linux', return_value=False), \
             patch.object(admin, '_run_bounded', return_value=(124, '', '')), \
             patch.object(admin.time, 'sleep'), \
             patch.object(admin, '_user_id', return_value=502), \
             patch.object(admin.pwd, 'getpwnam', return_value=account):
            with self.assertRaisesRegex(admin.AdminError, 'UID 未正确设置'):
                admin._create_user('maslaba12345678', 1601, 1600, '/var/empty', 'maslab-agent:test')

    def test_saved_account_uid_mismatch_is_rejected(self):
        state = SimpleNamespace(data={'agents': {'test': {'user': 'maslaba12345678', 'uid': 1601}}})
        with patch.object(admin, '_user_id', return_value=502):
            with self.assertRaisesRegex(admin.AdminError, '拒绝复用'):
                admin._ensure_agent_account(state, 'test', None)

    def test_identity_waits_for_directory_lookup_cache(self):
        stale = SimpleNamespace(pw_uid=502, pw_gid=20)
        current = SimpleNamespace(pw_uid=1601, pw_gid=1600)
        with patch.object(admin.pwd, 'getpwnam', side_effect=[stale, current]), \
             patch.object(admin.time, 'sleep') as sleep:
            self.assertTrue(admin._wait_user_identity('maslaba12345678', 1601, 1600))
        sleep.assert_called_once_with(0.1)


if __name__ == '__main__':
    unittest.main()
