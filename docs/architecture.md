# Architecture

## Components

| Component | Runs as | Role |
|---|---|---|
| `ahost` (FastAPI + CLI, uv project) | `ahost` system user, from `/opt/ahost/venv` | reads manifests, computes plans, serves the API and UI, streams logs/status |
| `ahost-helper` | root, via one sudoers rule for user `ahost`; runs from root-owned `/opt/ahost/venv` | renders and installs generated files, runs systemctl/nginx/certbot/ddclient. Fixed verbs only. See [security.md](security.md) |
| `ahost@.service` / `ahost@.target` | systemd templates | one instance per app (or per process of a multi-process app) |
| `/etc/ahost/apps/<instance>.sh` | inside each unit | generated per process: `cd`, runtime `PATH`/`VIRTUAL_ENV`, then `exec` the command. Readable, so you can see exactly what runs |
| nginx | as installed | serves `/etc/nginx/ahost.d/*.conf` next to any existing sites |
| certbot | as installed | issues certs with the webroot challenge; its own timer renews them |
| SQLite (`/var/lib/ahost/ahost.db`) | `ahost` | port registry, apply history, health samples, UI users |

Manifests are the **source of truth**. The database only holds things that can't be derived from them
(which port an app was given, history, users). Generated files are never hand-edited; the next apply overwrites them.

## The reconcile loop

```
load manifests ─▶ validate ─▶ allocate/free ports ─▶ render desired files ─▶ diff against disk + live state
      ─▶ plan (list of steps) ─▶ apply steps in order, each verified, each reversible
```

- **Idempotent.** A second `apply` with no manifest changes is a no-op.
- **Minimal.** Only what changed is touched: a GPU change restarts the service but leaves nginx alone,
  and a route change reloads nginx without restarting the service.
- **Dry-run first-class.** `ahost plan [app]` prints the exact steps and file diffs; the UI preview uses the same output.
- **Ordered and verified:** unit → start → wait for port + health → site → reload → probe the public URL.
  A failed step rolls back that step and stops; earlier successful steps stay (and are reported).

## Apps: processes + routes

An app is a set of **processes** (what systemd runs) and **routes** (what nginx serves). One model covers
an API, a static site, a GPU worker without HTTP, and a multi-process app with a frontend, API and scheduler.
Field reference: [manifest.md](manifest.md).

## systemd

Unit naming: `ahost@<app>.service`, or `ahost@<app>:<process>.service` for multi-process apps. App names match
`^[a-z][a-z0-9-]*$`, so `:` never collides. Multi-process apps also get `ahost@<app>.target`, and every process has
`PartOf=` it, so start/stop/restart of the app acts on all processes.

Template (abridged):
```ini
[Unit]
Description=AHost app %i
After=network.target

[Service]
Type=simple
EnvironmentFile=-/etc/ahost/apps/%i.env
ExecStart=/etc/ahost/apps/%i.sh
Restart=always
RestartSec=5
KillMode=control-group
SyslogIdentifier=ahost-%i

[Install]
WantedBy=multi-user.target
```

The per-app `override.conf` sets `User`, `WorkingDirectory`, ordering (`After=`/`Wants=`, e.g. postgresql),
`Type`, `ExecReload`, timeouts, restart policy, resource limits and sandbox directives.

Design notes:
- `After=network.target`, not `network-online.target`: on hosts where `systemd-networkd-wait-online` fails
  (e.g. an unplugged NIC), `network-online` adds minutes to boot.
- **Environment precedence:** `EnvironmentFile=` entries are applied in order, later ones win. The app's own `.env`
  comes first and AHost's `/etc/ahost/apps/<app>.env` last, so `PORT` and AHost-managed values always win.
  (A start script that re-sources `.env` itself can still override; the importer flags that.)
- The run script `exec`s the command, so `$MAINPID` is the app process, which keeps `ExecReload=kill -HUP $MAINPID` and
  `KillMode=mixed` correct. It's a `#!/bin/bash` script, so an app's restricted `PATH` can't break it. Commands with
  shell operators (`&&`, `|`, …) run via `bash -c`.
- The manifest's `env` is rendered as `Environment=`, so the app's own `.env` still overrides it, exactly as with a
  hand-written unit. Only AHost-owned values (`PORT`, GPU variables) live in the env file, which wins over everything.
- **Stop in the UI = stop + disable** (the app stays stopped across reboots); Start = enable + start.

## Ports

- Auto-allocated from `ports.range` (default 10000–10999) and stored in the registry. Before assigning, AHost checks
  live listeners (`ss -ltn`, v4 and v6), so services outside AHost are never collided with. `ports.reserved` is never used.
