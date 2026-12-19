import unittest
from unittest.mock import Mock, patch

from research_app.warehouse import _ReadPool


class WarehouseReadPoolTests(unittest.TestCase):
    def test_reuses_returned_sessions_and_keeps_active_leases_separate(self):
        first, second = Mock(), Mock()
        connect = Mock(side_effect=[first, second])
        pool = _ReadPool(connect, size=2)
        self.addCleanup(pool.close_idle)

        with pool.connection() as connection:
            self.assertIs(connection, first)
            with pool.connection() as other:
                self.assertIs(other, second)
        with pool.connection() as reused:
            self.assertIs(reused, first)

        self.assertEqual(connect.call_count, 2)
        first.close.assert_not_called()
        second.close.assert_not_called()

    def test_failed_read_discards_session_and_releases_slot(self):
        failed, replacement = Mock(), Mock()
        pool = _ReadPool(Mock(side_effect=[failed, replacement]), size=1)
        self.addCleanup(pool.close_idle)

        with self.assertRaisesRegex(RuntimeError, 'session closed'):
            with pool.connection():
                raise RuntimeError('session closed')
        failed.close.assert_called_once_with()
        with pool.connection() as connection:
            self.assertIs(connection, replacement)

    def test_idle_session_expires(self):
        expired, replacement = Mock(), Mock()
        pool = _ReadPool(Mock(side_effect=[expired, replacement]), size=1, max_idle=300)
        self.addCleanup(pool.close_idle)

        with patch('research_app.warehouse.monotonic', return_value=0):
            with pool.connection():
                pass
        with patch('research_app.warehouse.monotonic', return_value=300):
            with pool.connection() as connection:
                self.assertIs(connection, replacement)
        expired.close.assert_called_once_with()

    def test_connection_failure_releases_slot(self):
        recovered = Mock()
        pool = _ReadPool(Mock(side_effect=[OSError('offline'), recovered]), size=1)
        self.addCleanup(pool.close_idle)

        with self.assertRaisesRegex(OSError, 'offline'):
            with pool.connection():
                self.fail('Connection should have failed')
        with pool.connection() as connection:
            self.assertIs(connection, recovered)

    def test_recycles_busy_sessions_to_bound_retained_cursors(self):
        used, replacement = Mock(), Mock()
        pool = _ReadPool(Mock(side_effect=[used, replacement]), max_reads=2)
        self.addCleanup(pool.close_idle)

        for _ in range(2):
            with pool.connection() as connection:
                self.assertIs(connection, used)
        used.close.assert_called_once_with()
        with pool.connection() as connection:
            self.assertIs(connection, replacement)
