"""Shared freshness rules for local book covers, including external replacements."""
import hashlib
import os
import stat

from .content_thumbs import source_revision


def cover_version(config, folder, modified):
    """Version immutable cover URLs even if Calibre did not touch metadata.db."""
    base = getattr(config, "config_calibre_dir", None)
    if base and not getattr(config, "config_use_google_drive", False) and folder is not None:
        try:
            revision = source_revision(os.path.join(base, folder, "cover.jpg"))
            return hashlib.blake2s(repr(revision).encode("ascii"), digest_size=12).hexdigest()
        except OSError:
            pass
    return hashlib.blake2s(str(modified).encode("utf-8"), digest_size=12).hexdigest()


def current_cover_file(source, cached):
    # An external copy can restore the old modification time. Its status-change
    # time on POSIX still tracks the replacement, even for an in-place edit.
    return (stat.S_ISREG(cached.st_mode) and cached.st_size > 0 and source.st_size > 0
            and max(source.st_mtime_ns, source.st_ctime_ns) <= cached.st_mtime_ns)
