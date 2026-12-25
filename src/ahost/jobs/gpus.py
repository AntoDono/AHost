from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal, TypedDict

if TYPE_CHECKING:
    from ahost.jobs.manifest import JobSpec
    from ahost.jobs.nomad import Node, NodeGpu
    from ahost.jobs.service import Run
    from ahost.models import App


class NoFreeGpu(Exception):
    pass


class Holder(TypedDict):
    kind: Literal["app", "job"]
    name: str


def app_pins(apps: dict[str, App]) -> dict[str, str]:
    return {uuid: name for name, app in apps.items() for proc in app.processes.values() for uuid in proc.gpus}


def cards_in_use(
    apps: dict[str, App], observed: list[str], in_use: Iterable[tuple[str, str, int]]
) -> dict[str, str]:
    owners = {unit: unit.removesuffix(".service") for unit in observed}
    owners |= {app.unit(proc): name for name, app in apps.items() for proc in app.processes}
    return {uuid: owners[unit] for uuid, unit, _ in in_use if unit in owners}


def free_cards(nodes: list[Node], taken: dict[str, str]) -> dict[str, list[NodeGpu]]:
    return {n.name: [g for g in n.gpus if g.healthy and g.uuid not in taken] for n in nodes}


def device_request(spec: JobSpec, free: dict[str, list[NodeGpu]]) -> dict | None:
    if spec.gpu_count == 0:
        return None
    where = f" on {spec.machine}" if spec.machine else ""
    sets: dict[tuple[str, str], list[str]] = defaultdict(list)
    for node, cards in free.items():
        if spec.machine in (None, node):
            for card in cards:
                if spec.gpu in (None, card.uuid):
                    sets[node, card.name].append(card.uuid)
    allowed = sorted({uuid for uuids in sets.values() if len(uuids) >= spec.gpu_count for uuid in uuids})
    if not allowed and spec.gpu:
        raise NoFreeGpu(f"card {spec.gpu} is not free for jobs{where}: held by an app, unhealthy or unknown")
    if not allowed:
        raise NoFreeGpu(f"no machine{where} has {spec.gpu_count} GPU(s) of one model that no app holds")
    return {
        "Name": "nvidia/gpu",
        "Count": spec.gpu_count,
        "Constraints": [
            {"LTarget": "${device.ids}", "RTarget": ",".join(allowed), "Operand": "set_contains_any"}
        ],
    }


def holders(nodes: list[Node], taken: dict[str, str], runs: Iterable[Run]) -> dict[str, Holder]:
    out: dict[str, Holder] = {
        g.uuid: {"kind": "app", "name": taken[g.uuid]} for n in nodes for g in n.gpus if g.uuid in taken
    }
    for run in runs:
        if run.state == "running":
            out.update({uuid: {"kind": "job", "name": run.id} for uuid in run.gpus})
    return out
