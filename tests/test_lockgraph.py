from __future__ import annotations

from copy import deepcopy
from itertools import product
import json
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from packaging.requirements import Requirement

from lockgraph.lockfile import describe, diff, json_text, parse_lock, to_lock
from lockgraph.model import InputError, load_json, parse_index, parse_request
from lockgraph.solver import SearchLimit, Unsatisfiable, resolve

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
DEMO = load_json(EXAMPLES / "request-demo.json")
META = load_json(EXAMPLES / "index.json")
ENV = DEMO["environment"]


def synthetic(packages, needs, **options):
    request = parse_request({"schema_version": 1, "requirements": needs, "environment": ENV, **options})
    index = parse_index({"schema_version": 1, "packages": packages}, request.environment)
    return request, index


def pinned(value, **metadata):
    return {"version": str(value), **metadata}


def cli(*args):
    return subprocess.run([sys.executable, "-m", "lockgraph", *map(str, args)], cwd=ROOT,
                          capture_output=True, text=True, timeout=10, check=False)


def solve_cli(request="request-demo.json", *extra):
    return cli("solve", "--index", EXAMPLES / "index.json", "--request", EXAMPLES / request, *extra)


class ModelTests(unittest.TestCase):
    def test_names_and_versions_normalize(self):
        req, idx = synthetic({"Nice_TOOL": [pinned("v2.0")]}, ["nice.tool>=2"])
        self.assertEqual(str(resolve(idx, req).selected["nice-tool"].version), "2.0")
        with self.assertRaisesRegex(InputError, "duplicate normalized name"):
            synthetic({"FOO": [], "foo": []}, [])
        with self.assertRaisesRegex(InputError, "duplicate PEP 440 version"):
            synthetic({"foo": [pinned("1.0"), pinned("1.0.0")]}, [])

    def test_invalid_and_not_supported_are_input_errors(self):
        examples = [
            ({"foo": [pinned(1, requires=["bar @ https://example.invalid/source"])]}, [], "direct URLs"),
            ({"foo": [pinned(1, requires=["bar; 'test' in dependency_groups"])]}, [], "unsupported marker"),
            ({"foo": [pinned(1, requires_python=">=not-a-version")]}, [], "invalid PEP 440"),
            ({"foo": [pinned(1, requires=["not a requirement"])]}, [], "invalid PEP 508"),
            ({"foo": [pinned(1, artifact="wheel.whl")]}, [], "unsupported fields"),
            ({"foo": [pinned("not-semver")]}, [], "invalid PEP 440"),
        ]
        for packages, roots, text in examples:
            with self.subTest(packages=packages), self.assertRaisesRegex(InputError, text):
                synthetic(packages, roots)

    def test_target_is_complete_coherent_and_not_host_derived(self):
        invalid = deepcopy(DEMO)
        invalid["environment"]["python_version"] = "3.11"
        with self.assertRaisesRegex(InputError, "must agree"):
            parse_request(invalid)
        del invalid["environment"]["platform_machine"]
        with self.assertRaisesRegex(InputError, "missing platform_machine"):
            parse_request(invalid)

    def test_reject_duplicate_json_keys(self):
        with TemporaryDirectory() as temp:
            p = Path(temp) / "index.json"
            p.write_text('{"packages": {}, "packages": {}}', encoding="utf-8")
            with self.assertRaisesRegex(InputError, "Duplicate JSON key"):
                load_json(p)


