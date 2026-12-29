"""Bound local cover misses without tying up the gevent request loop."""
from threading import local
from time import monotonic
from types import SimpleNamespace

from sqlalchemy.orm import Session

try:
    import gevent
    from gevent.event import Event
    from gevent.threadpool import ThreadPool
except ImportError:
    gevent = None

from . import config, fs, logger
from .cover_cache import cover_version
from .tasks import thumbnail


log = logger.create()
_state = local()
_MAX_JOBS = 128
_MAX_REQUESTS = 192
_WAIT = 4.0
BUSY = object()


def enabled():
    return (gevent and isinstance(gevent.getcurrent(), gevent.Greenlet)
            and (thumbnail.use_PIL or thumbnail.use_IM))


def _generate(key, deadline):
    # gevent logs uncaught worker exceptions (including local paths) before
    # propagating them to the hub. Handle conversion failures on this thread.
    try:
        return _generate_local(key, deadline)
    except Exception as exc:
        log.debug('Cover generation failed: %s', type(exc).__name__)
        return BUSY


def _generate_local(key, deadline):
    engine, library, book_id, path, resolution, revision = key
    if (monotonic() >= deadline or config.config_use_google_drive or
            library != config.config_calibre_dir or cover_version(config, path, None) != revision):
        return BUSY
    # Keep the scheduler's lock, freshness checks and atomic publication together.
    # Neither the request session nor its ORM instances may cross threads.
    session = Session(bind=engine, expire_on_commit=False)
    try:
        book = SimpleNamespace(id=book_id, path=path)
        row, _ = thumbnail.ensure_cover_thumbnail(session, fs.FileSystem(), book, resolution, library)
        if row is None:
            return None  # The original already fits.
        return SimpleNamespace(filename=row.filename, generated_at=row.generated_at)
    finally:
        session.close()


class _CoverPool:
    def __init__(self, hub):
        self.pool = ThreadPool(2, hub=hub)
        self.jobs = {}
        self.available = Event()
        self.requests = 0

    def _run(self, key, deadline):
        try:
            return self.pool.apply(_generate, (key, deadline))
        except Exception as exc:
            log.debug('Cover generation failed: %s', type(exc).__name__)
            return BUSY
        finally:
            del self.jobs[key]
            self.available.set()

    def get(self, key, deadline):
        if self.requests >= _MAX_REQUESTS:
            return BUSY
        self.requests += 1
        try:
            while key not in self.jobs and len(self.jobs) >= _MAX_JOBS:
                self.available.clear()
                if not self.available.wait(timeout=max(0, deadline - monotonic())):
                    return BUSY
            job = self.jobs.get(key)
            if job is None:
                # A disconnected waiter must not cancel a shared job or release
                # its slot before the native worker finishes.
                job = self.jobs[key] = gevent.spawn(self._run, key, deadline)
            return gevent.with_timeout(max(0, deadline - monotonic()), job.get, timeout_value=BUSY)
        finally:
            self.requests -= 1


def generate(engine, book, resolution, revision):
    hub = gevent.get_hub()
    covers = getattr(_state, 'covers', None)
    if covers is None or covers.pool.hub is not hub:
        covers = _state.covers = _CoverPool(hub)
    library = config.config_calibre_dir
    deadline = monotonic() + _WAIT
    # If a replacement raced conversion, coalesce one retry on the new
    # revision instead of sending a full original to every waiting client.
    for _ in range(2):
        result = covers.get((engine, library, book.id, book.path, resolution, revision), deadline)
        if config.config_use_google_drive or library != config.config_calibre_dir:
            break
        current = cover_version(config, book.path, book.last_modified)
        if current == revision:
            return result, revision
        if monotonic() >= deadline:
            break
        revision = current
    return BUSY, revision
