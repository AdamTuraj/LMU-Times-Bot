"""Store the GridOS token without logging it, including on headless servers."""

import os
from pathlib import Path
import stat
import tempfile

import keyring

SERVICE = "LMU Times Bot SimGrid"
USERNAME = "community-token"


def _token_path():
    configured = os.environ.get("SIMGRID_TOKEN_FILE")
    return Path(configured) if configured else Path(__file__).resolve().parents[1] / ".simgrid-token"


def _read_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise OSError("Token path must be a regular file")
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise PermissionError("Token file must be owned by the bot account with mode 0600")
    return path.read_text(encoding="utf-8").strip() or None


def get_token():
    path = _token_path()
    if path.exists() or path.is_symlink():
        return _read_file(path)
    return keyring.get_password(SERVICE, USERNAME)


def set_token(token):
    path = _token_path()
    if not path.exists() and not path.is_symlink():
        try:
            keyring.set_password(SERVICE, USERNAME, token)
            return
        except Exception:
            # A headless service may have no credential-store backend.
            pass
    else:
        _read_file(path)
    fd, temporary = tempfile.mkstemp(prefix=".simgrid-token-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(token)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