- A manifest may pin a port (`port = 5120`), e.g. when adopting a service other things already call by port.
- Injected as `$PORT`; multi-process apps get one per process that declares a port.
- Freed when the app is removed; kept across restarts and edits.

## nginx

- `nginx.conf` includes `/etc/nginx/ahost.d/*.conf` **after** existing `sites-enabled`, so adoption can happen next to
  hand-written sites.
- `00-default.conf`: an explicit **HTTPS catch-all** (`listen 443 ssl default_server`, self-signed cert, `return 444`).
  Without one, nginx uses the first 443 block it loads, and that silently changes as sites are added or moved.
- `00-common.conf`: shared snippets defined once: the `map $http_upgrade $connection_upgrade`, and the ACME webroot location.
- One file per app: an HTTP→HTTPS redirect server (which also serves ACME challenges) and one HTTPS server per certificate.
- Route defaults (overridable per route): WebSocket upgrade on; streaming on (`proxy_buffering off`, `proxy_cache off`,
  `X-Accel-Buffering: no`, long read timeout); standard `X-Forwarded-*` headers; per-app access/error logs in `log_dir`.
- Upstream names are prefixed with the app (`<app>_<process>`), so they never clash across files.
- **Duplicate `server_name` detection is done by AHost** across all enabled nginx files before writing.
  nginx only warns about duplicates, so `nginx -t` alone doesn't catch them.
- Every write goes: render → `nginx -t` → reload, and on failure the previous file is restored. Swapping a legacy
  site for a generated one is a single helper verb with a single reload.

## Certificates

certbot with the **webroot** challenge; certbot never edits nginx files.

For a new domain:
1. check that DNS resolves to this server; if not, stop with a clear message (no wasted Let's Encrypt attempts)
2. write the site HTTP-only (challenge + redirect), test, reload
3. `certbot certonly --webroot -w <webroot> --cert-name <app> -d … --deploy-hook "systemctl reload nginx"`
4. write the full site, test, reload

Renewal is certbot's own timer. Adding or removing a domain reissues the app's cert with the new list.
Adopted services can keep existing certificates (`certs` in the manifest), whatever authenticator they used, and
be switched to webroot later with `certbot reconfigure`. The dashboard shows each domain's expiry from the live
TLS handshake. On removal, the cert's renewal config is archived so certbot stops renewing an unserved name;
deleting the cert is a separate, explicit choice.

## GPUs

- Cards are identified by **UUID**. On multi-GPU machines, the `nvidia-smi` index, the `/dev/nvidiaN` minor number and
  CUDA's default device order are often three **different** numberings, so any index-based scheme pins the wrong card.
- AHost reads the mapping from `nvidia-smi --query-gpu=index,uuid,pci.bus_id` and
  `/proc/driver/nvidia/gpus/*/information` (bus → device minor).
- For an app with `gpus = [...]`: `CUDA_DEVICE_ORDER=PCI_BUS_ID`, `CUDA_VISIBLE_DEVICES=<uuids>`, and at sandbox level
  `strict`, `DevicePolicy=closed` + `DeviceAllow=` for the chosen `/dev/nvidiaN` plus `nvidiactl`, `nvidia-uvm`,
  `nvidia-uvm-tools`, `nvidia-modeset`.
- `CUDA_VISIBLE_DEVICES` renumbers visible cards from 0. Apps that hard-code `cuda:N` need that value updated; the UI warns
  when a manifest's env contains `cuda:` device strings.
- The GPU panel maps `nvidia-smi --query-compute-apps` PIDs to units through `/proc/<pid>/cgroup`, so it attributes
  memory to AHost apps and to unmanaged services alike.

## Sandboxing

systemd's own sandboxing: the same kernel primitives as bubblewrap (namespaces, seccomp, cgroups), but declarative,
auditable with `systemd-analyze security`, and with resource limits built in.

| Level | Adds |
|---|---|
| `none` | nothing (default for adopted services) |
| `standard` | `ProtectSystem=strict`, `PrivateTmp`, `NoNewPrivileges`, home hidden (`ProtectHome=tmpfs`) except bound paths |
| `strict` | + no capabilities, `SystemCallFilter=@system-service`, GPU device allow-list, `MemoryMax`/`CPUQuota` if set |

What survives restarts:

| Path inside the app | Backed by | Persistent |
|---|---|---|
| workdir, `rw_paths` | bind mount of the real directory | yes |
| declared `caches` (huggingface, torch, uv, pip…) | bind mount | yes |
| toolchains (uv pythons, nvm, conda) | read-only bind, auto-detected from the runtime | n/a |
| `/tmp` | private | no |
| any other home path | size-capped tmpfs | no, and writes fail when full, so a forgotten bind fails loudly instead of eating RAM |

Apps that run their own sandbox inside (e.g. something that calls `bwrap`) can't use `strict`.

## DNS (optional)

With `dns.provider = "ddclient"`, AHost renders ddclient's host list from all manifests' domains plus
`dns.static_hosts`. Names leave the list when their app is removed; the UI then reminds you to delete the DNS record,
because a stale A record on a dynamic IP eventually points at someone else's machine. A wildcard record
(`*.example.com`) removes the per-app DNS step entirely.

## Observed units

Services AHost doesn't manage (databases, a hand-tuned gateway, anything you're not ready to adopt) can be listed in
`observe` in the server config. They appear in the dashboard with status, logs and GPU usage, and their controls
are disabled. AHost never writes their unit or site.

