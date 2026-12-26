from __future__ import annotations

import asyncio
import json
import math
import os
import random
import sys
import tempfile
import time
from pathlib import Path

import job_events
import uvicorn
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute

os.environ.setdefault("AHOST_UI_DIST", str(Path(__file__).resolve().parent.parent / "ui/.output/public"))

from ahost.api import app as api_app
from ahost.api import auth, status, system
from ahost.config import Config

NOW = time.time()
GPUS = [
    {
        "index": 0,
        "uuid": "GPU-demo-0",
        "name": "RTX 4090",
        "bus": "0000:01:00.0",
        "minor": 0,
        "total_mib": 24564,
        "used_mib": 17820,
        "util": 71,
        "temp": 64,
        "users": [{"name": "chat-ui", "mib": 15300}, {"name": "embedder", "mib": 2520}],
    },
    {
        "index": 1,
        "uuid": "GPU-demo-1",
        "name": "RTX 4090",
        "bus": "0000:21:00.0",
        "minor": 1,
        "total_mib": 24564,
        "used_mib": 9410,
        "util": 38,
        "temp": 55,
        "users": [{"name": "whisper", "mib": 6100}, {"name": "image-gen", "mib": 3310}],
    },
    {
        "index": 2,
        "uuid": "GPU-demo-2",
        "name": "RTX 3090",
        "bus": "0000:41:00.0",
        "minor": 2,
        "total_mib": 24576,
        "used_mib": 11980,
        "util": 12,
        "temp": 47,
        "users": [{"name": "ollama", "mib": 9900}, {"name": "whisper", "mib": 2080}],
    },
]


def _proc(
    unit,
    port,
    cmd,
    runtime="venv",
    mem=0,
    up=0,
    restarts=0,
    health=(True, 200, 6),
    active="active",
    sub="running",
):
    ok, code, ms = health
    return {
        "id": "main",
        "unit": unit,
        "port": port,
        "command": cmd,
        "runtime": runtime,
        "active": active,
        "sub": sub,
        "boot": "enabled" if active != "inactive" else "disabled",
        "restarts": restarts,
        "pid": 4242 if active == "active" else 0,
        "memory": mem * 2**20 if active == "active" else None,
        "since": time.strftime("%a %Y-%m-%d %H:%M:%S", time.localtime(NOW - up)) if up else None,
        "health": {"ok": ok, "status": code, "ms": ms, "path": "/healthz"} if active == "active" else None,
    }


def _app(name, desc, domains, proc, state="running", gpus=(), user="deploy"):
    return {
        "name": name,
        "description": desc,
        "domains": list(domains),
        "state": state,
        "user": user,
        "workdir": f"/home/deploy/projects/{name}",
        "processes": [proc],
        "gpus": list(gpus),
        "sandbox": "standard" if name in ("api", "shop-api") else "none",
        "legacy": None,
        "multi": False,
        "mounts": [],
    }


