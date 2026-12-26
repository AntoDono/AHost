from __future__ import annotations

import os
import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict

DEFAULT_CONFIG = Path(os.environ.get("AHOST_CONFIG", "/etc/ahost/ahost.toml"))


class _S(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Paths(_S):
    apps_dir: str = "/home/me/apps"
    allowed_roots: list[str] = ["/home/me"]
    deny_paths: list[str] = []
    etc_dir: str = "/etc/ahost"
    state_dir: str = "/var/lib/ahost"
    systemd_dir: str = "/etc/systemd/system"


class Run(_S):
    default_user: str = "me"
    home: str | None = None
    uv_bin: str | None = None
    nvm_dir: str | None = None
    conda_root: str | None = None


class Ports(_S):
    range: tuple[int, int] = (10000, 10999)
    reserved: list[int] = []


class Nginx(_S):
    sites_dir: str = "/etc/nginx/ahost.d"
    legacy_available: str = "/etc/nginx/sites-available"
    legacy_enabled: str = "/etc/nginx/sites-enabled"
    log_dir: str = "/var/log/nginx/ahost"
    catch_all: bool = True
    listen_ipv6: bool = False


class Certs(_S):
    email: str = ""
    webroot: str = "/var/www/ahost-acme"
    live_dir: str = "/etc/letsencrypt/live"
    options_file: str = "/etc/letsencrypt/options-ssl-nginx.conf"
    dhparam: str = "/etc/letsencrypt/ssl-dhparams.pem"


class Dns(_S):
    provider: str = "none"
    static_hosts: list[str] = []
    ddclient_conf: str = "/etc/ddclient/ddclient.conf"


class Gpu(_S):
    enabled: bool = True


class Ui(_S):
    domain: str | None = None
    bind: str = "127.0.0.1:9900"
    session_hours: int = 12
    totp: str = "optional"


class Observe(_S):
    units: list[str] = []


class Jobs(_S):
    enabled: bool = False
    nomad_addr: str = "http://127.0.0.1:4646"
    token_file: str = "/etc/ahost/nomad.token"
    submit_token_file: str = "/etc/ahost/nomad-submit.token"
    datacenter: str = "home"
    output_root: str = "/srv/ahost-jobs"
    ahost_node: str | None = None
    events_file: str | None = None
    networks: list[str] = []


class Config(_S):
    paths: Paths = Paths()
    run: Run = Run()
    ports: Ports = Ports()
    nginx: Nginx = Nginx()
    certs: Certs = Certs()
    dns: Dns = Dns()
    gpu: Gpu = Gpu()
    ui: Ui = Ui()
    observe: Observe = Observe()
    jobs: Jobs = Jobs()

    @property
    def home(self) -> str:
        return self.run.home or f"/home/{self.run.default_user}"

    @property
    def uv_bin(self) -> str:
        return self.run.uv_bin or f"{self.home}/.local/bin/uv"

    @property
    def nvm_dir(self) -> str:
        return self.run.nvm_dir or f"{self.home}/.nvm"

    @property
    def conda_root(self) -> str:
        return self.run.conda_root or f"{self.home}/anaconda3"


def load(path: Path | str | None = None) -> Config:
    p = Path(path) if path else Path(os.environ.get("AHOST_CONFIG", "/etc/ahost/ahost.toml"))
    if not p.exists():
        raise FileNotFoundError(f"AHost config not found: {p} (set AHOST_CONFIG or pass --config)")
    with p.open("rb") as f:
        return Config.model_validate(tomllib.load(f))
