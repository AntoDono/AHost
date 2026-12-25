from __future__ import annotations

import math
import re
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import ENV_NAME_RE, NAME_RE, SIZE_RE

GPU_RE = re.compile(r"^GPU-[0-9A-Fa-f-]{8,}$")
_UNIT_MB = {"k": 1 / 1024, "m": 1, "g": 1024, "": 1}


class JobSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    image: str = Field(min_length=1)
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
    retries: int = Field(0, ge=0, le=10)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError(f"name must match {NAME_RE.pattern}")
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
        if v is not None and not GPU_RE.match(v):
            raise ValueError("gpu must be a card UUID like GPU-1a2b3c4d-...")
        return v

    @field_validator("output")
    @classmethod
    def _output(cls, v: str) -> str:
        if not v.startswith("/") or ".." in v.split("/") or ":" in v:
            raise ValueError("output must be an absolute path inside the container")
        return v

    @model_validator(mode="after")
    def _one_card(self) -> JobSpec:
        if self.gpu and self.gpus > 1:
            raise ValueError("gpu names one card; drop it or set gpus to 0 or 1")
        return self

    @property
    def memory_mb(self) -> int:
        n, unit = int(self.memory.rstrip("kKmMgG")), self.memory[-1].lower()
        return max(1, math.ceil(n * _UNIT_MB.get(unit, 1)))

    @property
    def gpu_count(self) -> int:
        return 1 if self.gpu else self.gpus


def load_job(path: Path) -> JobSpec:
    with path.open("rb") as f:
        spec = JobSpec.model_validate(tomllib.load(f))
    if spec.name != path.stem:
        raise ValueError(f"{path}: name {spec.name!r} must match the file name {path.stem!r}")
    return spec


def load_jobs(apps_dir: Path | str) -> tuple[dict[str, JobSpec], dict[str, str]]:
    specs: dict[str, JobSpec] = {}
    errors: dict[str, str] = {}
    for p in sorted((Path(apps_dir) / "jobs").glob("*.toml")):
        if p.name.startswith(("_", ".")):
            continue
        try:
            specs[p.stem] = load_job(p)
        except (ValueError, OSError, tomllib.TOMLDecodeError) as e:
            errors[p.stem] = str(e)
    return specs, errors
