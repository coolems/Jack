"""SERVER-side CLIENT distribution versioning (one hash, computed by the SERVER).

The SERVER owns the CLIENT folder: at every startup it hashes the files it owns and
writes the resulting stamp into CLIENT/client_version.txt. The CLIENT only reads that
stamp and presents it on connect; it never hashes anything itself.
"""

from .version import (
    FILES_FILENAME,
    VERSION_FILENAME,
    client_dir,
    compute_client_hash,
    current_files,
    current_hash,
    managed_files,
    refresh_client_version,
    reset_for_tests,
    set_client_dir,
    version_response,
    version_status,
)

__all__ = [
    "FILES_FILENAME",
    "VERSION_FILENAME",
    "client_dir",
    "compute_client_hash",
    "current_files",
    "current_hash",
    "managed_files",
    "refresh_client_version",
    "reset_for_tests",
    "set_client_dir",
    "version_response",
    "version_status",
]
