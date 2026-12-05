"""The solve, explain, and diff user commands."""

from __future__ import annotations

import argparse
from contextlib import suppress
from pathlib import Path
import os
import sys
from tempfile import NamedTemporaryFile
from typing import TextIO

from lockgraph.lockfile import describe, diff, json_text, parse_lock, to_lock
from lockgraph.model import InputError, MAX_BYTES, load_json, parse_index, parse_request
from lockgraph.solver import SearchLimit, Unsatisfiable, resolve

USAGE_ERROR, UNSAT, LIMIT, DIFF_CHANGED = 2, 3, 4, 5


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lockgraph", description="Explainable Python dependency resolution from a local JSON index."
    )
    commands = parser.add_subparsers(dest="operation", required=True)
    solve = commands.add_parser("solve", help="resolve a request into a deterministic JSON lock")
    solve.add_argument("--index", type=Path, required=True, help="local package metadata JSON")
    solve.add_argument("--request", type=Path, required=True, help="requirements and explicit target JSON")
    solve.add_argument("-o", "--output", type=Path, help="lock path (default: stdout)")
    solve.add_argument("--strategy", choices=["mrv", "name"], default="mrv",
                       help="choose most-constrained name first (mrv) or alphabetical names (name)")
    solve.add_argument("--max-attempts", type=int, default=20_000, help="stop after this many assignments")
    solve.add_argument("--stats", action="store_true", help="report search counts to stderr, not the lock")
    solve.add_argument("--errors-json", action="store_true", help="write structured failure details to stderr")
    why = commands.add_parser("explain", help="show why a package appears in a solved lock")
    why.add_argument("lock", type=Path)
    why.add_argument("package")
    delta = commands.add_parser("diff", help="compare two solved lock graphs")
    delta.add_argument("before", type=Path)
    delta.add_argument("after", type=Path)
    delta.add_argument("--check", action="store_true", help="exit 5 if the lock graphs differ")
    return parser


def _atomic_text(path: Path, contents: str) -> None:
    temporary: Path | None = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", newline="\n", dir=path.parent,
                                prefix=f".{path.name}.", suffix=".tmp", delete=False) as f:
            temporary = Path(f.name)
            f.write(contents)
        os.replace(temporary, path)
        temporary = None
    except OSError as e:
        raise InputError(f"Could not write {path}: {e}") from e
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def _write_conflict(e: Unsatisfiable, json_error: bool, output: TextIO) -> None:
    c = e.conflict
    if json_error:
        output.write(json_text({**c.as_json(), "stats": e.stats.as_json()}))
        return
    print(f"Unsatisfiable: no compatible lock; conflict at {c.name!r}.", file=output)
    if c.missing_name:
        print("  Package is not present in the local index.", file=output)
    if c.chosen:
        print("  Witness branch: " + " → ".join(f"{name}@{version}" for name, version in c.chosen), file=output)
    if c.selected:
        print(f"  This branch fixed {c.name}@{c.selected} before the later constraint arrived.", file=output)
    for need in c.requirements:
        print("  Requirement: " + " → ".join(need.chain), file=output)
    for revision, reasons in c.rejected:
        print(f"  Rejected {c.name}@{revision}: {' '.join(reasons)}", file=output)
    print(f"  Search: {e.stats.attempts} attempts, {e.stats.backtracks} backtracks. "
          "Shown: one failed branch, not a minimal unsatisfiable core.", file=output)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    json_error = getattr(args, "errors_json", False)
    try:
        if args.operation == "solve":
            if args.max_attempts < 1:
                raise InputError("--max-attempts must be a positive integer.")
            if args.output and args.output.resolve() in {args.index.resolve(), args.request.resolve()}:
                raise InputError("The output path must not replace either input file.")
            request = parse_request(load_json(args.request))
            index = parse_index(load_json(args.index), request.environment)
            outcome = resolve(index, request, strategy=args.strategy, max_attempts=args.max_attempts)
            lock = json_text(to_lock(request, outcome))
            if len(lock.encode("utf-8")) > MAX_BYTES:
                raise InputError("Resolved lock exceeds 2 MiB; split the request into smaller inputs.")
            if args.output:
                _atomic_text(args.output, lock)
            else:
                sys.stdout.write(lock)
            if args.stats:
                sys.stderr.write(json_text(outcome.stats.as_json()))
            return 0
        if args.operation == "explain":
            sys.stdout.write(json_text(describe(parse_lock(load_json(args.lock)), args.package)))
            return 0
        before = parse_lock(load_json(args.before))
        after = parse_lock(load_json(args.after))
        change = diff(before, after)
        sys.stdout.write(json_text(change))
        return DIFF_CHANGED if args.check and change["has_changes"] else 0
    except Unsatisfiable as e:
        _write_conflict(e, json_error, sys.stderr)
        return UNSAT
    except SearchLimit as e:
        if json_error:
            sys.stderr.write(json_text({"kind": "search_limit", "message": str(e), "stats": e.stats.as_json()}))
        else:
            print(f"Search limit: {e}", file=sys.stderr)
        return LIMIT
    except (InputError, OSError) as e:
        if json_error:
            sys.stderr.write(json_text({"kind": "input_error", "message": str(e)}))
        else:
            print(f"Input error: {e}", file=sys.stderr)
        return USAGE_ERROR