## Jobs

Batch jobs run on HashiCorp Nomad, installed as is; AHost is a client of its HTTP API on `127.0.0.1:4646`.

```
<apps_dir>/jobs/<name>.toml ─▶ ahost-helper: validate, pick allowed GPUs, build the Nomad job ─▶ Docker container on some machine
                                                                          └─▶ <output_root>/<run id>
```

- **Two tokens.** Reading uses a read-only token from the CLI and the dashboard. Submit, cancel and retry go through the
  root helper (`jobs/actions.py` calls it, `jobs/privileged.py` holds its checks), the only holder of the token that can
  change jobs. Why: [security.md](security.md#jobs).
- **Nomad holds the state.** AHost keeps no copy of runs: every view is read from Nomad, which forgets a finished run
  after 7 days. Jobs that AHost didn't submit are not shown.
- **`ahost top`** ([cli.md](cli.md#ahost-top)) keeps reading and drawing apart: `top/monitor.py` polls each source in its
  own thread, so one that hangs can't freeze the screen, and turns the readings into a `Frame`; `top/view.py` draws a
  `Frame` at any size, `top/machine.py` the block of one machine.
  `top/local.py` reads this machine from `/proc`. `tools/top_demo.py` draws one from made-up data, `--svg FILE` as a
  picture.
- **Metrics come from a file, not from Nomad.** `jobs/metrics.py` reads the events another program appends to
  `[jobs] events_file` and keeps the times of each job in memory. The dashboard holds one reader, which reads for at most
  0.4 s per request and continues at the next one. See [metrics.md](metrics.md).
- **Two schedulers share the AHost machine** without seeing each other. CPU and memory are split by a fixed
  reservation in Nomad's config. GPUs are split at submit: AHost excludes the cards apps hold with a constraint on
  `${device.ids}`, and Nomad gives each remaining card to one run.
- **Nomad versions:** device id constraints need Nomad 1.5, and filter single cards correctly from 1.5.9 and 1.6.2 on.

Using it: [jobs.md](jobs.md). Installing it: [nomad-setup.md](nomad-setup.md).

## Code map

What each module under `src/ahost/` does and the decisions behind it. The code carries no comments or docstrings
(enforced by `tools/lint_comments.py`); this section is where that knowledge lives.

- `cli.py`: the `ahost` command line. Unprivileged; anything that needs root goes through `sudo ahost-helper`.
  Command help lives in each command's `help=` argument. `ahost guide` prints `docs/agents.md` (packaged as
  `ahost/guide.md`, or read from the source checkout).
- `tools/nomad_dev_test.py <nomad binary>`: starts a local Nomad dev agent with ACLs on, loads the two policies from
  `deploy/nomad/`, runs `tests/test_nomad_dev.py` through the helper's code and stops the agent.
- `helper.py`: `ahost-helper`, the only code that runs as root. Invoked as `sudo /usr/local/sbin/ahost-helper
  <verb> [args]`. It takes app names, never file contents: it loads the manifest itself, validates it (model and
  policy) and renders every file from its own templates. Config always comes from `/etc/ahost/ahost.toml`, never
  from the environment or the caller. Every write must land in one of AHost's own directories and is skipped when
  the content is unchanged. Start, stop and restart act on the `ahost@<app>.target` (processes are `PartOf` it);
  enable and disable act on every unit. Until the dashboard's certificate exists, its port 80 site answers only
  ACME challenges and returns 503, so the login page is never served over plain HTTP.
- `certbot` in the helper refuses to re-request a certificate issued in the last day: Let's Encrypt allows 5
  identical certificates a week, so a wrong "does not cover" verdict must fail loudly instead of burning that
  budget on every apply.
- `host.py`: read-only facts about the live host; nothing needs root and anything unreadable is reported as
  unknown. `/etc/letsencrypt/live` is root-only, so certificate presence is read from the renewal configs. The
  certificate itself is authoritative for the domains it covers (the helper can read it). Unprivileged callers fall
  back to the renewal config's `[[webroot_map]]`, which only lists the domains validated at the last issue: when
  Let's Encrypt reuses a recent validation the map is empty, so an empty map means unknown, not "no domains". A cert
  whose domains are unknown counts as usable; one known to lack a domain is re-issued for the new set.
- `models.py`: the manifest model, one `App` per `<apps_dir>/<name>.toml`. The same model validates manifests for the
  CLI, the API and the root helper. Anything security-relevant (users, paths, env names, raw nginx) is checked here
  or in `policy.py`, so the helper never trusts its caller. Top-level `command`, `runtime`, `port` and friends are
  shorthand for a process called `main`; top-level `env` stays app-wide and top-level `after` is unit ordering, not
  process ordering. The caller's dict is never mutated.
- `policy.py`: checks that need server context (config, allow-lists, the filesystem). They run in the unprivileged
  CLI to report problems early and in the root helper to enforce them. Raw nginx snippets may not use directives
  that read or write arbitrary files or run code as the nginx master; the helper sets logging and TLS itself.
- `manifest_io.py`: reads and writes manifests. Writing uses tomlkit so hand-written comments in manifests survive
  UI edits. Loading returns `(apps, errors)` so one broken file does not hide the rest.
- `ports.py`: the port registry. Pinned ports are recorded as is; `port = "auto"` gets the lowest free port in the
  range that is not reserved, not registered to another process and not listening (IPv4 or IPv6). An auto port
  stays stable across applies. With `commit=False` (used by `plan`) nothing is written.
- `render.py`: pure functions of (manifest, config, ports, facts) that render the unit override, env file, run
  script and nginx site. No I/O except reading templates, so the same code runs in `plan` and in the helper. The
  env file holds only values AHost owns (PORT, identity, GPUs) and wins over everything else. Sandboxed processes
  get all homes hidden behind small tmpfs mounts, so writes to unbound home paths fail loudly instead of eating RAM.
  Under a router, static routes always use `alias` (`root` would append the router prefix to the folder), and in
  strip mode redirects (relative, or absolute to the same domain) and cookies are put back under the prefix while
  redirects elsewhere (OAuth providers, other sites) are left alone. Router paths whose app is missing or not
  applied answer 404 or 503 instead of failing the whole router.
- `plan.py`: what `apply` would do, without changing anything. Uses the real port registry when readable, else an
  in-memory copy, so plan works without root.
- `ops.py`: operations shared by the CLI and the web API: calling the helper (the API never lets sudo prompt), health
  checks with curl (so `--resolve` works without DNS tricks), baselines, apply and lifecycle. `remove` keeps the
  project folder and certificate, moves the manifest to `<apps_dir>/.deleted/`, and leaves the app's router paths
  reserved so the address can be reused.
- `ddclient.py`: keeps ddclient's host list in sync. `ddclient.conf` holds credentials, so this module never touches
  or returns anything but host lines. The file is split into blocks starting at a `protocol=` line; a block's zone is
  its `login=` value (Namecheap uses the domain as login). Host lines (lines without `=`) are replaced by the desired
  hosts for that zone; every other line is kept byte for byte, and a block that cannot be attributed is left alone.
- `gpu.py`: GPU inventory by UUID (see GPUs above).
- `importer/`: turns a hand-written systemd unit and nginx site into a manifest plus a report of everything that did
  not map 1:1, aiming for the same command, port, env, user, ordering and nginx behaviour. Port detection order:
  explicit bind, then `Environment=PORT`, then the `.env` PORT, then the live listener. Dotenv values are read only
  for PORT detection and never written anywhere. `parse.py` holds small parsers for units and sites, enough for
  adoption, not a full grammar.
- `api/`: the web API and static dashboard, run as the `ahost` user on 127.0.0.1 behind nginx (`ahost.service`).
  The CSP allows exactly the dashboard's inline scripts and is recomputed whenever `index.html` changes, so a UI
  reinstall never leaves a running server with stale hashes. `auth.py` keeps users and sessions in SQLite (argon2id
  with library defaults) and rate-limits failed logins per key. `system.py` reads `/proc` and `/sys` only; per-CPU
  load is sampled over 0.3 s when the last sample is stale and per-process CPU over 0.4 s, not a lifetime average.

Tools: `tools/demo_server.py` runs the real dashboard against a fictional server for screenshots and UI work
(everything read from the host is replaced by made-up data); `tools/screenshots.py` captures the README screenshots
from it; `tools/lint_comments.py` fails on any comment or docstring in Python.

## Lint gate

`.github/workflows/lint.yml` runs on every pull request and on pushes to `main`, and fails on any violation. The same
checks by hand:

```bash
uv run ruff check && uv run ruff format --check && uv run python tools/lint_comments.py && uv run pytest -q
cd ui && bun install --frozen-lockfile && bun run lint
```

`uvx pre-commit install` runs the lint part before each commit (`.pre-commit-config.yaml`).
