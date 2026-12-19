"""Databricks SQL connections for the process's configured identity."""
import atexit
from contextlib import contextmanager, suppress
from functools import lru_cache, partial
from queue import Empty, LifoQueue
from threading import BoundedSemaphore, Lock
from time import monotonic


def connect(warehouse_id, *, config=None):
    from databricks import sql
    from databricks.sdk.core import Config

    if config is None:
        config = Config()
    hostname = config.host.removeprefix('https://').removeprefix('http://').rstrip('/')
    return sql.connect(server_hostname=hostname, http_path=f'/sql/1.0/warehouses/{warehouse_id}',
                       credentials_provider=lambda: config.authenticate)


class _ReadPool:
    def __init__(self, open_connection, *, size=4, max_idle=300, max_reads=128):
        self._open_connection = open_connection
        self._slots = BoundedSemaphore(size)
        self._idle = LifoQueue()
        self._max_idle = max_idle
        self._max_reads = max_reads

    def _checkout(self):
        try:
            connection, returned_at, reads = self._idle.get_nowait()
        except Empty:
            return self._open_connection(), 0
        if monotonic() - returned_at < self._max_idle:
            return connection, reads
        self._close(connection)
        return self._open_connection(), 0

    @contextmanager
    def connection(self):
        if not self._slots.acquire(timeout=30):
            raise TimeoutError('All Databricks SQL read connections are busy.')
        try:
            connection, reads = self._checkout()
            try:
                yield connection
            except BaseException:
                self._close(connection)
                raise
            else:
                # The connector retains references to closed cursors until the session closes.
                if reads + 1 >= self._max_reads:
                    self._close(connection)
                else:
                    self._idle.put_nowait((connection, monotonic(), reads + 1))
        finally:
            self._slots.release()

    @staticmethod
    def _close(connection):
        with suppress(Exception):
            connection.close()

    def close_idle(self):
        while True:
            try:
                connection, _, _ = self._idle.get_nowait()
            except Empty:
                return
            self._close(connection)


_pool_lock = Lock()


@lru_cache(maxsize=None)
def _read_pool(warehouse_id):
    from databricks.sdk.core import Config

    pool = _ReadPool(partial(connect, warehouse_id, config=Config()))
    atexit.register(pool.close_idle)
    return pool


def read_connection(warehouse_id):
    # Only initialize one SDK credential provider per warehouse, even on concurrent first reads.
    with _pool_lock:
        pool = _read_pool(warehouse_id)
    return pool.connection()
