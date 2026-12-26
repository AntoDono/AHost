# `ahost` command reference

`ahost` runs as your normal user. Read-only commands never need root. Commands that change the system call
`sudo /usr/local/sbin/ahost-helper <verb>`, which asks for your password. The helper takes names only (and an order
id for `job submit`) and renders every file itself from the validated manifest.

Every command takes `-c/--config PATH`. The default is `$AHOST_CONFIG`, then `/etc/ahost/ahost.toml`. The
`--json` flag prints machine-readable output. For a step-by-step guide aimed at agents and scripts, run
`ahost guide` ([agents.md](agents.md)).

## Read-only

| Command | What it does |
|---|---|
| `ahost status [--json]` | every app process: unit, active/enabled, port, domains, router paths |
| `ahost validate [APP...]` | schema + policy check of manifests; exit 1 on errors |
| `ahost plan [APP...] [--no-diff] [--json]` | what `apply` would change: ports, files (with diffs), steps; exit 1 on errors |
| `ahost logs APP [-n N] [-f]` | journal of all the app's processes |
| `ahost router list [--json]` | routers and their paths |
| `ahost router plan NAME` | the nginx site a router would get, as a diff |
| `ahost baseline APP [--compare]` | record (or compare) how the app responds through local nginx |
| `ahost import --unit U --name N [--site S] [--write]` | draft a manifest from a hand-written unit + nginx site (prints unless `--write`) |
| `ahost top [--interval S] [--once] [--color C] [--glyphs G] [--queue-rows N] [--gradient]` | full-screen view of every machine and the job queue, refreshed every 2 s: [below](#ahost-top) |
| `ahost guide` | print the agent guide |

## Apps (need sudo)

| Command | What it does |
|---|---|
| `ahost apply APP` | make the system match the manifest: port, unit, start, wait until healthy, nginx site, certificate, and every router path pointing at the app. Idempotent. |
| `ahost start APP` | enable + start (comes back after reboots) |
| `ahost stop APP` | stop + disable (stays stopped after reboots) |
| `ahost restart APP` | restart all its processes (re-runs the start command; doesn't rebuild or migrate) |
| `ahost remove APP [--yes]` | off hosting: units, site and port released; its router paths become reserved. The folder, data and certificate are kept; the manifest moves to `<apps_dir>/.deleted/` |

Editing a manifest changes nothing until `ahost apply`.

## Routers (need sudo unless `--no-apply`)

A router is one domain whose paths lead to apps. See [routers.md](routers.md). Each change is saved and applied in
one step. With `--no-apply` only the file changes; run `ahost router apply NAME` later. If the apply fails, the
previous file is put back.

| Command | What it does |
|---|---|
| `ahost router create NAME DOMAIN [--description T]` | new router; the first apply gets its certificate (DNS must point here) |
| `ahost router add NAME /PATH [--app APP] [--no-strip]` | add a path, pointed at APP or reserved (404) |
| `ahost router assign NAME /PATH [APP] [--strip/--no-strip]` | point a path at APP, or reserve it again when APP is omitted |
| `ahost router drop NAME /PATH` | remove a path |
| `ahost router apply NAME` | write its nginx site (nginx -t, reload) |
| `ahost router remove NAME` | take its site down (file and certificate kept) |

## Migration (legacy services)

| Command | What it does |
|---|---|
| `ahost adopt APP [--yes]` | switch an imported app from its old unit + site to AHost; compares responses before/after and rolls back on any difference |
| `ahost rollback APP` | undo `adopt`: old unit and site back |

See [adopting-existing-services.md](adopting-existing-services.md).

## Jobs

Need `[jobs] enabled = true` and membership of the `ahost` group. `submit`, `cancel` and `retry` also need sudo. See
[jobs.md](jobs.md).

| Command | What it does |
|---|---|
| `ahost job submit NAME [--order ID]` | queue a run of `<apps_dir>/jobs/NAME.toml`, print its id. ID is 32 lowercase hex characters, passed to the container as `ORDER_ID` and never shown: [jobs.md](jobs.md#orders) |
| `ahost job queue` | every run, newest first |
| `ahost job status RUN` | state, machine, GPUs, times, exit code, output folder |
| `ahost job logs RUN [--stderr]` | the last 1 MiB of the latest attempt's output |
| `ahost job cancel RUN [--job NAME]` | stop a waiting or running run; with `--job`, only if it is a run of that job |
| `ahost job retry RUN` | queue a finished run's job again as a new run; refused for a run that had an order |
| `ahost job machines` | machines, and what holds each GPU |
| `ahost job metrics` | anonymous counts from `[jobs] events_file`: most queued, wait and run time, failures, use per card. Needs only that file: [metrics.md](metrics.md) |

## Server

| Command | What it does |
|---|---|
| `ahost ddclient [--apply]` | sync ddclient's host list with app domains, router domains, `dns.static_hosts` and `ui.domain` (credentials untouched) |
| `ahost ui-site` | the dashboard's nginx site + certificate (`ui.domain`) |
| `ahost serve` | run the dashboard API (normally `ahost.service`) |
| `ahost user add\|passwd\|list\|delete NAME` | dashboard accounts; run as the ahost user: `sudo -u ahost ahost user add NAME` |

## `ahost top`

One screen to leave open. It needs no key presses; `q` or Ctrl-C quits. It changes nothing and needs no sudo, only
membership of the `ahost` group, which can read the app manifests and the read-only Nomad token.

| Part | Shows |
|---|---|
| one block per machine | online, OFFLINE or STALE, uptime, and a box for each thing below |
| cpu | history of all threads together, a bar per thread, load average |
| mem | used, available, cache and swap |
| disk | space per file system, read and write rate |
| net | one chart around a middle line: upload rises above it, download hangs below it. Each half has its own colour, rate and peak of the last 5 minutes, and its own scale |
| gpu | per card: use, temperature, power, memory, and `in use` or `free` |
| queue, along the bottom | how many runs are in each state, then running, waiting (highest priority first) and finished runs (newest first). TIME is how long a run has been running or waiting, or how long it took |

- Graphs cover at least the last 5 minutes, more on narrow screens, and move in from the right. The line
  along the bottom is 0%; it is also drawn for the time before `ahost top` started and where a reading is missing.
  Anything above 0% stands above that line. Each half of the net chart scales to its own
  peak, so light traffic shows; the two halves can have different scales.
- With GPUs the cpu box is only as tall as its threads and a readable graph need. Spare rows go to the other boxes.
- STALE means a machine or Nomad stopped answering. The last values stay on screen, dimmed, with the time they were
  read, and `ahost top` keeps trying. OFFLINE means Nomad reports the machine as down.
- Machines sit side by side when each gets at least 60 columns, and are stacked when that shows more. If room is short,
  the bars per thread go first, then disk and net, then the GPU graphs; in the end each machine is one line. About
  200x56 shows everything for two machines with four GPUs.
- Some readings exist only for this machine. Nomad reports no network traffic, disk read and write rates, load average
  or swap, so other machines show `n/a` there. CPU per thread, memory, disk space, uptime and GPUs work everywhere.
- net counts the hardware network cards together, without containers and bridges. disk leaves out network mounts.
- This machine is read from `/proc` and `nvidia-smi`, so it still shows when Nomad is down. The others are read through
  Nomad's server with the read-only token. Set `[jobs] ahost_node` to this machine's Nomad name, or it is listed twice.
- A card is `in use` when an app is pinned to it or running on it, or a job has it. Programs AHost doesn't know about
  show up in its use and memory, not in this word. The queue says which cards a job has, and `ahost job machines` names
  what holds each card.
- GPU numbers of this machine are those of `nvidia-smi`. For other machines Nomad gives no numbers, so cards are
  numbered by model and then UUID, which can differ from `nvidia-smi` there.
- With `[jobs]` off it shows this machine only.
- `--once` prints one frame and exits. `COLUMNS=120 LINES=40 ahost top --once` sets the size when there is no terminal.
- `--interval` takes 0.5 to 60 seconds.
- `--queue-rows N` (2 or more) gives the queue room for N runs. Without it the queue gets 30% of the screen, or less
  when its runs need less and the machines would lose detail. With it the machines get what is left, at least one line each.
- `--color auto|truecolor|256|16|none` picks the palette. Each has its own colours. `auto` follows `TERM`, `COLORTERM` and `NO_COLOR`, and always uses 16 on a Linux console
  (`TERM=linux`), also when you ssh from one.
- All borders are one grey; the heading of a box has its colour. Every graph and bar is one colour. Only a number changes when it is high: yellow from 75% or 70C, red from 90% or
  85C. `--gradient` shades graphs and bars by height instead, in truecolor only; elsewhere it does nothing.
- `--glyphs auto|braille|blocks|console|ascii` picks the characters. `auto` uses `console` when `TERM=linux`, `ascii`
  without UTF-8, otherwise `braille`. `blocks` (▁▂▃▄▅▆▇█) is for terminals whose font has no braille.
- White headings or little squares in the graphs mean the screen is a Linux console but `TERM` says otherwise, for
  example inside tmux. Use `ahost top --color 16 --glyphs console`.

### On a monitor at the server

On a server without a desktop, a systemd unit can take over the first console. Save this as
`/etc/systemd/system/ahost-top.service`:

```ini
[Unit]
Description=AHost on the monitor
After=ahost.service systemd-vconsole-setup.service
Conflicts=getty@tty1.service

[Service]
User=ahost
Group=ahost
NoNewPrivileges=yes
Environment=TERM=linux LANG=C.UTF-8
StandardInput=tty
StandardOutput=tty
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
ExecStartPre=-/usr/bin/setterm --blank 0 --powerdown 0
ExecStart=/usr/local/bin/ahost top
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then `sudo systemctl disable getty@tty1` and `sudo systemctl enable --now ahost-top`. Log in on another console with
Ctrl+Alt+F2. `NoNewPrivileges` keeps the keyboard at the monitor away from sudo. For text you can read from across the
room, pick a large console font, for example Terminus 16x32 with `sudo dpkg-reconfigure console-setup`. The Linux
console fonts have neither braille nor fine blocks, so graphs there are drawn as dots with `.` and `:`, two steps per row, and bars with `=`.

To see the same screen from several places, run it in tmux instead:
`tmux new -s top ahost top --color 16 --glyphs console`, then `tmux attach -t top`. The two options are for the
console, because `TERM` is no longer `linux` inside tmux.

## Exit codes

`0` success. `1` validation or plan errors, or a failed change (the message says what was rolled back). `2` bad
usage or a missing config.
