"""Deterministic backtracking with conditional dependency closure and conflict witnesses."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Literal

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from lockgraph.model import Index, Release, Request, evaluate


@dataclass(frozen=True)
class Need:
    requirement: Requirement
    target: str
    source: str | None
    position: int
    chain: tuple[str, ...]


@dataclass
class Closure:
    needs: dict[str, list[Need]] = field(default_factory=dict)
    extras: dict[str, dict[str, Need]] = field(default_factory=dict)
    modes: dict[tuple[str, int], set[str]] = field(default_factory=dict)
    edges: dict[tuple[str, int], Need] = field(default_factory=dict)


@dataclass
class SearchStats:
    states: int = 0
    attempts: int = 0
    backtracks: int = 0

    def as_json(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True)
class Conflict:
    name: str
    requirements: tuple[Need, ...]
    chosen: tuple[tuple[str, str], ...]
    rejected: tuple[tuple[str, tuple[str, ...]], ...]
    selected: str | None
    missing_name: bool

    def as_json(self) -> dict:
        return {
            "kind": "unsatisfiable",
            "package": self.name,
            "branch": [{"name": name, "version": version} for name, version in self.chosen],
            "branch_selection": self.selected,
            "index_has_package": not self.missing_name,
            "requirements": [{"requirement": str(need.requirement), "chain": list(need.chain)}
                             for need in self.requirements],
            "rejected_versions": [{"version": version, "reasons": list(reasons)}
                                  for version, reasons in self.rejected],
        }


@dataclass
class Solution:
    selected: dict[str, Release]
    closure: Closure
    stats: SearchStats


class Unsatisfiable(Exception):
    def __init__(self, conflict: Conflict, stats: SearchStats):
        self.conflict, self.stats = conflict, stats
        super().__init__(f"No compatible lock was found; conflict at {conflict.name}.")


class SearchLimit(Exception):
    def __init__(self, stats: SearchStats):
        self.stats = stats
        super().__init__(f"Decision limit reached after {stats.attempts} attempts; satisfiability is unknown.")


def _build_closure(request: Request, selected: dict[str, Release]) -> Closure:
    result = Closure()
    activations: deque[tuple[str, str, Need]] = deque()

    def demand(need: Need) -> None:
        bucket = result.needs.setdefault(need.target, [])
        bucket.append(need)
        if len(bucket) == 1:
            activations.append((need.target, "", need))
        enabled = result.extras.setdefault(need.target, {})
        for extra in sorted(map(canonicalize_name, need.requirement.extras)):
            if extra not in enabled:
                enabled[extra] = need
                activations.append((need.target, extra, need))

    for i, req in enumerate(request.requirements):
        if evaluate(req, request.environment):
            demand(Need(req, canonicalize_name(req.name), None, i, (f"root requires {req}",)))

    while activations:
        parent, mode, witness = activations.popleft()
        release = selected.get(parent)
        if release is None or (mode and mode not in release.extras):
            continue
        for i, req in enumerate(release.requires):
            if not evaluate(req, request.environment, mode):
                continue
            key = (parent, i)
            if key in result.edges:
                result.modes[key].add(mode)
            else:
                annotation = f" [extra={mode}]" if mode else ""
                step = f"{parent}@{release.version} requires {req}{annotation}"
                child = Need(req, canonicalize_name(req.name), parent, i, (*witness.chain, step))
                result.edges[key] = child
                result.modes[key] = {mode}
                demand(child)
    return result


def _candidate_reasons(release: Release, required: list[Need], wanted: dict[str, Need],
                       py: Version, allow_prereleases: bool) -> tuple[str, ...]:
    reasons = []
    if not release.requires_python.contains(py, prereleases=True):
        reasons.append(f"Requires-Python {release.requires_python} excludes {py}.")
    if release.version.is_prerelease and not allow_prereleases:
        reasons.append("Prerelease excluded by the request policy.")
    for need in required:
        specifier = need.requirement.specifier
        if not specifier.contains(release.version, prereleases=True):
            reasons.append(f"Does not satisfy {need.requirement}.")
    for extra in sorted(wanted):
        if extra not in release.extras:
            reasons.append(f"Does not provide the requested extra {extra!r}.")
    return tuple(dict.fromkeys(reasons))


def resolve(index: Index, request: Request, *, strategy: Literal["mrv", "name"] = "mrv",
            max_attempts: int = 20_000) -> Solution:
    if strategy not in {"mrv", "name"} or not isinstance(max_attempts, int) or max_attempts < 1:
        raise ValueError("Choose a declared strategy and a positive decision limit.")
    stats = SearchStats()
    py = Version(request.environment["python_full_version"])

    def examine(name: str, closure: Closure) -> list[tuple[Release, tuple[str, ...]]]:
        return [(release, _candidate_reasons(release, closure.needs[name], closure.extras[name], py, request.allow_prereleases))
                for release in index.get(name, ())]

    def conflict(name: str, closure: Closure, selected: dict[str, Release],
                 evaluated: list[tuple[Release, tuple[str, ...]]]) -> Conflict:
        focus = selected.get(name)
        rejected = tuple((str(release.version), why) for release, why in evaluated if why)
        return Conflict(name, tuple(closure.needs[name]), tuple((n, str(r.version)) for n, r in selected.items()),
                        rejected, str(focus.version) if focus else None, name not in index)

    def search(selected: dict[str, Release]) -> Solution | Conflict:
        stats.states += 1
        closure = _build_closure(request, selected)
        for name, chosen in sorted(selected.items()):
            # Selected packages cannot become unreachable in an extending search branch.
            if _candidate_reasons(chosen, closure.needs[name], closure.extras[name], py, request.allow_prereleases):
                return conflict(name, closure, selected, examine(name, closure))

        missing = sorted(closure.needs.keys() - selected.keys())
        if not missing:
            return Solution(selected, closure, stats)

        if strategy == "mrv":
            examined = [(name, examine(name, closure)) for name in missing]
            # Every option includes release metadata and current closure constraints.
            name, evaluated = min(examined, key=lambda item: (sum(not why for _, why in item[1]), item[0]))
        else:
            name = missing[0]
            evaluated = examine(name, closure)
        viable = [release for release, why in evaluated if not why]
        if not viable:
            return conflict(name, closure, selected, evaluated)

        deepest: Conflict | None = None
        for release in viable:
            if stats.attempts >= max_attempts:
                raise SearchLimit(stats)
            stats.attempts += 1
            outcome = search({**selected, name: release})
            if isinstance(outcome, Solution):
                return outcome
            stats.backtracks += 1
            # Retain one deterministic, readable branch witness rather than every failed branch.
            if deepest is None or (len(outcome.chosen), len(outcome.requirements)) > (
                len(deepest.chosen), len(deepest.requirements)
            ):
                deepest = outcome
        assert deepest is not None
        return deepest

    found = search({})
    if isinstance(found, Conflict):
        raise Unsatisfiable(found, stats)
    return found
