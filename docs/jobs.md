# Jobs

An app stays up. A job queues, starts a container when a machine has room, runs to the end, keeps its output and frees
the machine. AHost hands jobs to [HashiCorp Nomad](https://developer.hashicorp.com/nomad/docs), which schedules them
over one or more machines. Setting Nomad up: [nomad-setup.md](nomad-setup.md).

## Manifest

One TOML file per job, `<apps_dir>/jobs/<name>.toml`. Submitting it creates a **run** with its own id, for example
`train-20261225-130501` (UTC). The same job can be submitted any number of times.

```toml
name = "train"
image = "pytorch/pytorch:2.5.1-cuda12.4-cudnn9-runtime"
command = "python"
args = ["-c", "import torch; torch.save(torch.ones(1), '/out/result.pt')"]
cores = 4
memory = "8g"
gpus = 1
```

| Field | Default | Meaning |
|---|---|---|
| `name` | required | must match the file name |
| `image` | required | Docker image. A public one, or one the machine can already pull. It runs [as root with limits](#inside-the-container) |
| `description` | `""` | free text |
| `command`, `args` | the image's own | program and argument list. No shell: use `command = "sh"`, `args = ["-c", "..."]` for one |
| `env` | `{}` | environment variables. They are readable by anyone who can read the manifest or Nomad, so no secrets |
| `cores` | `1` | CPU threads (as counted by `nproc`), reserved for this run alone |
| `memory` | `"2g"` | hard limit, with `k`, `m` or `g`. A run that goes over it is killed and fails |
| `gpus` | `0` | number of whole cards, all of one model on one machine |
| `gpu` | none | one exact card, by UUID (`nvidia-smi -L`). Use this or `gpus`, not both |
| `machine` | any | Nomad node name to run on |
| `network` | Docker's default bridge | a Docker network the owner allows: [below](#network) |
| `dns` | Docker's choice | 1 to 3 DNS servers, as IP addresses. Required with `network`: [below](#dns) |
| `priority` | `50` | 1 to 100. Among waiting runs, higher goes first. It never stops a running one |
| `output` | `"/out"` | folder inside the container that is kept |
| `retries` | `0` | how many times Nomad starts a failed run again, up to 10 |

Unknown fields are errors. The file must be a regular file, not a link, of at most 64 KB. Files starting with `_` or `.` are ignored. Editing a manifest affects later submits only.

## Commands

| Command | What it does |
|---|---|
| `ahost job submit NAME [--order ID]` | queue a run and print its id. `--order`: [below](#orders) |
| `ahost job queue` | every run, newest first |
| `ahost job status RUN` | state, machine, GPUs, times, exit code, output folder |
| `ahost job logs RUN [--stderr]` | the last 1 MiB of output from the latest attempt |
| `ahost job cancel RUN [--job NAME]` | stop a waiting or running run. With `--job`, refuse unless it is a run of that job |
| `ahost job retry RUN` | submit the current manifest again as a new run; only for a finished run without an order |
| `ahost job machines` | every machine: online, cores, memory, and what holds each GPU |
| `ahost job metrics` | counts over time from a file of events: [metrics.md](metrics.md) |

All take `--json` and `--config`. `submit`, `cancel` and `retry` go through `sudo ahost-helper`, which asks for your
password and always uses `/etc/ahost/ahost.toml`. To allow just these three without a password, see
[security.md](security.md#submitting-from-a-shell). The rest need no sudo, only membership of the `ahost` group to read
the read-only Nomad token.

`ahost top` shows the machines and the queue on one screen that refreshes itself: [cli.md](cli.md#ahost-top).

## Orders

A program that queues jobs for other people needs to tell each run what to work on. `ahost job submit NAME --order ID`
passes one value to the container, as the environment variable `ORDER_ID`. It is meant to be a one-time ticket that the
job trades for its input, for example with the web app that took the order.

- It must be exactly 32 lowercase hex characters. Anything else is refused and nothing is queued.
- It is the only thing the caller can add. Image, command, cores, cards, machine and the rest come from the manifest.
- If the manifest's `env` already sets `ORDER_ID`, a submit with an order fails. Without one, the manifest's value is used.
- AHost never shows it: not in `submit`, `status`, `queue`, `logs`, the dashboard, error messages or the helper's
  journal lines. If the job prints it, `logs` shows `<order>` instead. It isn't secret from everyone, though: see
  [who can read an order](security.md#who-can-read-an-order).
- `ahost job retry` refuses a run that had an order, since the ticket is used up. Submit again with a new one.
- When Nomad starts the same run again, because of `retries` or a lost machine, the container gets the same `ORDER_ID`.
  Whoever checks the tickets has to expect that.

To let a service account submit and cancel only certain jobs, see
[security.md](security.md#an-account-that-may-run-only-certain-jobs).

## Inside the container

Every job runs as uid 0, whatever user the image names, but it can't switch to another user or gain privileges: the
`setuid`, `setgid` and `mknod` capabilities are dropped and `no-new-privileges` is on. The
[reason](security.md#containers-and-the-host) is the safety of the host. In practice:

- `su`, `sudo`, `gosu` and services that drop to their own user fail. Run the program directly.
- `apt-get` needs `-o APT::Sandbox::User=root`. Better, build an image with what the job needs.

## Network

Without `network`, a job runs on Docker's default bridge, next to every other container that didn't ask for a network. To
firewall some jobs without touching the rest, create a network for them, allow it in `/etc/ahost/ahost.toml`, and name it in
the manifest:

```bash
docker network create --subnet 198.51.100.0/24 --opt com.docker.network.bridge.name=br-jobs jobs-out
```

```toml
[jobs]
networks = ["jobs-out"]
```

```toml
network = "jobs-out"
dns = ["192.0.2.1"]
```

Then write firewall rules for the interface `br-jobs`, in two places. `DOCKER-USER` sees traffic to other machines, `INPUT`
sees traffic to this machine itself:

```bash
iptables -I DOCKER-USER -i br-jobs -j DROP
iptables -I INPUT -i br-jobs -j DROP
```

These drop everything the job sends off its network. Put an `ACCEPT` before them for each address and port the job needs.
If the network has IPv6, add the same rules with `ip6tables`. Save them the way your system does, or a reboot loses them. The subnet here is an example; pick a free private one.

- `networks` is empty by default, so no job can name a network until the owner lists it. The root helper checks the list at
  every submit and retry, and refuses with a message that names the network. Runs already queued keep theirs.
- The name is a lowercase letter, then up to 30 lowercase letters, digits and `-`. `host`, `none`, `bridge` and `default`
  are refused, and so is `container:<id>`.
- AHost doesn't create the network or check that it exists. It must exist on every machine that may run the job, with the
  same firewall rules, or the manifest must name a `machine`. If it is missing, the container can't start and the run fails.
- Only the manifest sets it. Neither the dashboard nor `ahost job submit` can pass one.
- Give such jobs a network of their own. Containers on one network reach each other on every port, and by name. See
  [what listing one opens up](security.md#what-a-compromised-dashboard-can-still-do).

### DNS

**A Docker network without `dns` leaks, whatever the firewall on it says.** On such a network Docker answers lookups itself
and passes the ones it can't answer to the host's DNS servers. It does that from the host, not from the container, so
the packets never cross `br-jobs`. A job can then send data out as `<data>.attacker.example`.
AHost therefore refuses a manifest that has `network` but no `dns`.

With `dns`, Docker sends the lookups from the container's side, to those servers only. They meet the firewall like any other
packet.

| You want | `dns` | Firewall |
|---|---|---|
| no DNS at all | an address that answers nothing, such as `192.0.2.1`, which is reserved for documentation | drop port 53, UDP and TCP, or everything as above. The address alone isn't enough: a program can ask any server it can reach |
| normal lookups | a server the job may use | allow port 53 to that address only. Data can leave through it in lookups, unless that server refuses to forward |

- Only plain IPv4 and IPv6 addresses. Loopback, link-local, multicast and unspecified addresses are refused, and so are IPv4
  addresses written as IPv6. A loopback address would mean the container itself.
- Names of other containers on the same network still resolve. Docker answers those itself.
- `dns` works without `network` too. A job on the default bridge that sets neither gets Docker's default, as before.
- Only the manifest sets it, like `network`.

## Dashboard

- **Machines**: live charts per machine (CPU, memory, network, disk), for each GPU its load and the app or run that
  holds it, or "Free for jobs", and the queue. It has a full screen view for a wall monitor: [ui.md](ui.md#live-machines).
- **Queue**: submit a job, filter runs by state, open one for its details and logs, cancel or retry it. A manifest that
  can't be loaded is shown with its error.
- **Metrics**: which jobs are queued most, wait and run time, failures, and use per card: [metrics.md](metrics.md).

## Run states

| State | Meaning |
|---|---|
| waiting | no machine has the cores, memory or cards free yet, or a retry is about to start |
| running | placed on a machine. This includes the time spent pulling the image |
| done | exited with 0 |
| failed | exited with another code, or could not start, and has no retries left |
| cancelled | stopped by someone |

A run that asks for more than any machine can ever give stays waiting. Compare it with `ahost job machines`, and
remember that part of each machine is reserved (`client.reserved` in the Nomad config) and isn't subtracted there.

If a machine disappears while running a job, Nomad starts that run again elsewhere, whatever `retries` says. Make jobs
safe to start twice.

A finished run stays listed for 7 days. Its logs live on the machine that ran it and go earlier if that disk passes 80%
full, so write anything worth keeping to `output`.

## Output folder

Each run gets `<output_root>/<run id>` (default `/srv/ahost-jobs/<run id>`) on the AHost machine, mounted at `output`.
Other machines write to the same place over NFS. AHost never deletes these folders, not even when the run drops off the
list.

Members of the `ahost` group can read the results, as long as the job doesn't create files with a private mode such as
`0600`. Files belong to root, or to `nobody` when they came from another machine, so removing them takes sudo.

Retries of one run share its folder and see what the failed attempt left. AHost creates the folder at submit, writable
for any user. `output_root` itself is closed to everyone outside the `ahost` group, and only root can add folders to it.
It must be mounted `nosuid,nodev` ([setup](nomad-setup.md#4-output-folder)). Otherwise, or if the folder can't be
created, submit fails and nothing is queued.

## Who gets a GPU

A card is used by one holder at a time: an AHost app or one run.

At submit, AHost works out which cards jobs may use. A card is **held** when

- an app manifest pins it with `gpus = [...]`, whether or not the app is running, or
- an AHost app, or a unit listed under `[observe] units`, is using it at that moment on the AHost machine. An app
  without `gpus` can touch any card, so pins alone would miss it.

The run is then limited to the healthy cards left, and Nomad gives each card to one run at a time. If no machine could
satisfy the request, submit fails and says so. If the cards are only busy with other runs, the run waits. A GPU submit is
also refused while any app manifest is broken, because AHost can't tell what that app pins.

**The list of allowed cards is fixed at submit.** AHost doesn't revisit it:

| What happens | Effect | What to do |
|---|---|---|
| an app is pinned to a card, or starts using it, while a run is **waiting** | the run may still be placed on that card and share it with the app | cancel the run and retry it; retry works the list out again |
| the same while a run is **running** on that card | the run keeps the card, and both use it until the run ends. Either can run out of GPU memory | before applying the app, check `ahost job machines`, then wait for the run or cancel it |
| a card is released by an app while a run is waiting | the run doesn't use it | cancel and retry |

So pin every app that needs a GPU. Without a pin, a card looks free whenever its app happens to be stopped.

AHost sees processes only on its own machine. If something outside Nomad uses a card on another machine, exclude that
card there with `ignored_gpu_ids` ([nomad-setup.md](nomad-setup.md#5-describe-each-machine)).

Nothing watches GPU memory: a card is given out whole.