APPS = [
    _app(
        "api",
        "Public REST API",
        ["api.example.com"],
        _proc(
            "ahost@api.service",
            10003,
            "uvicorn main:app --host 127.0.0.1 --port $PORT",
            mem=212,
            up=86400 * 6,
        ),
    ),
    _app(
        "chat-ui",
        "LLM chat with streaming",
        ["chat.example.com"],
        _proc(
            "ahost@chat-ui.service",
            10007,
            "python -m server --port $PORT",
            mem=3900,
            up=3600 * 20,
            health=(True, 200, 11),
        ),
        gpus=[0],
    ),
    _app(
        "whisper",
        "Speech-to-text",
        ["asr.example.com"],
        _proc(
            "ahost@whisper.service",
            10012,
            "uv run whisper-server --port $PORT",
            runtime="uv",
            mem=2100,
            up=3600 * 50,
        ),
        gpus=[1, 2],
    ),
    _app(
        "embedder",
        "Text embeddings (internal)",
        [],
        _proc("ahost@embedder.service", 10014, "python serve.py --port $PORT", mem=1400, up=86400 * 2),
    ),
    _app(
        "image-gen",
        "Diffusion API",
        ["img.example.com"],
        _proc(
            "ahost@image-gen.service",
            10015,
            "python app.py --port $PORT",
            mem=5200,
            up=900,
            restarts=2,
            health=(False, 502, 30),
        ),
        state="unhealthy",
        gpus=[1],
    ),
    _app(
        "shop-api",
        "Store backend",
        ["shop.example.com", "api.shop.example"],
        _proc(
            "ahost@shop-api.service",
            10001,
            "gunicorn shop.wsgi --bind 127.0.0.1:$PORT --workers 4",
            mem=380,
            up=86400 * 12,
        ),
    ),
    _app(
        "discord-bot",
        "Community bot",
        [],
        _proc("ahost@discord-bot.service", None, "python bot.py", mem=64, up=86400 * 3, health=(True, 0, 0)),
    ),
    _app(
        "scraper",
        "Nightly price scraper",
        ["scrape.example.com"],
        _proc(
            "ahost@scraper.service",
            10020,
            "node index.js",
            runtime="node",
            active="failed",
            sub="failed",
            restarts=5,
        ),
        state="failed",
    ),
    _app(
        "old-blog",
        "Archived blog",
        ["blog.example.com"],
        _proc(
            "ahost@old-blog.service",
            10002,
            "gunicorn blog.wsgi --bind 127.0.0.1:$PORT",
            active="inactive",
            sub="dead",
        ),
        state="stopped",
    ),
]
for a in APPS:
    if a["name"] == "discord-bot":
        a["processes"][0]["health"] = None

OBSERVED = [
    {"unit": u, "active": "active", "sub": "running", "memory": m * 2**20, "since": None}
    for u, m in (
        ("postgresql.service", 310),
        ("redis-server.service", 12),
        ("ollama.service", 10400),
        ("nginx.service", 48),
    )
]


def _iso(offset: float | None) -> str | None:
    return None if offset is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - offset))


MACHINES = [
    {
        "name": "gpu-box",
        "address": "192.0.2.10",
        "online": True,
        "eligible": True,
        "ahost": True,
        "cores": 24,
        "memory_mb": 131072,
        "gpus": [
            {
                "uuid": "GPU-demo-0",
                "name": "RTX 4090",
                "healthy": True,
                "holder": {"kind": "app", "name": "chat-ui"},
            },
            {
                "uuid": "GPU-demo-1",
                "name": "RTX 4090",
                "healthy": True,
                "holder": {"kind": "app", "name": "whisper"},
            },
            {"uuid": "GPU-demo-2", "name": "RTX 3090", "healthy": True, "holder": None},
        ],
    },
    {
        "name": "tower",
        "address": "192.0.2.20",
        "online": True,
        "eligible": True,
        "ahost": False,
        "cores": 16,
        "memory_mb": 65536,
        "gpus": [
            {
                "uuid": "GPU-demo-t0",
                "name": "RTX 3090",
                "healthy": True,
                "holder": {"kind": "job", "name": "train-lora-20261225-101500"},
            },
            {
                "uuid": "GPU-demo-t1",
                "name": "RTX 3090",
                "healthy": True,
                "holder": {"kind": "job", "name": "transcribe-20261225-112000"},
            },
        ],
    },
    {
        "name": "spare",
        "address": "192.0.2.30",
        "online": False,
        "eligible": False,
        "ahost": False,
        "cores": 8,
        "memory_mb": 32768,
        "gpus": [{"uuid": "GPU-demo-s0", "name": "RTX 3060", "healthy": False, "holder": None}],
    },
]

SPECS = ["train-lora", "transcribe", "render-thumbs", "embed-corpus", "nightly-eval"]


def _run(rid, job, state, prio, machine, gpus, sub, start=None, end=None, code=None):
    return {
        "id": rid,
        "job": job,
        "state": state,
        "priority": prio,
        "machine": machine,
        "gpus": gpus,
        "submitted": _iso(sub),
        "started": _iso(start),
        "finished": _iso(end),
        "exit_code": code,
        "output_dir": f"/srv/ahost-jobs/{rid}",
    }