class SolverTests(unittest.TestCase):
    def test_demo_backtracks_and_strategies_write_same_lock(self):
        req = parse_request(DEMO)
        idx = parse_index(META, req.environment)
        mrv = resolve(idx, req)
        baseline = resolve(idx, req, strategy="name")
        self.assertEqual(mrv.stats.as_json(), {"states": 9, "attempts": 8, "backtracks": 1})
        self.assertEqual(baseline.stats.as_json(), {"states": 13, "attempts": 12, "backtracks": 5})
        lock = to_lock(req, mrv)
        self.assertEqual(json_text(lock), json_text(to_lock(req, baseline)))
        self.assertEqual(lock["packages"]["edge-gateway"]["version"], "2.4.0")
        self.assertEqual(lock["packages"]["river-protocol"]["version"], "2.7.0")
        self.assertIn("linux-epoll-shim", lock["packages"])
        self.assertNotIn("win-eventshim", lock["packages"])

    def test_platform_and_root_markers_use_target_not_host(self):
        roots = ["windows-shim; sys_platform == 'win32'", "core"]
        idxraw = {"schema_version": 1, "packages": {"windows-shim": [pinned(1)], "core": [pinned(2)]}}
        env = {**ENV, "sys_platform": "win32", "os_name": "nt", "platform_system": "Windows"}
        req = parse_request({"schema_version": 1, "requirements": roots, "environment": env})
        self.assertTrue(resolve(parse_index(idxraw, req.environment), req).selected.get("windows-shim"))
        req = parse_request({"schema_version": 1, "requirements": roots, "environment": ENV})
        self.assertNotIn("windows-shim", resolve(parse_index(idxraw, req.environment), req).selected)

    def test_can_enable_extra_on_already_selected_package(self):
        # With alphabetical selection 'core' is assigned before 'z-plugin' requests the extra.
        req, idx = synthetic({
            "core": [pinned(1, provides_extras=["ssl_tls"], requires=["shim; extra == 'ssl-tls'"])],
            "z-plugin": [pinned(1, requires=["core[ssl-tls]"])],
            "shim": [pinned(1)],
        }, ["core", "z-plugin"])
        lock = to_lock(req, resolve(idx, req, strategy="name"))
        self.assertEqual(lock["packages"]["core"]["extras"], ["ssl-tls"])
        self.assertEqual(lock["packages"]["core"]["dependencies"][0]["via_extras"], ["ssl-tls"])
        self.assertIn("shim", lock["packages"])

    def test_extras_unite_and_cycle_reaches_fixed_point(self):
        req, idx = synthetic({
            "a": [pinned(1, provides_extras=["ui"], requires=["b[codec]", "theme; extra == 'ui'"])],
            "b": [pinned(1, provides_extras=["codec"], requires=["a[ui]", "codec; extra == 'codec'"])],
            "codec": [pinned(1)],
            "theme": [pinned(1)],
        }, ["a"])
        lock = parse_lock(to_lock(req, resolve(idx, req)))
        self.assertEqual(set(lock["packages"]), {"a", "b", "codec", "theme"})
        self.assertEqual(lock["packages"]["a"]["extras"], ["ui"])
        self.assertEqual(lock["packages"]["b"]["extras"], ["codec"])
        self.assertEqual([step["to"] for step in describe(lock, "codec")["shortest_root_chain"]],
                         ["a", "b", "codec"])

    def test_missing_extra_selects_lower_version_that_provides_it(self):
        req, idx = synthetic({"foo": [pinned(2), pinned(1, provides_extras=["gui"])]}, ["foo[gui]"])
        self.assertEqual(str(resolve(idx, req).selected["foo"].version), "1")

    def test_prerelease_policy_is_global_and_does_not_change_mid_search(self):
        packages = {"a": [pinned("2.0a1"), pinned("1.0")], "b": [pinned(1, requires=["a>=2.0a1"])]}
        req, idx = synthetic(packages, ["a", "b"])
        with self.assertRaises(Unsatisfiable) as e:
            resolve(idx, req)
        self.assertIn("Prerelease excluded", str(e.exception.conflict.rejected))
        req, idx = synthetic(packages, ["a", "b"], allow_prereleases=True)
        self.assertEqual(str(resolve(idx, req).selected["a"].version), "2.0a1")

    def test_no_packages_needed_when_root_markers_all_false(self):
        req, idx = synthetic({}, ["foo; python_version < '3.1'"])
        result = to_lock(req, resolve(idx, req))
        self.assertEqual(result["packages"], {})
        self.assertFalse(result["roots"][0]["active"])

    def test_unsat_can_include_late_constraint_from_two_root_chains(self):
        req = parse_request(load_json(EXAMPLES / "request-conflict.json"))
        with self.assertRaises(Unsatisfiable) as e:
            resolve(parse_index(META, req.environment), req)
        c = e.exception.conflict
        self.assertEqual(c.name, "river-protocol")
        self.assertEqual(len(c.requirements), 2)
        self.assertTrue(any("queue-bridge@2.2.0" in n.chain[-1] for n in c.requirements))
        self.assertTrue(any("edge-gateway@3.1.0" in n.chain[-1] for n in c.requirements))

    def test_missing_candidate_and_decision_limit_are_distinct(self):
        req, idx = synthetic({"entry": [pinned(1, requires=["unknown"])]}, ["entry"])
        with self.assertRaises(Unsatisfiable) as e:
            resolve(idx, req)
        self.assertTrue(e.exception.conflict.missing_name)
        req, idx = synthetic({"a": [pinned(1)], "b": [pinned(1)]}, ["a", "b"])
        with self.assertRaises(SearchLimit) as e:
            resolve(idx, req, max_attempts=1)
        self.assertEqual(e.exception.stats.attempts, 1)
        self.assertEqual(resolve(idx, req, max_attempts=2).stats.attempts, 2)

    def test_supported_pep440_compatible_and_excluded_versions(self):
        req, idx = synthetic({"lib": [pinned("2.0"), pinned("1.5"), pinned("1.4")]}, ["lib~=1.4,!=1.5"])
        self.assertEqual(str(resolve(idx, req).selected["lib"].version), "1.4")

    def test_eighty_generated_small_indexes_match_brute_force_oracle(self):
        rng = random.Random(20261205)
        names = ["a", "b", "c", "d"]
        for sample in range(80):
            packages = {}
            for name in names:
                options = []
                for rev in [1, 2]:
                    possibilities = sorted(set(rng.sample(names, rng.randrange(3))))
                    reqs = [different + rng.choice(["==1", "==2", ">=1"]) for different in possibilities]
                    options.append(pinned(rev, requires=reqs))
                packages[name] = options
            roots = sorted(set(rng.sample(names, rng.randrange(1, 4))))
            req, idx = synthetic(packages, roots)

            def feasible(values):
                trial = dict(zip(names, values))
                seen = set()
                queue = [Requirement(n) for n in roots]
                while queue:
                    current = queue.pop()
                    chosen = trial[current.name]
                    if str(chosen) not in current.specifier:
                        return False
                    if current.name not in seen:
                        seen.add(current.name)
                        queue.extend(Requirement(text) for text in packages[current.name][chosen - 1]["requires"])
                return True

            oracle = any(feasible(values) for values in product([1, 2], repeat=4))
            try:
                result = resolve(idx, req)
            except Unsatisfiable:
                self.assertFalse(oracle, f"false unsat on case {sample}")
                continue
            self.assertTrue(oracle, f"false sat on case {sample}")
            values = [int(str(result.selected[name].version)) if name in result.selected else 1 for name in names]
            self.assertTrue(feasible(values), f"invalid solution on case {sample}")


