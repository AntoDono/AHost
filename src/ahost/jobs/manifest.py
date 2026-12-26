from __future__ import annotations

import errno
import ipaddress
import math
import os
import re
import stat
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import ENV_NAME_RE, NAME_RE, SIZE_RE

GPU_RE = re.compile(r"^GPU-[0-9A-Fa-f-]{8,}$")
IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,511}")
OUTPUT_RE = re.compile(r"/[A-Za-z0-9._/-]{1,255}")
MACHINE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,62}")
NETWORK_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
BUILTIN_NETWORKS = {"host", "none", "bridge", "default"}
MAX_DNS = 3
MAX_MANIFEST_BYTES = 64 * 1024
_UNIT_MB = {"k": 1 / 1024, "m": 1, "g": 1024, "": 1}


class JobSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    image: str
    command: str | None = None
    args: list[str] = []
    env: dict[str, str] = {}
    cores: int = Field(1, ge=1)
    memory: str = "2g"
    gpus: int = Field(0, ge=0)
    gpu: str | None = None
    priority: int = Field(50, ge=1, le=100)
    output: str = "/out"
    machine: str | None = None
    network: str | None = None
    dns: list[str] | None = Field(None, min_length=1, max_length=MAX_DNS)
    retries: int = Field(0, ge=0, le=10)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.fullmatch(v):
            raise ValueError(f"name must match {NAME_RE.pattern}")
        return v

    @field_validator("image")
    @classmethod
    def _image(cls, v: str) -> str:
        if not IMAGE_RE.fullmatch(v):
            raise ValueError("image must be a Docker image reference like name:tag")
        return v

    @field_validator("machine")
    @classmethod
    def _machine(cls, v: str | None) -> str | None:
        if v is not None and not MACHINE_RE.fullmatch(v):
            raise ValueError("machine must be a Nomad node name")
        return v

    @field_validator("network")
    @classmethod
    def _network(cls, v: str | None) -> str | None:
        if v is not None and (v in BUILTIN_NETWORKS or not NETWORK_RE.fullmatch(v)):
            raise ValueError(
                f"network must name a Docker network you created, matching {NETWORK_RE.pattern}, "
                f"not one of {', '.join(sorted(BUILTIN_NETWORKS))}"
            )
        return v

    @field_validator("dns")
    @classmethod
    def _dns(cls, v: list[str] | None) -> list[str] | None:
        for server in v or []:
            try:
                ip = ipaddress.ip_address(server)
            except ValueError:
                raise ValueError(f"dns: {server[:80]!r} is not an IP address") from None
            if isinstance(ip, ipaddress.IPv6Address) and (ip.ipv4_mapped or ip.scope_id):
                raise ValueError(f"dns: write {server!r} as a plain IPv4 or IPv6 address")
            if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise ValueError(f"dns: {server} is a loopback, link-local, multicast or unspecified address")
        return v

    @field_validator("memory")
    @classmethod
    def _memory(cls, v: str) -> str:
        if not SIZE_RE.match(v) or int(v.rstrip("kKmMgG")) == 0:
            raise ValueError(f"memory: bad size {v!r}, use a number with k, m or g (bare number = MB)")
        return v

    @field_validator("env")
    @classmethod
    def _env(cls, v: dict[str, str]) -> dict[str, str]:
        bad = [k for k in v if not ENV_NAME_RE.match(k)]
        if bad:
            raise ValueError(f"env: bad names {bad}")
        return v

    @field_validator("gpu")
    @classmethod
    def _gpu(cls, v: str | None) -> str | None:
        if v is not None and not GPU_RE.fullmatch(v):
            raise ValueError("gpu must be a card UUID like GPU-1a2b3c4d-...")
        return v

    @field_validator("output")
    @classmethod
    def _output(cls, v: str) -> str:
        if not OUTPUT_RE.fullmatch(v) or ".." in v.split("/"):
            raise ValueError("output must be an absolute path inside the container: letters, digits, . _ - /")
        return v

    @model_validator(mode="after")
    def _one_card(self) -> JobSpec:
        if self.gpu and self.gpus > 1:
            raise ValueError("gpu names one card; drop it or set gpus to 0 or 1")
        return self

    @model_validator(mode="after")
    def _network_needs_dns(self) -> JobSpec:
        if self.network and not self.dns:
            raise ValueError("network needs dns: without it lookups leave from the host, past the firewall")
        return self

    @property
    def memory_mb(self) -> int:
        n, unit = int(self.memory.rstrip("kKmMgG")), self.memory[-1].lower()
        return max(1, math.ceil(n * _UNIT_MB.get(unit, 1)))

    @property
    def gpu_count(self) -> int:
        return 1 if self.gpu else self.gpus


def _read(apps_dir: Path | str, name: str) -> bytes:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    folder = os.open(Path(apps_dir) / "jobs", flags | os.O_DIRECTORY)
    try:
        fd = os.open(f"{name}.toml", flags, dir_fd=folder)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise ValueError("the manifest must be a regular file, not a link") from None
        raise
    finally:
        os.close(folder)
    with open(fd, "rb") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise ValueError("the manifest must be a regular file, not a link")
        data = f.read(MAX_MANIFEST_BYTES + 1)
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError(f"the manifest is larger than {MAX_MANIFEST_BYTES // 1024} KB")
    return data


def load_job(apps_dir: Path | str, name: str) -> JobSpec:
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"the file name must match {NAME_RE.pattern}")
    try:
        spec = JobSpec.model_validate(tomllib.loads(_read(apps_dir, name).decode()))
    except RecursionError:
        raise ValueError("the manifest is nested too deeply") from None
    if spec.name != name:
        raise ValueError(f"name {spec.name!r} must match the file name {name!r}")
    return spec


def load_jobs(apps_dir: Path | str) -> tuple[dict[str, JobSpec], dict[str, str]]:
    specs: dict[str, JobSpec] = {}
    errors: dict[str, str] = {}
    for p in sorted((Path(apps_dir) / "jobs").glob("*.toml")):
        if p.name.startswith(("_", ".")):
            continue
        try:
            specs[p.stem] = load_job(apps_dir, p.stem)
        except (ValueError, OSError) as e:
            errors[p.stem] = str(e)
    return specs, errors
