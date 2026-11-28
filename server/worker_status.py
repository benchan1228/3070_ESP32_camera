"""Read the live worker's advisory lock and its one-time model readiness marker."""


def mark_mode(lock, mode):
    lock.seek(0)
    lock.truncate()
    lock.write(mode)
    lock.flush()


def worker_mode(data_dir):
    try:
        import fcntl
    except ImportError:
        return 'unknown'
    try:
        with (data_dir/'worker.lock').open('r', encoding='ascii') as probe:
            try:
                fcntl.flock(probe, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                mode = probe.read(32)
                return mode if mode in ('gpu_ready', 'cpu_review') else 'starting'
            return 'offline'
    except FileNotFoundError:
        return 'offline'
    except (OSError, UnicodeError):
        return 'unknown'
