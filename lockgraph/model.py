"""Validation and normalization for the local index and target request."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from packaging import markers
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import InvalidName, canonicalize_name
from packaging.version import InvalidVersion, Version

MAX_BYTES = 2 * 1024 * 1024
MAX_NAMES = 128
MAX_RELEASES = 100
MAX_REQUIREMENTS = 128
ENV_KEYS = {
    "implementation_name", "implementation_version", "os_name",
    "platform_machine", "platform_release", "platform_system", "platform_version",
    "platform_python_implementation", "python_full_version", "python_version",
    "sys_platform",
}


class InputError(ValueError):
    """Input was malformed, exceeds the supported bounds, or uses unsupported metadata."""


def _json_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise InputError(f"Non-JSON value {value!r} is not supported.")


def load_json(path: Path) -> Any:
    try:
        with path.open("rb") as source:
            content = source.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            raise InputError(f"{path}: input exceeds 2 MiB.")
        return json.loads(content.decode("utf-8"), object_pairs_hook=_json_pairs, parse_constant=_reject_constant)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError, InputError) as e:
        raise InputError(f"{path}: {e}") from e


def checked_record(value: Any, required: set[str], optional: set[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise InputError(f"{where}: expected an object.")
    missing = required - value.keys()
    unexpected = value.keys() - required - optional
    if missing or unexpected:
        bits = []
        if missing:
            bits.append("missing " + ", ".join(sorted(missing)))
        if unexpected:
            bits.append("unsupported fields " + ", ".join(sorted(unexpected)))
        raise InputError(f"{where}: {'; '.join(bits)}.")
    return value


def schema_one(value: Any, where: str) -> None:
    if type(value) is not int or value != 1:
        raise InputError(f"{where}: only integer schema_version 1 is supported.")


def bounded_list(value: Any, limit: int, where: str) -> list[Any]:
    if not isinstance(value, list) or len(value) > limit:
        raise InputError(f"{where}: expected a list with at most {limit} entries.")
    return value


def clean_identifier(value: Any, where: str) -> str:
    if not isinstance(value, str) or len(value) > 128:
        raise InputError(f"{where}: expected a package-style name of at most 128 characters.")
    try:
        return canonicalize_name(value, validate=True)
    except InvalidName as e:
        raise InputError(f"{where}: invalid package-style name {value!r}.") from e


def version(value: Any, where: str) -> Version:
    if not isinstance(value, str) or not value or len(value) > 100:
        raise InputError(f"{where}: expected a short nonempty version string.")
    try:
        return Version(value)
    except InvalidVersion as e:
        raise InputError(f"{where}: invalid PEP 440 version {value!r}.") from e


def evaluate(req: Requirement, env: dict[str, str], extra: str = "") -> bool:
    if req.marker is None:
        return True
    try:
        if not isinstance(extra, str):
            raise TypeError("The marker extra value must be a string.")
        return req.marker.evaluate({**env, "extra": extra}, context="metadata")
    except (KeyError, ValueError, TypeError, markers.UndefinedEnvironmentName, markers.UndefinedComparison) as e:
        raise InputError(f"{req}: unsupported marker for the specified target: {e}") from e


def requirement(sortable_text: Any, where: str) -> Requirement:
    if not isinstance(sortable_text, str) or not sortable_text or len(sortable_text) > 512:
        raise InputError(f"{where}: expected a nonempty requirement string of at most 512 characters.")
    try:
        result = Requirement(sortable_text)
    except (InvalidRequirement, RecursionError) as e:
        raise InputError(f"{where}: invalid PEP 508 requirement {sortable_text!r}: {e}") from e
    clean_identifier(result.name, where)
    for extra in result.extras:
        clean_identifier(extra, where)
    if result.url is not None:
        raise InputError(f"{where}: direct URLs are unsupported in local metadata.")
    return result


def requirements(value: Any, where: str) -> tuple[Requirement, ...]:
    parsed = [requirement(item, where) for item in bounded_list(value, MAX_REQUIREMENTS, where)]
    return tuple(dict.fromkeys(sorted(parsed, key=str)))


@dataclass(frozen=True)
class Release:
    name: str
    version: Version
    requires_python: SpecifierSet
    extras: tuple[str, ...]
    requires: tuple[Requirement, ...]


Index = dict[str, tuple[Release, ...]]


@dataclass(frozen=True)
class Request:
    requirements: tuple[Requirement, ...]
    environment: dict[str, str]
    allow_prereleases: bool


def parse_environment(raw: Any, where: str) -> dict[str, str]:
    env = checked_record(raw, ENV_KEYS, set(), where)
    for name, value in env.items():
        if not isinstance(value, str) or len(value) > 100:
            raise InputError(f"{where}.{name}: expected a string of at most 100 characters.")
    py = version(env["python_full_version"], f"{where}.python_full_version")
    if len(py.release) < 3 or py.epoch or py.local is not None or py.is_postrelease:
        raise InputError(f"{where}.python_full_version: expected a full Python version (e.g. '3.12.2').")
    if env["python_version"] != ".".join(str(part) for part in py.release[:2]):
        raise InputError(f"{where}.python_version must agree with python_full_version.")
    version(env["implementation_version"], f"{where}.implementation_version")
    return dict(sorted(env.items()))


def parse_request(raw: Any) -> Request:
    root = checked_record(raw, {"schema_version", "requirements", "environment"}, {"allow_prereleases"}, "request")
    schema_one(root["schema_version"], "request")
    env = parse_environment(root["environment"], "request.environment")
    reqs = requirements(root["requirements"], "request.requirements")
    for req in reqs:
        evaluate(req, env)
    allow_pre = root.get("allow_prereleases", False)
    if type(allow_pre) is not bool:
        raise InputError("request.allow_prereleases: expected true or false.")
    return Request(reqs, env, allow_pre)


def _specifier_set(value: Any, where: str) -> SpecifierSet:
    if not isinstance(value, str) or len(value) > 512:
        raise InputError(f"{where}: expected a PEP 440 specifier string.")
    try:
        return SpecifierSet(value)
    except InvalidSpecifier as e:
        raise InputError(f"{where}: invalid PEP 440 specifier {value!r}.") from e


def parse_index(raw: Any, env: dict[str, str]) -> Index:
    root = checked_record(raw, {"schema_version", "packages"}, set(), "index")
    schema_one(root["schema_version"], "index")
    if not isinstance(root["packages"], dict) or len(root["packages"]) > MAX_NAMES:
        raise InputError(f"index.packages: expected a mapping of at most {MAX_NAMES} names.")
    index: Index = {}
    for alias, releases in root["packages"].items():
        name = clean_identifier(alias, "index.packages")
        if name in index:
            raise InputError(f"index.packages: duplicate normalized name {name!r}.")
        options = []
        seen: set[Version] = set()
        for row in bounded_list(releases, MAX_RELEASES, f"index.{name}"):
            where = f"index.{name} release"
            item = checked_record(row, {"version"}, {"requires", "requires_python", "provides_extras"}, where)
            revision = version(item["version"], where)
            if revision in seen:
                raise InputError(f"{where}: duplicate PEP 440 version {revision}.")
            seen.add(revision)
            where = f"index.{name}@{revision}"
            reqs = requirements(item.get("requires", []), f"{where}.requires")
            extras = tuple(sorted({clean_identifier(e, f"{where}.provides_extras")
                                   for e in bounded_list(item.get("provides_extras", []), MAX_REQUIREMENTS, where)}))
            limits = _specifier_set(item.get("requires_python", ""), f"{where}.requires_python")
            # Validate all metadata in the selected target before doing any search.
            for req in reqs:
                for extra in ("", *extras):
                    evaluate(req, env, extra)
            options.append(Release(name, revision, limits, extras, reqs))
        index[name] = tuple(sorted(options, key=lambda r: r.version, reverse=True))
    return index
