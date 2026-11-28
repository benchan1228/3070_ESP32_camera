import importlib.util
from pathlib import Path
import tempfile
import unittest

from worker_status import mark_mode, worker_mode


@unittest.skipUnless(importlib.util.find_spec('fcntl'), 'The deployed worker uses Linux file locks')
class WorkerStatusTests(unittest.TestCase):
    def test_startup_ready_review_and_release(self):
        import fcntl
        with tempfile.TemporaryDirectory() as work:
            data = Path(work)
            self.assertEqual(worker_mode(data), 'offline')
            with (data/'worker.lock').open('a+', encoding='ascii') as worker:
                fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(worker_mode(data), 'starting')
                for mode in ('starting', 'gpu_ready', 'cpu_review'):
                    mark_mode(worker, mode)
                    self.assertEqual(worker_mode(data), mode)
            self.assertEqual(worker_mode(data), 'offline')
