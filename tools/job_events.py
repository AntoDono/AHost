import argparse
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

TYPES = {
    "transcribe": (38, 240, "10-100MB"),
    "cut-out": (27, 25, "<10MB"),
    "scan-pages": (16, 90, "10-100MB"),
    "clean-audio": (12, 150, "100MB-1GB"),
    "model-3d": (5, 900, "10-100MB"),
    "short-clips": (2, 1500, ">1GB"),
}
BROWSER = {"photos-resize": 60, "text-local": 25, "tables-local": 15}
CODES = {"no_speech": 5, "out_of_memory": 3, "time_limit": 2, "bad_file": 4}
PLACES = {("box", "RTX 3090"): 6, ("tower", "RTX 3060"): 3}


def pick(rng: random.Random, weights: dict) -> object:
    return rng.choices(list(weights), list(weights.values()))[0]


def events(count: int, days: float, seed: int) -> list[dict]:
    rng = random.Random(seed)
    now = datetime.now(UTC)
    out: list[tuple[datetime, dict]] = []

    def add(at: datetime, kind: str, **fields: object) -> None:
        if at <= now:
            stamp = at.isoformat(timespec="seconds").replace("+00:00", "Z")
            out.append((at, {"v": 1, "event": kind, "at": stamp, **fields}))

    while len(out) < count:
        at = now - timedelta(days=days * rng.random() ** 1.6)
        if rng.random() < 0.45:
            add(at, "local", job_type=pick(rng, BROWSER), ok=rng.random() < 0.97)
            continue
        kind = pick(rng, {t: w for t, (w, _, _) in TYPES.items()})
        _, seconds, size = TYPES[str(kind)]
        ref = {"ref": f"{rng.getrandbits(64):016x}", "job_type": kind}
        machine, card = pick(rng, PLACES)
        place = {"machine": machine, "card": card}
        add(at, "queued", **ref, size=size)
        started = at + timedelta(seconds=rng.lognormvariate(3, 1.3))
        add(started, "started", **ref, **place)
        if rng.random() < 0.002:
            continue
        ok = rng.random() < 0.96
        ended = started + timedelta(seconds=seconds * rng.lognormvariate(0, 0.6))
        add(ended, "finished", **ref, ok=ok, code="ok" if ok else pick(rng, CODES), **place)
    for i, minutes in enumerate((9, 6, 4, 2, 1)):
        ref = {"ref": f"{i:016x}", "job_type": "transcribe" if i % 2 else "cut-out"}
        add(now - timedelta(minutes=minutes), "queued", **ref, size="10-100MB")
        if i < 2:
            add(now - timedelta(minutes=minutes - 1), "started", **ref, machine="box", card="RTX 3090")
    return [e for _, e in sorted(out, key=lambda x: x[0])]


def write(path: Path, count: int = 6000, days: float = 75, seed: int = 1) -> None:
    with path.open("w") as f:
        f.writelines(json.dumps(e, separators=(",", ":")) + "\n" for e in events(count, days, seed))


def main() -> None:
    ap = argparse.ArgumentParser(description="Write made-up job events, one JSON object per line.")
    ap.add_argument("path", type=Path)
    ap.add_argument("--count", type=int, default=6000)
    ap.add_argument("--days", type=float, default=75)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    write(args.path, args.count, args.days, args.seed)


if __name__ == "__main__":
    main()
