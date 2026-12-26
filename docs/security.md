# Security

AHost can start processes, write system config and reload nginx, so it's effectively root-adjacent. The design goal:
**a compromise of the web UI, or of any hosted app, must not become root.**

## Threat model

| Actor | Can | Must not be able to |
|---|---|---|
| A hosted app (runs as the app user) | read/write its own files; with sandboxing, only its binds | call the root helper; edit other apps' generated config; read `/etc/ahost/apps/*.env` |
| The `ahost` service (web UI/API) | edit manifests, ask the helper for fixed operations, run containers if [jobs](#jobs) are on | write arbitrary files as root; run arbitrary root commands; start a unit as root unless allow-listed |
| An anonymous internet user | reach the login page | anything else |

## Privilege separation

- `ahost` runs as its own system user, **not** the user apps run as. Otherwise any app could impersonate the manager.
- It shares only the manifest directory with the operator through a group (`ahost`, setgid dir, 2770).
- One sudoers line, for that user only:
  ```
  ahost ALL=(root) NOPASSWD: /usr/local/sbin/ahost-helper
  ```
- The helper and everything it imports are root-owned (`/usr/local/sbin/ahost-helper`, `/opt/ahost/`), so neither `ahost`
  nor any app can change what runs as root. The runtime is built by uv with root's own Python install dir and cache
  (`UV_PYTHON_INSTALL_DIR=/opt/ahost/python`, `UV_CACHE_DIR=/var/cache/ahost-uv`). A user's uv cache or uv-managed
  Python would let that user poison what root executes.

## The helper renders; it never writes supplied content

The helper takes **an app name**, not file contents. It loads that app's manifest, validates it with the strict model,
and renders files from its own root-owned templates. Checks, in addition to the schema:

- **User:** the app user by default; `root` only if the app is in root-owned `/etc/ahost/root.allow`.
- **Paths** (workdir, static, rw/ro paths): `realpath` must be under `allowed_roots` and outside `deny_paths`.
  No symlink escapes.
- **Env names** denied: `LD_PRELOAD`, `LD_LIBRARY_PATH`, `LD_AUDIT`, `NODE_OPTIONS`, `PYTHONSTARTUP`, `BASH_ENV`, `ENV`,
  `PROMPT_COMMAND`, and `PATH`/`PYTHONPATH` for root apps.
- **Raw nginx** (`raw_server`, `raw_http`) denied directives: `access_log`, `error_log`, `include`, `load_module`,
  `ssl_certificate*`, `lua*`, `perl*`, `js_*`, `root`/`alias` outside the app's workdir, `proxy_pass` to a unix socket
  outside the app's workdir. `raw_http` names must be prefixed `<app>_`.
- **Domains:** unique across manifests and all enabled nginx files.
- **Units:** systemctl only on `ahost@*` / `ahost@*.target`, plus legacy units listed in root-owned
  `/etc/ahost/legacy.allow` (used only while adopting existing services).

Verbs:

| Verb | Effect |
|---|---|
| `install` | template units, nginx common + catch-all files (idempotent) |
| `apply-unit <app>` | allocate ports; render env file(s) (0600), run script(s), unit override(s); daemon-reload |
| `apply-site <app>` | render site, `nginx -t`, reload; restore the previous file on failure. Refuses while a legacy site still serves the domain |
| `swap-site <app>` | disable the manifest's `legacy.site` + render the new site, **one** `nginx -t` + reload; restore both on failure |
| `unswap-site <app>` | rollback: remove the generated site and re-enable the legacy one, one reload |
| `legacy-unit <action> <app>` | systemctl on the manifest's `legacy.unit`, only if listed in `legacy.allow` |
| `remove <app>` | stop/disable, remove generated files, archive the cert's renewal config |
| `unit <start\|stop\|restart\|enable\|disable> <app>` | systemctl on the app's `ahost@` units (or its target) |
| `cert <app>` | certbot webroot for the manifest's domains |
| `ddclient-hosts` | render the ddclient host list, restart ddclient |
| `nginx-log <app> <access\|error> [--follow]` | read-only stream of that app's nginx logs |
| `job-submit <job> [order]` | validate the job's manifest, make its output folder, send Nomad a job built by the helper. The order, 32 lowercase hex characters, becomes the container's `ORDER_ID` |
| `job-cancel <run> [job]` | stop a run that AHost submitted; with a job name, only a run of that job |
| `job-retry <run>` | submit the current manifest of a finished run again; refused for a run that had an order |

Every call is logged to the journal with caller, verb, app and result. An order is logged as `order=yes`, never its value.

## Web UI

- Binds to `127.0.0.1`; exposed only through nginx with HTTPS (as its own AHost app, `ahost-ui`).
- Password login: argon2id hashes, HttpOnly + Secure + SameSite=Strict session cookie, CSRF token on every mutating
  request, login rate limiting (per IP and per account), optional TOTP.
- No default password: the first user is created on the CLI (`ahost user add`).
- Secrets entered in the UI are write-only: shown masked, never returned by the API.
- Every mutating action is recorded in the apply history (who, when, what, result).

### The dashboard gets an origin of its own

Nothing else is ever served from the dashboard's origin (scheme + host + port). This is why a router can't use
`ui.domain`, and why apps can't be mounted under a path of the dashboard's domain. The helper and the API refuse both.

Browsers isolate pages by origin, not by path. If an app were served at `https://ahost.example.com/chat/`,
next to the dashboard at `https://ahost.example.com/`, any script running on the app's pages would be same-origin
with the dashboard. That includes an XSS bug in the app, or a compromised npm package in its frontend. Such a script
could:

- `fetch('/api/...')` with the signed-in admin's session. The browser attaches the cookie because the request goes to
  `/api/`; a cookie `Path` only filters by the request URL, never by the page that made the request. The `X-AHost`
  header check passes too, since same-origin scripts may set custom headers.
- fake the path it came from. `Origin` carries no path. `Referer` does, but same-origin scripts can set it
  (`fetch(url, { referrer: '/rack' })`) or leave it out.
- `window.open('/rack')` and operate the dashboard through its DOM, which same-origin pages are allowed to do.

Stripping the session cookie in nginx before it reaches the app only hides it from the app's backend. The attack runs
in the admin's browser, so that doesn't help. Hardening such as `Cross-Origin-Opener-Policy`, in-memory tokens and
blocking service workers makes an attack harder, but it doesn't add up to a boundary. Through the dashboard, an
attacker controls the whole server: units, manifests, and root-rendered nginx and systemd config. So AHost relies only
on what browsers do enforce:

| Setup | Dashboard | Apps / routers | Why it is safe |
|---|---|---|---|
| With domains | `https://ahost.example.com` | own domains, or a router such as `https://apps.example.com/<app>` | different host |
| Without domains (LAN, localhost) | `http://server:9900` | anything on port 80 or the apps' own ports | different port |

Routers need a domain today; a domainless router on the server's IP would sit in the second row.

The session cookie is host-only: it has no `Domain` attribute, so a sibling subdomain like `apps.example.com` never
receives it.

Apps under one router do share an origin with each other (see [routers.md](routers.md)). That is a trade-off you
choose per app. It never puts the dashboard at risk.

## Secrets

- Put secrets in `/etc/ahost/apps/<app>.env` (0600, root) via the UI or `ahost secret set`, or keep them in the app's
  own `.env` (make sure it's `0600`). Never in the manifest, which is meant to be committed.
- `ahost doctor` warns about world/group-readable `.env` files in app workdirs.

## Jobs

With `[jobs]` on, AHost can have Nomad start containers. **Being able to send Nomad a job is the same as being root on
every machine in the cluster**, for two reasons that Nomad's access rules can't switch off:

- `volumes`: job output needs `volumes.enabled`, and with it a raw job can bind mount any host path, `/etc` included.
- `devices`: a raw job can ask for any host device, such as the disk that holds `/`, and read and write it as root.
  Nomad's Docker driver has no setting that forbids this.

So no unprivileged user holds a token that can submit. There are two:

| Token | File | May |
|---|---|---|
| read | `/etc/ahost/nomad.token`, `0640 root:ahost` | list and read machines, jobs, runs and logs |
| submit | `/etc/ahost/nomad-submit.token`, `0600 root:root` | also submit and stop jobs. Only `ahost-helper` uses it |

The read token also covers what `ahost top` and the Machines page show. Nomad's server passes on a machine's CPU,
memory, disk space and GPU readings to a token with node `read`, and the queue needs `list-jobs` and `read-job`. The
policy already has all three.

Submit, cancel and retry are helper verbs that take a job name or a run id. Submit also takes an order and cancel a job
name, nothing else. The helper:

- accepts only names, run ids and orders of the exact shape AHost uses;
- opens `<apps_dir>/jobs/<name>.toml` without following links, and refuses links, hard links, pipes and files over 64 KB;
- validates it with the strict model, where devices, mounts, privileges, capabilities and users don't exist, and
  image, output, machine, network and dns have a narrow format, so Nomad's `${...}` can't be used in them;
- refuses a Docker network that isn't listed under `[jobs] networks` in the root-owned `/etc/ahost/ahost.toml`. The list is
  empty by default. The host's network, another container's (`container:<id>`) and Docker's other built-in ones are
  refused even when listed;
- refuses a manifest with `network` but no `dns`, because Docker would send its lookups from the host,
  [past the network's firewall](jobs.md#dns);
- applies the [GPU ownership rule](jobs.md#who-gets-a-gpu) and builds the Nomad job itself;
- refuses to work if the submit token is readable by anyone but root, if Nomad's address isn't `127.0.0.1`, or if the
  process listening there isn't root's (another user could take the port while Nomad is down and collect the token).

### Containers and the host

The dashboard's user can write job manifests, so assume that whoever controls it can run any image. A container that
runs as root on a host where the attacker also has an ordinary user can be turned into root on that host. These rules
prevent the known ways:

| Way | Closed by |
|---|---|
| the job leaves a setuid program or a disk device node in its output, and a host user opens it | `output_root` is mounted `nosuid,nodev`; the helper checks this before every submit |
| someone swaps a run's folder for a link to `/etc` before the container starts | `output_root` is writable only by root; the helper checks this too |
| the same files left in Nomad's own allocation folders | `/opt/nomad` is `0700` |
| a container process takes the uid of a host user, who then reaches a device node in the container through `/proc/<pid>/root` | jobs run as uid 0 without the `setuid`, `setgid` and `mknod` capabilities and with `no-new-privileges`, so they can't become another uid |
| a host user or a container talks to Nomad's server ports, which trust any peer without mTLS | the [firewall files](nomad-setup.md#3-firewall): on the server only root and the workers reach them, on a worker containers don't |

The helper enforces what it can see. The mode of `/opt/nomad` and the firewall depend on following
[nomad-setup.md](nomad-setup.md).

### What a compromised dashboard can still do

- Run any image and any code in an ordinary container on any machine, as often as it likes. That includes filling disks,
  cores and memory that jobs may use, and mining.
- Use every GPU no app holds. Pins live in app manifests, which it can also edit, and it can stop apps, so treat all
  GPUs as within its reach.
- Reach the home network and the internet from those containers, including host services that listen on more than
  `127.0.0.1`.
- Put a container on any Docker network listed under [`[jobs] networks`](jobs.md#network), none by default. There it
  reaches every port of the other containers on that network, which a job on the default bridge can't. So list only
  networks made for jobs. Never list a `macvlan` or `ipvlan` one: it puts the job on the home network, past firewall rules
  for Docker's bridges, the [worker's](nomad-setup.md#3-firewall) included.
- Leave `network` out of any manifest. A firewall on a job network limits the jobs in it, not whoever can write manifests.
  To limit those too, cover Docker's default bridge as well.
- Read every job's manifest, environment and logs, and the output folders. Change files inside the output folders. Stop
  any run. Don't put secrets in job manifests.
- Everything listed for it in the threat model above, such as changing apps.

It can't send Nomad a job of its own making, mount a host path, get a host device, join the host's network or run
privileged. What remains between a container and root is the kernel, Docker and the NVIDIA toolkit, so keep them patched.

**Members of the `ahost` group** can read the same things and write the same manifests. They can't run the helper
without their own sudo rights, unless you add the rule below. They can still plant a manifest, or change one, that you
or the dashboard later submit. AHost apps run as your user, so if you are in the group, so are they.

### Submitting from a shell

`ahost job submit`, `cancel` and `retry` call `sudo ahost-helper`, which asks for your password like every other change.
To skip the password for jobs only, add a file with `sudo visudo -f /etc/sudoers.d/ahost-jobs`:

```
me ALL=(root) NOPASSWD: /usr/local/sbin/ahost-helper job-submit [a-z]*, /usr/local/sbin/ahost-helper job-cancel [a-z]*, /usr/local/sbin/ahost-helper job-retry [a-z]*
```

The `*` also matches spaces; the helper refuses extra arguments. The rule lets anything running as `me`, hosted apps
included, do what the list above says about containers. Leave it out if you don't need it.

### An account that may run only certain jobs

A web app that queues jobs shouldn't get the rule above. Give its service account this one instead, with
`sudo visudo -f /etc/sudoers.d/ahost-bridge`. Here the account is `bridge` and it may submit and cancel the job `text`:

```
Cmnd_Alias AHOST_TEXT = /usr/local/sbin/ahost-helper job-submit text [0-9a-f]*, /usr/local/sbin/ahost-helper job-cancel [a-z]* text
Defaults!AHOST_TEXT !log_allowed
bridge ALL=(root) NOPASSWD: AHOST_TEXT
```

For another job, add the same two commands with its name to the alias. The account then runs:

```bash
ahost job submit text --order "$order" --json
ahost job cancel "$run" --job text
```

- **Submit** works only with an order: without one the command doesn't match. sudo compares the job name literally, so
  `text` doesn't allow `text-2`.
- **Cancel** is limited by the job name at the end. The helper looks the run up and refuses if it belongs to another
  job. Don't leave the name out and match run ids instead: `job-cancel text-[0-9]*` also matches the runs of a job
  called `text-2`.
- `*` also matches spaces, so sudo lets some malformed calls through to the helper. The helper refuses them.
- `!log_allowed` (sudo 1.8.29 or newer) keeps sudo from writing the order to its log each time. The helper still logs
  caller, job and run id. Refused commands are logged in full.
- There is no rule for `job-retry`. Submit again with a new order.

Keep the account out of the `ahost` group. The group can write job manifests, so a member could change what `text` runs.
Without the group it can't read the Nomad token either, so `ahost job status`, `queue` and `logs` don't work for it. The
output of `submit` has the run id; let the job itself report when it is done.

The rule is only as narrow as the manifests it names. The dashboard and every member of the `ahost` group can edit those.

### Who can read an order

AHost keeps an order out of everything it prints or logs, and out of the dashboard. It still passes through places that
others can read:

| Where | Who can read it | For how long |
|---|---|---|
| the command line of `ahost`, `sudo` and the helper | every user on the machine, with `ps`, unless `/proc` is mounted with `hidepid` | about a second, during submit |
| sudo's log | root and whoever may read the system log | as long as the log is kept. Not written with `!log_allowed`, except for refused commands |
| the journal's own `_CMDLINE` field (`journalctl -o verbose`), which journald adds to the lines of sudo and the helper | root and the groups `adm` and `systemd-journal` | as long as the journal is kept |
| the job in Nomad | anyone with the read token: the `ahost` group, so the dashboard and every app that runs as a member | from submit until Nomad drops the run, 7 days after it ends |
| the container's environment | root, the `docker` group and everything inside the container, on the machine that runs it | until the container is removed |
| the output of a job that prints it | anyone who asks Nomad for the logs directly; `ahost job logs` and the dashboard hide it | as long as the logs are kept |

So treat it as a ticket, not a password. Make it random, let it work once, and let it expire. Once the job has used it, a
copy is worth nothing. Until then, everyone in the table could use it first, and a run can wait in the queue for hours. If
that matters, also check where the request comes from.

Network exposure and the rest of the trust model: [nomad-setup.md](nomad-setup.md#what-this-trusts).

## Sandboxing

See [architecture.md](architecture.md#sandboxing). Adopted services start at `none`, so their behavior doesn't change
during adoption. Raise the level per app afterwards and check with `systemd-analyze security ahost@<app>`.