RUNS = [
    _run("train-lora-20261225-101500", "train-lora", "running", 70, "tower", ["GPU-demo-t0"], 5400, 5380),
    _run("transcribe-20261225-112000", "transcribe", "running", 50, "tower", ["GPU-demo-t1"], 1500, 1460),
    _run("embed-corpus-20261225-113100", "embed-corpus", "waiting", 40, None, [], 840),
    _run("render-thumbs-20261225-113400", "render-thumbs", "waiting", 20, None, [], 660),
    _run(
        "nightly-eval-20261225-040000",
        "nightly-eval",
        "done",
        50,
        "gpu-box",
        ["GPU-demo-2"],
        27000,
        26990,
        24310,
        0,
    ),
    _run("render-thumbs-20261225-090000", "render-thumbs", "done", 20, "tower", [], 10200, 10180, 9620, 0),
    _run(
        "train-lora-20261225-073000",
        "train-lora",
        "failed",
        70,
        "tower",
        ["GPU-demo-t0"],
        14400,
        14380,
        13900,
        1,
    ),
    _run(
        "transcribe-20261224-220000",
        "transcribe",
        "cancelled",
        50,
        "tower",
        ["GPU-demo-t1"],
        48600,
        48500,
        47000,
    ),
]

JOB_LOGS = {
    "stdout": "\n".join(
        [
            "loading base model weights (bf16)",
            "dataset: 12,480 pairs, 3 epochs, batch 8",
            *[
                f"epoch {1 + i // 6} step {(i % 6 + 1) * 260:>5}  "
                f"loss {2.41 - i * 0.09:.3f}  lr 2.0e-4  41.7 samples/s"
                for i in range(14)
            ],
            "saved checkpoint /out/checkpoint-3640",
        ]
    ),
    "stderr": "\n".join(
        [
            "WARNING: torch.compile disabled for this GPU, running eager",
            "WARNING: tokenizer has no pad token, using eos",
        ]
    ),
}


ROUTERS = {
    "apps": {
        "name": "apps",
        "domain": "apps.example.com",
        "description": "Internal tools",
        "index": "/chat",
        "entries": [
            {"path": "/chat", "app": "chat-ui"},
            {"path": "/asr", "app": "whisper"},
            {"path": "/embed", "app": "embedder"},
            {"path": "/grafana", "app": "api", "strip": False},
            {"path": "/notes"},
            {"path": "/wiki"},
        ],
    },
    "lab": {
        "name": "lab",
        "domain": "lab.example.com",
        "description": "Experiments",
        "entries": [
            {"path": "/img", "app": "image-gen"},
            {"path": "/scrape", "app": "scraper"},
            {"path": "/playground"},
        ],
    },
}


def _mounts():
    out: dict[str, list[str]] = {}
    for r in ROUTERS.values():
        for e in r["entries"]:
            if e.get("app"):
                out.setdefault(e["app"], []).append(f"{r['domain']}{e['path']}")
    return out


def fake_routers(cfg):
    from ahost import render
    from ahost.models import App, Router

    apps = {
        a["name"]: App.model_validate(
            {
                "name": a["name"],
                "workdir": a["workdir"],
                "command": "run",
                "port": a["processes"][0]["port"] or "auto",
            }
        )
        for a in APPS
    }
    ports = {a["name"]: {"main": a["processes"][0]["port"]} for a in APPS if a["processes"][0]["port"]}
    out = []
    for raw in ROUTERS.values():
        r = Router.model_validate(raw)
        site, warnings = render.render_router(
            r,
            apps,
            ports,
            cfg,
            render.Facts(
                certs_present={x.cert_name for x in map(Router.model_validate, ROUTERS.values())},
                manifest_path=f"/home/deploy/apps/routers/{r.name}.toml",
            ),
        )
        out.append(
            {
                **r.model_dump(),
                "cert_name": r.cert_name,
                "url": f"https://{r.domain}",
                "live": True,
                "pending": False,
                "errors": [],
                "warnings": warnings,
                "config": site.content,
            }
        )
    return {"routers": out, "invalid": {}, "apps": sorted(a["name"] for a in APPS)}


