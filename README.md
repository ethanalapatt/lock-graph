# LockGraph

**A local dependency resolver that shows its work.** LockGraph turns a small, synthetic Python package index into a reproducible lock graph. When a package version cannot be chosen, it shows which root requirements and dependency chains constrain that decision.

Unlike a package installer, LockGraph never fetches or executes code from the input index and never downloads artifacts. It is a local tool for studying or testing dependency metadata and explaining changes to resolved graphs.

## Quick start

Python 3.11 or newer. Install the tool and its only runtime dependency, `packaging`, in your own environment:

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install .
```

If `packaging` is already installed, `python -m lockgraph` works directly from this checkout.

```sh
lockgraph solve --index examples/index.json --request examples/request-demo.json \
  --output /tmp/lockgraph-before.json --stats
lockgraph explain /tmp/lockgraph-before.json ridge-h2
```

The demo resolves a gateway and a queue bridge that share a protocol library. The gateway's newest version requires protocol 3, but the queue bridge needs protocol 2. The solver abandons the newer gateway, chooses gateway 2.4.0 with protocol 2.7.0, and explains how the selected gateway enables the `http2` extra and brings in `ridge-h2`. The synthetic Linux target selects its platform-specific shim without importing the Windows shim.

Compare the lock after removing the queue bridge from the requirements:

```sh
lockgraph solve --index examples/index.json --request examples/request-next.json \
  --output /tmp/lockgraph-after.json
lockgraph diff /tmp/lockgraph-before.json /tmp/lockgraph-after.json --check
```

The diff reports added and removed packages and changed versions, dependency edges, extras and other package data. It also reports differences in target marker values, roots, and prerelease policy.

Reproduce a conflict by forcing the newer gateway without changing the queue bridge:

```sh
lockgraph solve --index examples/index.json --request examples/request-conflict.json \
  --errors-json
# exit status 3; the error JSON is written to stderr, and no lock is emitted
```

### Compare search strategies

On this **one supplied synthetic fixture**, using Python 3.12.16 and `packaging` 26.4, both strategies wrote byte-identical locks:

| `--strategy` | Assignment attempts | Backtracks | States inspected |
| --- | ---: | ---: | ---: |
| `mrv` (most constrained first, default) | 8 | 1 | 9 |
| `name` (alphabetical) | 12 | 5 | 13 |

Rerun the first solve with `--stats`, add `--strategy name`, and compare stdout. Counts go to stderr. These are search counters, not timing results or evidence of better performance on arbitrary inputs. The strategies can select different valid locks on more complicated indexes.

## Input and output

- Index: schema version `1`, `packages` maps a package name to release objects. Each release requires a PEP 440 `version`; optional fields are `requires_python` (specifier string), `requires` (PEP 508 strings), and `provides_extras` (package-style names). See [the index](examples/index.json).
- Request: schema version `1`, PEP 508 `requirements`, explicit [target marker environment](examples/request-demo.json), and optional `allow_prereleases` (false by default). Use one target per request. Prereleases are excluded unless enabled by this request policy, even if dependency metadata mentions one.
- Lock: schema version `1`, target and request policy, roots with marker-activation flags, and chosen release records with extras and dependency edges. `via_extras: [""]` means base-mode activation; nonempty strings are extra modes. It has no timestamps, search statistics, or host metadata.
- Exit status: **0** success, **2** malformed or unsupported input/CLI error, **3** proved unsatisfiable against the supplied index, **4** search limit (satisfiability unknown), **5** diff found changes under `--check`.

This is a metadata-only lock, not a pip replacement or an installable distribution lock. No remote indexes, direct URL dependencies, artifact hashes/tags, VCS entries, editable installs, workspace overrides, artifact fetching, or cross-target solving. Bounds: 2 MiB per input/output lock, 128 index package names, 100 releases per name, 128 dependency declarations per release, and a default 20,000 search attempts. See [ARCHITECTURE.md](ARCHITECTURE.md) for selection, extras, markers, and conflict semantics.

## Tests

```sh
python -m unittest discover -s tests -v
```

The tests use only generated metadata. The regression suite includes real CLI subprocesses and an independent brute-force satisfiability comparison on 80 generated tiny indexes. [RESUME_EVIDENCE.md](RESUME_EVIDENCE.md) lists verified artifact facts and limitations.

AI was used to help architect and build this project.