class LockfileTests(unittest.TestCase):
    def test_byte_stable_for_reordering_fixture_members(self):
        req = parse_request(DEMO)
        baseline = json_text(to_lock(req, resolve(parse_index(META, req.environment), req)))
        metadata = deepcopy(META)
        raw = deepcopy(DEMO)
        raw["requirements"].reverse()
        metadata["packages"] = dict(reversed(list(metadata["packages"].items())))
        for options in metadata["packages"].values():
            options.reverse()
            for option in options:
                option.get("requires", []).reverse()
        req = parse_request(raw)
        self.assertEqual(baseline, json_text(to_lock(req, resolve(parse_index(metadata, req.environment), req))))

    def test_rejects_dangling_edges_and_flags_changed_environment(self):
        req = parse_request(DEMO)
        original = to_lock(req, resolve(parse_index(META, req.environment), req))
        broken = deepcopy(original)
        del broken["packages"]["ridge-h2"]
        with self.assertRaisesRegex(InputError, "invalid target"):
            parse_lock(broken)
        next_raw = deepcopy(DEMO)
        next_raw["environment"]["platform_machine"] = "aarch64"
        req = parse_request(next_raw)
        new = to_lock(req, resolve(parse_index(META, req.environment), req))
        report = diff(original, new)
        self.assertTrue(report["has_changes"])
        self.assertEqual(report["changed"], [])
        self.assertEqual(report["environment"], {"platform_machine": {"before": "x86_64", "after": "aarch64"}})


class CliTests(unittest.TestCase):
    def test_solve_explain_diff_and_atomic_output_via_actual_cli(self):
        with TemporaryDirectory() as temp:
            old, new = Path(temp) / "old.lock", Path(temp) / "new.lock"
            self.assertEqual(solve_cli("request-demo.json", "-o", old).returncode, 0)
            self.assertEqual(solve_cli("request-next.json", "-o", new).returncode, 0)
            declared = cli("explain", old, "ridge_h2")
            self.assertEqual(declared.returncode, 0, declared.stderr)
            self.assertEqual([edge["to"] for edge in json.loads(declared.stdout)["shortest_root_chain"]],
                             ["edge-gateway", "harbor-wire", "ridge-h2"])
            delta = cli("diff", old, new, "--check")
            self.assertEqual(delta.returncode, 5)
            self.assertEqual([e["name"] for e in json.loads(delta.stdout)["changed"]],
                             ["edge-gateway", "river-protocol"])
            self.assertEqual(cli("diff", old, old, "--check").returncode, 0)
            self.assertEqual(sorted(str(f.name) for f in Path(temp).iterdir()), ["new.lock", "old.lock"])

    def test_error_codes_have_distinct_diagnostics_and_never_emit_a_lock(self):
        no = solve_cli("request-conflict.json", "--errors-json")
        limited = solve_cli("request-demo.json", "--max-attempts", "1", "--errors-json")
        invalid = solve_cli("request-demo.json", "--max-attempts", "0", "--errors-json")
        for captured, code, kind in [(no, 3, "unsatisfiable"), (limited, 4, "search_limit"),
                                     (invalid, 2, "input_error")]:
            self.assertEqual(captured.returncode, code, captured.stderr)
            self.assertEqual(captured.stdout, "")
            self.assertEqual(json.loads(captured.stderr)["kind"], kind)

    def test_output_cannot_overwrite_index_or_request(self):
        command = solve_cli("request-demo.json", "-o", EXAMPLES / "index.json")
        self.assertEqual(command.returncode, 2)
        self.assertIn("must not replace", command.stderr)
        self.assertEqual(load_json(EXAMPLES / "index.json"), META)
