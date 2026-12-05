"""Canonical lock serialization, graph explanations, and digests-independent diffs."""

from __future__ import annotations

from collections import deque
import json
from typing import Any

from packaging.utils import canonicalize_name

from lockgraph.model import (
    InputError, MAX_NAMES, MAX_REQUIREMENTS, Request, bounded_list, checked_record, clean_identifier,
    evaluate, parse_environment, requirement, schema_one, version,
)
from lockgraph.solver import Solution


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def to_lock(request: Request, result: Solution) -> dict:
    # Lock graph captures input and chosen edges, not wall time, host info or solver strategy.
    per_parent: dict[str, list[dict]] = {name: [] for name in result.selected}
    for key, need in sorted(result.closure.edges.items()):
        per_parent[key[0]].append({
            "name": need.target,
            "requirement": str(need.requirement),
            "via_extras": sorted(result.closure.modes[key]),
        })
    return {
        "schema_version": 1,
        "environment": request.environment,
        "allow_prereleases": request.allow_prereleases,
        "roots": [{"requirement": str(req), "active": evaluate(req, request.environment)}
                  for req in request.requirements],
        "packages": {
            name: {"version": str(r.version), "requires_python": str(r.requires_python),
                   "extras": sorted(result.closure.extras[name]), "dependencies": per_parent[name]}
            for name, r in sorted(result.selected.items())
        },
    }


def parse_lock(raw: Any) -> dict:
    lock = checked_record(raw, {"schema_version", "environment", "allow_prereleases", "roots", "packages"},
                          set(), "lock")
    schema_one(lock["schema_version"], "lock")
    env = parse_environment(lock["environment"], "lock.environment")
    if type(lock["allow_prereleases"]) is not bool:
        raise InputError("lock.allow_prereleases: expected true or false.")
    packages = lock["packages"]
    if not isinstance(packages, dict) or len(packages) > MAX_NAMES:
        raise InputError(f"lock.packages: expected at most {MAX_NAMES} locked packages.")
    for root in bounded_list(lock["roots"], MAX_REQUIREMENTS, "lock.roots"):
        rr = checked_record(root, {"requirement", "active"}, set(), "lock root")
        req = requirement(rr["requirement"], "lock root")
        if type(rr["active"]) is not bool or rr["active"] != evaluate(req, env):
            raise InputError(f"lock root {req}: invalid active flag for the target environment.")
        if rr["active"] and canonicalize_name(req.name) not in packages:
            raise InputError(f"lock root {req}: package is absent.")
    for key, raw_package in packages.items():
        name = clean_identifier(key, "lock package key")
        if name != key:
            raise InputError(f"lock: package key {key!r} is not canonical.")
        package = checked_record(raw_package, {"version", "requires_python", "extras", "dependencies"},
                                 set(), f"lock.{name}")
        version(package["version"], f"lock.{name}.version")
        if not isinstance(package["requires_python"], str):
            raise InputError(f"lock.{name}.requires_python: expected a specifier string.")
        extras = bounded_list(package["extras"], MAX_REQUIREMENTS, f"lock.{name}.extras")
        for mode in extras:
            if mode != clean_identifier(mode, f"lock.{name}.extras"):
                raise InputError(f"lock.{name}: unsupported extra name.")
        if extras != sorted(set(extras)):
            raise InputError(f"lock.{name}: extras must be sorted and distinct.")
        for raw_edge in bounded_list(package["dependencies"], MAX_REQUIREMENTS, f"lock.{name}.dependencies"):
            edge = checked_record(raw_edge, {"name", "requirement", "via_extras"}, set(), f"lock.{name} edge")
            req = requirement(edge["requirement"], f"lock.{name} edge")
            if edge["name"] != canonicalize_name(req.name) or edge["name"] not in packages:
                raise InputError(f"lock.{name}: invalid target for {req}.")
            modes = bounded_list(edge["via_extras"], 1 + MAX_REQUIREMENTS, f"lock.{name} edge modes")
            if (not modes or any(not isinstance(mode, str) or mode not in ["", *extras] or
                                 not evaluate(req, env, mode) for mode in modes) or modes != sorted(set(modes))):
                raise InputError(f"lock.{name}: invalid activation modes for {req}.")
    return lock


def describe(lock: dict, focus: str) -> dict:
    packages, roots = lock["packages"], lock["roots"]
    name = clean_identifier(focus, "package to explain")
    if name not in packages:
        raise InputError(f"{name!r} is not in the lock.")
    incoming = []
    queue: deque[tuple[str, tuple[dict, ...]]] = deque()
    for root in roots:
        if not root["active"]:
            continue
        child = canonicalize_name(requirement(root["requirement"], "lock root").name)
        step = {"from": None, "to": child, "requirement": root["requirement"]}
        queue.append((child, (step,)))
        if child == name:
            incoming.append(step)
    for parent, pkg in sorted(packages.items()):
        for edge in pkg["dependencies"]:
            if edge["name"] == name:
                incoming.append({"from": parent, "to": name, "requirement": edge["requirement"],
                                 "via_extras": edge["via_extras"]})
    seen: set[str] = set()
    found: tuple[dict, ...] = ()
    while queue:
        current, path = queue.popleft()
        if current in seen:
            continue
        seen.add(current)
        if current == name:
            found = path
            break
        for edge in packages[current]["dependencies"]:
            step = {"from": current, "to": edge["name"], "requirement": edge["requirement"],
                    "via_extras": edge["via_extras"]}
            queue.append((edge["name"], (*path, step)))
    return {"package": name, "version": packages[name]["version"], "extras": packages[name]["extras"],
            "required_by": incoming, "shortest_root_chain": list(found)}


def diff(old: dict, new: dict) -> dict:
    old_pkgs, new_pkgs = old["packages"], new["packages"]
    common = old_pkgs.keys() & new_pkgs.keys()
    changes = []
    for name in sorted(common):
        a, b = old_pkgs[name], new_pkgs[name]
        fields = {k: {"before": a[k], "after": b[k]} for k in a if a[k] != b[k]}
        if fields:
            changes.append({"name": name, "fields": fields})
    aenv, benv = old["environment"], new["environment"]
    env = {key: {"before": aenv[key], "after": benv[key]} for key in sorted(aenv) if aenv[key] != benv[key]}
    policy = None if old["allow_prereleases"] == new["allow_prereleases"] else {
        "before": old["allow_prereleases"], "after": new["allow_prereleases"],
    }
    roots = None if old["roots"] == new["roots"] else {"before": old["roots"], "after": new["roots"]}
    added = [{"name": name, **new_pkgs[name]} for name in sorted(new_pkgs.keys() - old_pkgs.keys())]
    removed = [{"name": name, **old_pkgs[name]} for name in sorted(old_pkgs.keys() - new_pkgs.keys())]
    return {"added": added, "removed": removed, "changed": changes, "environment": env,
            "roots": roots, "allow_prereleases": policy,
            "has_changes": bool(added or removed or changes or env or policy is not None or roots is not None)}
