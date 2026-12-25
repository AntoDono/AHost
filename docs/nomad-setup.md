# Setting up Nomad for jobs

This adds the job queue of [jobs.md](jobs.md) to an AHost server. Apps are untouched. AHost talks to an unmodified
Nomad over its HTTP API.

One machine, the **server**, runs AHost and Nomad (scheduler and worker in one agent) and stores job output. Any number
of **workers** run only the Nomad client. A single machine works too: skip the worker, NFS and firewall steps, and
set `rpc` to `127.0.0.1`.

The examples use `192.0.2.10` for the server, `192.0.2.11` for a worker and `eth0` for the network card. Give the
machines fixed addresses (a DHCP reservation is enough), since the configs name them.

| File in `deploy/nomad/` | Goes to | On |
|---|---|---|
| `nomad.hcl` | `/etc/nomad.d/nomad.hcl` | all |
| `server.hcl` | `/etc/nomad.d/server.hcl` | server |
| `local-server.example.hcl` | `/etc/nomad.d/local.hcl`, edited | server |
| `local-client.example.hcl` | `/etc/nomad.d/local.hcl`, edited | workers |
| `nomad.service.conf` | `/etc/systemd/system/nomad.service.d/ahost.conf` | all |
| `firewall.nft` | `/etc/ahost/nomad-firewall.nft`, edited | server |
| `ahost-nomad-firewall.service` | `/etc/systemd/system/` | server |
| `ahost-policy.hcl` | loaded into Nomad once | server |

Nomad merges every `.hcl` file in `/etc/nomad.d`, so keep other files, the policy included, out of that directory.

## What this trusts

- **AHost's Nomad token is root.** AHost mounts only a run's output folder, but that needs `volumes.enabled`, and with it
  a job sent straight to Nomad can mount any host path as root. Whoever can read the token has root on every machine in
  the cluster: the dashboard's user and everyone in the `ahost` group. See [security.md](security.md#jobs).
- **The `docker` group is root** too. Nomad runs as root and doesn't need anyone in it. Add a user only for
  convenience.