def fake_overview(cfg):
    m = _mounts()
    for a in APPS:
        a["mounts"] = m.get(a["name"], [])
    return {
        "apps": APPS,
        "invalid": {},
        "observed": OBSERVED,
        "gpus": GPUS,
        "ui_domain": "host.example.com",
        "time": int(time.time()),
        "system": {
            "hostname": "gpu-box",
            "load": [3.42, 3.1, 2.87],
            "cpus": 24,
            "mem_total": 128 * 2**30,
            "mem_available": 71 * 2**30,
            "disk_total": 4 * 2**40,
            "disk_used": int(1.6 * 2**40),
            "uptime_s": 86400 * 41,
        },
    }


def fake_system(extra):
    t = time.time()
    cpus = []
    for i in range(24):
        base = [8, 64, 22, 91, 15, 4, 37, 12, 70, 5, 18, 44][i % 12]
        pct = max(0.0, min(100.0, base + 6 * math.sin(t / 3 + i)))
        cpus.append({"id": i, "core": i % 12, "package": 0, "pct": round(pct, 1)})
    return {
        "model": "AMD Ryzen Threadripper 7960X 24-Cores",
        "cpus": cpus,
        "cores": 12,
        "load": [3.42, 3.1, 2.87],
        "mem_total": 128 * 2**30,
        "mem_available": 71 * 2**30,
        "swap_total": 16 * 2**30,
        "swap_free": 15 * 2**30,
        "disk_total": 4 * 2**40,
        "disk_used": int(1.6 * 2**40),
        "uptime_s": 86400 * 41,
        "gpus": GPUS,
    }


def fake_procs(cpu, _unit_to_app, limit=40):
    rows = [
        ("python", "python -m server --port 10007", "chat-ui", 63.2, 3900),
        ("uvicorn", "uvicorn main:app --port 10003", "api", 11.4, 212),
        ("postgres", "postgres: 14/main: writer", None, 4.1, 96),
        ("node", "node index.js", None, 1.2, 140),
        ("nginx", "nginx: worker process", None, 0.8, 12),
    ]
    random.seed(cpu)
    random.shuffle(rows)
    out = []
    for i, (name, cmd, app, pct, mem) in enumerate(rows[: 3 + cpu % 3]):
        out.append(
            {
                "pid": 1000 + cpu * 37 + i,
                "name": name,
                "cmd": cmd,
                "user": {"postgres": "postgres", "nginx": "www-data"}.get(name, "deploy"),
                "pct": round(pct * (0.5 + (cpu % 5) / 5), 1),
                "rss": mem * 2**20,
                "unit": f"ahost@{app}.service" if app else f"{name}.service",
                "app": app,
            }
        )
    return out


def fake_ports(cfg):
    assigned = [
        {
            "port": p["port"],
            "app": a["name"],
            "process": "main",
            "pinned": False,
            "listening": a["state"] != "stopped",
        }
        for a in APPS
        for p in a["processes"]
        if p["port"]
    ]
    other = [
        {"port": p, "who": w, "in_range": False, "reserved": p in (22, 80, 443)}
        for p, w in (
            (22, "sshd"),
            (80, "nginx"),
            (443, "nginx"),
            (5432, "postgres"),
            (6379, "redis-server"),
            (11434, "ollama"),
        )
    ]
    return {"range": [10000, 10999], "reserved": [22, 80, 443], "assigned": assigned, "other": other}


LOG = [
    (6, "Started AHost chat-ui: LLM chat with streaming."),
    (6, "INFO:     Loading model weights (bf16) onto cuda:0"),
    (6, "INFO:     Model ready in 41.2s (15.3 GiB VRAM)"),
    (6, "INFO:     Uvicorn running on http://127.0.0.1:10007"),
    (6, 'INFO:     127.0.0.1 - "POST /v1/chat/completions HTTP/1.1" 200 (stream, 812 tokens, 38.4 tok/s)'),
    (6, 'INFO:     127.0.0.1 - "GET /healthz HTTP/1.1" 200'),
    (4, "WARNING:  Request queue at 6/8, consider a second worker"),
    (6, 'INFO:     127.0.0.1 - "POST /v1/chat/completions HTTP/1.1" 200 (stream, 244 tokens, 41.0 tok/s)'),
    (3, "ERROR:    client disconnected mid-stream (req 7f3a); generation cancelled"),
    (6, 'INFO:     127.0.0.1 - "POST /v1/chat/completions HTTP/1.1" 200 (stream, 1290 tokens, 39.2 tok/s)'),
]


