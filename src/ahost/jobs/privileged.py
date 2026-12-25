from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from ..config import Config
from .nomad import NomadClient, NomadError
from .service import JobError

ADDR_RE = re.compile(r"http://127\.0\.0\.1:([0-9]{1,5})")
PROC_TCP = Path("/proc/net/tcp")
LISTEN = "0A"
ROOT_UID = 0
MOUNT_FLAGS = {"nosuid": 2, "nodev": 4}


def _root_owned(path: Path, forbidden: int, want: str) -> os.stat_result:
    try:
        st = path.lstat()
    except OSError as e:
        raise JobError(f"{path}: {e.strerror}") from None
    if st.st_uid != ROOT_UID or st.st_mode & forbidden:
        raise JobError(f"{path} must be {want}")
    return st


def submit_token(cfg: Config) -> str:
    path = Path(cfg.jobs.submit_token_file)
    st = _root_owned(path, 0o077, "owned by root and closed to group and others")
    if not stat.S_ISREG(st.st_mode):
        raise JobError(f"{path} is not a regular file")
    token = path.read_text().strip()
    if not token:
        raise JobError(f"{path} is empty")
    return token


def check_listener(cfg: Config) -> None:
    m = ADDR_RE.fullmatch(cfg.jobs.nomad_addr)
    if not m:
        raise JobError("jobs.nomad_addr must be http://127.0.0.1:<port> to submit or cancel")
    local = f"0100007F:{int(m[1]):04X}"
    rows = [line.split() for line in PROC_TCP.read_text().splitlines()[1:]]
    owners = {r[7] for r in rows if r[1] == local and r[3] == LISTEN}
    if not owners:
        raise NomadError(0, f"nomad unreachable at {cfg.jobs.nomad_addr}: nothing listens there")
    if owners != {str(ROOT_UID)}:
        raise JobError(f"{cfg.jobs.nomad_addr} is served by a process that isn't root; not sending the token")


def mount_flags(path: Path) -> int:
    return os.statvfs(path).f_flag


def check_output_root(cfg: Config) -> None:
    path = Path(cfg.jobs.output_root)
    st = _root_owned(path, 0o022, "owned by root and not writable by group or others")
    if not stat.S_ISDIR(st.st_mode):
        raise JobError(f"{path} is not a folder")
    flags = mount_flags(path)
    missing = [name for name, bit in MOUNT_FLAGS.items() if not flags & bit]
    if missing:
        raise JobError(f"{path} must be mounted with {' and '.join(missing)}; see docs/nomad-setup.md")


def client(cfg: Config) -> NomadClient:
    if not cfg.jobs.enabled:
        raise JobError("jobs are off: set [jobs] enabled = true in the AHost config")
    check_listener(cfg)
    return NomadClient(cfg.jobs.nomad_addr, submit_token(cfg))