- **Worker traffic isn't encrypted.** Nomad warns that mTLS is off. This setup relies on a trusted home network and a
  firewall that lets only the workers in. Set up
  [mTLS](https://developer.hashicorp.com/nomad/docs/secure/traffic/tls) before using any other network.

## 1. Docker and NVIDIA on every machine

1. Install [Docker Engine](https://docs.docker.com/engine/install/ubuntu/) from Docker's apt repository.
2. On GPU machines, install the NVIDIA driver and the
   [container toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html).
3. If `docker info` doesn't list an `nvidia` runtime, run `nvidia-ctk runtime configure --runtime=docker` and restart
   Docker. The restart stops running containers. Don't make `nvidia` the default runtime: a container that asked for no
   GPU could then see all of them.

Check: `docker run --rm --runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=all ubuntu:22.04 nvidia-smi` lists the cards.

## 2. Nomad on every machine

Add [HashiCorp's apt repository](https://developer.hashicorp.com/nomad/docs/deploy). Before installing, compare the
key's fingerprint with the one on HashiCorp's [trust page](https://www.hashicorp.com/en/trust/security); it was
[rotated in September 2026](https://discuss.hashicorp.com/t/77734). Install `nomad`, plus `nomad-device-nvidia` on GPU
machines, and hold both so that upgrades happen on purpose. Workers must not be newer than the server.

The device plugin has to be in Nomad's plugin directory:

```bash
sudo install -d -m 0755 /opt/nomad/plugins
sudo ln -sfn /usr/bin/nomad-device-nvidia /opt/nomad/plugins/nomad-device-nvidia
```

The package doesn't start Nomad. Leave it stopped until step 5: its stock config listens on every interface without
access control.

## 3. Firewall on the server

Put the workers' addresses in `firewall.nft`, install it with its unit, then
`systemctl enable --now ahost-nomad-firewall`. It has its own nftables table and touches no other rule. Do this before
installing NFS.

| Port | Use | Open to |
|---|---|---|
| 4646 | Nomad HTTP API and web UI | the server itself (bound to `127.0.0.1`) |
| 4647 | Nomad RPC, how workers connect | the workers |
| 4648 | gossip between Nomad servers | the server itself (bound to `127.0.0.1`); there is only one |
| 2049 | NFS | the workers |

Workers need no open port: they connect out, and the server fetches logs over that connection. If you use ufw, also allow
4647 and 2049 from the workers there, because a packet has to pass both.

For Nomad's web UI, tunnel: `ssh -L 4646:127.0.0.1:4646 <server>`.

## 4. Shared output folder

On the server:

```bash
sudo install -d -o root -g ahost -m 2770 /srv/ahost-jobs
```

The setgid bit gives everything below it to the group `ahost`, so its members can read results.

With workers, export it to them over NFS version 4 only (`vers3=n` under `[nfsd]` in `/etc/nfs.conf.d/ahost.conf`, and
`rpcbind` masked). In `/etc/exports.d/ahost-jobs.exports`, with the number from `getent group ahost`:

```
/srv/ahost-jobs 192.0.2.11(rw,sync,no_subtree_check,all_squash,anonuid=65534,anongid=<gid of ahost>)
```

Docker creates each run's folder as root. NFS's default maps root to a user that may not write there, and
`no_root_squash` would let a worker's root plant setuid programs on the server. `all_squash` turns every writer into
`nobody` in group `ahost`, so any image can write and the group can read. The cost: `chown` inside a job's output fails
on workers. The export limits a well-behaved worker; one with a hostile root could guess file handles outside the folder
and read world-readable files. Put the folder on its own filesystem if that matters.

On each worker, install `nfs-common`, create the mount point and make it immutable, then add to `/etc/fstab`:

```
192.0.2.10:/srv/ahost-jobs /srv/ahost-jobs nfs4 rw,hard,nosuid,nodev,_netdev,nofail,x-systemd.automount,x-systemd.mount-timeout=30 0 0
```

The automount connects on first use and tries again later if the server was down at boot. The immutable directory
(`chattr +i`) makes a run fail if the share is missing, instead of filling the worker's disk with output nobody finds.

## 5. Describe each machine

Install the shared files and write `/etc/nomad.d/local.hcl`:

- `name`: how the machine appears in AHost, and what a manifest's `machine` refers to.
- `reserved`: what Nomad must leave alone. **Nomad doesn't see AHost apps**, so without this it would promise the same
  memory twice. Set `memory` (MB) above the peak the apps and the system have used, not today's usage; `atop` or `sar`
  history shows it. Set `cores` to thread numbers, taking both threads of a core
  (`/sys/devices/system/cpu/cpu0/topology/thread_siblings_list`). Apps aren't confined to those threads, but jobs never
  get them.
- `ignored_gpu_ids`: full UUIDs of cards that Nomad must never see. On a worker, list any card that something outside
  Nomad uses, because AHost can't detect that. On the server, app pins do this job, and an ignored card disappears from
  the Machines page.
- Without an NVIDIA card, drop the `nomad-device-nvidia` block.

```bash
sudo nomad config validate /etc/nomad.d
sudo systemctl daemon-reload
sudo systemctl enable --now nomad
```

Start the server first. Finished runs are kept 7 days (`job_gc_threshold` and `batch_eval_gc_threshold`). Unused images
are kept for a day (`image_delay`), and a pull may take up to an hour.

## 6. Access tokens

ACLs are on, so nothing works without a token. As root on the server, without printing either token:

```bash
sudo sh -c 'umask 077; [ -s /root/nomad-management.token ] || nomad acl bootstrap -t "{{ .SecretID }}" > /root/nomad-management.token'
sudo sh -c 'export NOMAD_TOKEN=$(cat /root/nomad-management.token)
nomad acl policy apply -description "AHost job queue" ahost deploy/nomad/ahost-policy.hcl
install -o root -g ahost -m 0640 /dev/null /etc/ahost/nomad.token
nomad acl token create -name ahost -policy ahost -t "{{ .SecretID }}" > /etc/ahost/nomad.token'
```

Bootstrapping works once. The management token can do everything; keep it root-only. AHost's own token may list, read,
submit and stop jobs, read their logs and list machines, and nothing else in Nomad. It is readable by the group because
both the dashboard (user `ahost`) and the CLI (your user, in group `ahost`) need it.

Check: `NOMAD_TOKEN=$(cat /etc/ahost/nomad.token) nomad node status` lists the machines as `ready`.

## 7. Turn jobs on in AHost

Upgrade AHost first: a version without jobs refuses to start with this section. Then add to `/etc/ahost/ahost.toml`:

```toml
[jobs]
enabled = true
ahost_node = "server"
```

`ahost_node` is the server's Nomad `name`; it marks that machine in the dashboard. The other settings have working
defaults: `nomad_addr` (`http://127.0.0.1:4646`), `token_file` (`/etc/ahost/nomad.token`), `datacenter` (`home`) and
`output_root` (`/srv/ahost-jobs`). Restart `ahost.service`, then run `ahost job machines`.

Before the first GPU job, [pin the apps that use a GPU](jobs.md#who-gets-a-gpu).

## Undo

Set `enabled = false` and restart `ahost.service`. On each machine, `systemctl disable --now nomad`. Stopping Nomad leaves
running containers alive, so cancel the runs first. Then remove the fstab line, the export and the firewall unit.
Results stay in `/srv/ahost-jobs`.

## Licence

Nomad 1.7 and later is under the [Business Source License](https://github.com/hashicorp/nomad/blob/main/LICENSE), not an
open source licence. It allows production use unless you offer Nomad to third parties in competition with the vendor's
paid versions, and says that internal use is not competitive. AHost doesn't include or redistribute Nomad.