def main() -> None:
    state = Path(tempfile.mkdtemp(prefix="ahost-demo-"))
    (state / "apps").mkdir()
    job_events.write(state / "job-events.jsonl")
    cfg = Config.model_validate(
        {
            "paths": {
                "apps_dir": str(state / "apps"),
                "state_dir": str(state),
                "allowed_roots": [str(state)],
            },
            "ui": {"domain": "host.example.com"},
            "jobs": {"events_file": str(state / "job-events.jsonl")},
        }
    )
    store = auth.Store(cfg)
    store.add_user("demo", "demo-password-123")
    status.overview = fake_overview
    status.ports_view = fake_ports
    status.gpus_with_users = lambda _u: GPUS
    system.system = fake_system
    system.procs_on_cpu = fake_procs
    app = api_app.create_app(cfg, store)

    async def logs(
        name: str, source: str = "app", lines: int = 300, process: str | None = None, since: str | None = None
    ):
        t0 = int((NOW - 600) * 1000)
        if source == "access":
            return {
                "lines": [
                    {
                        "msg": f"203.0.113.{i} - - [30/Sep/2026:14:{10 + i}:02 +0000] "
                        f'"GET /api/v1/items?page={i} HTTP/2.0" 200 {812 + i * 37} "-" "Mozilla/5.0"'
                    }
                    for i in range(12)
                ]
            }
        if source == "error":
            return {"lines": []}
        return {
            "lines": [
                {"ts": t0 + i * 41000, "unit": f"ahost@{name}.service", "pri": p, "msg": m}
                for i, (p, m) in enumerate(LOG)
            ]
        }

    async def stream(name: str):
        async def gen():
            yield ": connected\n\n"
            while True:
                await asyncio.sleep(3)
                line = {
                    "ts": int(time.time() * 1000),
                    "unit": f"ahost@{name}.service",
                    "pri": 6,
                    "msg": f'INFO:     127.0.0.1 - "POST /v1/chat/completions HTTP/1.1" 200 '
                    f"(stream, {random.randint(90, 1400)} tokens)",
                }
                yield f"data: {json.dumps(line)}\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    async def manifest(name: str):
        a = next(x for x in APPS if x["name"] == name)
        p = a["processes"][0]
        return {
            "toml": f'name = "{name}"\ndescription = "{a["description"]}"\nworkdir = "{a["workdir"]}"\n'
            f'domains = {json.dumps(a["domains"])}\ncommand = "{p["command"]}"\n'
            'runtime = { venv = ".venv" }\n'
            f'port = "auto"\n'
        }

    async def preview(body: dict):
        return {
            "ok": True,
            "errors": [],
            "warnings": [],
            "ports": {"main": 10021},
            "steps": [
                "reserve port 10021 for main",
                "write unit override(s), env file(s), run script(s); systemctl daemon-reload",
                "enable --now ahost@notes.service",
                "issue certificate 'notes' for notes.example.com (certbot webroot; DNS must point here)",
                "write ahost.d/notes.conf; nginx -t; reload",
            ],
            "text": "",
            "toml": (
                'name = "notes"\nworkdir = "/home/deploy/projects/notes"\ndomains = ["notes.example.com"]\n\n'
                '[processes.main]\ncommand = "uvicorn app:app --host 127.0.0.1 --port $PORT"\n'
                'runtime = { venv = ".venv" }\nport = "auto"\nhealth = "/healthz"\n'
            ),
        }

    async def detect(path: str):
        return {
            "venvs": [".venv"],
            "uv": False,
            "node": None,
            "conda": None,
            "hints": [{"kind": "python", "command": "python app.py"}],
        }

    async def dns(domain: str):
        return {"domain": domain, "addresses": ["198.51.100.20"], "points_here": True}

    async def routers_get():
        return fake_routers(cfg)

    async def router_put(name: str, body: dict):
        from ahost.models import Router

        ROUTERS[name] = Router.model_validate({**body, "name": name}).model_dump()
        await asyncio.sleep(0.4)
        return {"ok": True, "log": []}

    async def router_post(body: dict):
        from ahost.models import Router

        r = Router.model_validate({k: v for k, v in body.items() if k in ("name", "domain", "description")})
        ROUTERS[r.name] = r.model_dump()
        await asyncio.sleep(1.2)
        return {"ok": True, "log": []}

    async def router_apply(name: str):
        return {"ok": True, "log": []}

    async def router_delete(name: str, confirm: str = ""):
        ROUTERS.pop(name, None)
        return {"ok": True}

    def find_run(run_id: str) -> dict:
        r = next((x for x in RUNS if x["id"] == run_id), None)
        if r is None:
            raise HTTPException(404, f"no run {run_id}")
        return r

    async def machines_get():
        return {"machines": MACHINES}

    async def jobs_get():
        return {
            "runs": RUNS,
            "specs": SPECS,
            "invalid": {"broken-job": "memory: expected a size like 512m or 4g"},
            "enabled": True,
        }

    async def jobs_post(body: dict):
        name = body.get("name", "")
        if name not in SPECS:
            raise HTTPException(404, f"no job manifest {name}")
        rid = f"{name}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
        run = {**_run(rid, name, "waiting", 50, None, [], 0), "submitted": _iso(NOW - time.time())}
        RUNS.insert(0, run)
        return run

    async def job_get(run_id: str):
        return find_run(run_id)

    async def job_logs(run_id: str, kind: str = "stdout"):
        r = find_run(run_id)
        if r["state"] == "waiting":
            return {"text": ""}
        if r["state"] == "failed" and kind == "stderr":
            return {
                "text": JOB_LOGS["stderr"]
                + "\ntorch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB"
            }
        return {"text": JOB_LOGS[kind]}

    async def job_cancel(run_id: str):
        r = find_run(run_id)
        r.update(state="cancelled", finished=_iso(NOW - time.time()))
        for m in MACHINES:
            for g in m["gpus"]:
                if g["holder"] == {"kind": "job", "name": run_id}:
                    g["holder"] = None
        return {"ok": True}

    async def job_retry(run_id: str):
        r = find_run(run_id)
        return await jobs_post({"name": r["job"]})

    for path, fn, methods in (
        ("/api/routers", routers_get, ["GET"]),
        ("/api/routers", router_post, ["POST"]),
        ("/api/routers/{name}", router_put, ["PUT"]),
        ("/api/routers/{name}", router_delete, ["DELETE"]),
        ("/api/routers/{name}/apply", router_apply, ["POST"]),
        ("/api/apps/{name}/logs", logs, ["GET"]),
        ("/api/apps/{name}/logs/stream", stream, ["GET"]),
        ("/api/apps/{name}/manifest", manifest, ["GET"]),
        ("/api/preview", preview, ["POST"]),
        ("/api/detect", detect, ["GET"]),
        ("/api/dns", dns, ["GET"]),
        ("/api/machines", machines_get, ["GET"]),
        ("/api/jobs", jobs_get, ["GET"]),
        ("/api/jobs", jobs_post, ["POST"]),
        ("/api/jobs/{run_id}", job_get, ["GET"]),
        ("/api/jobs/{run_id}/logs", job_logs, ["GET"]),
        ("/api/jobs/{run_id}/cancel", job_cancel, ["POST"]),
        ("/api/jobs/{run_id}/retry", job_retry, ["POST"]),
    ):
        app.router.routes.insert(0, APIRoute(path, fn, methods=methods))

    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9911
    print(f"AHost demo on http://localhost:{port}  (demo / demo-password-123)")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
