# LockGraph — résumé evidence

## Facts supported by this repository

- Python CLI that resolves local synthetic package metadata using deterministic backtracking and most-constrained-first selection, with an alphabetical baseline.
- Uses the `packaging` library for PEP 440 versions/specifiers and PEP 508 requirements/markers. Supports one explicit target, extras activated to a fixed point, stable JSON lock graphs, shortest-root-chain explanations, and package/edge diffs.
- Provides distinct exit states for unsupported or malformed inputs, proven unsatisfiability on the local index, and exhausted search limits. The conflict fixture produces incompatible requirement chains from both root packages.
- Verified 20 regression tests with `python -m unittest discover -s tests -v`, including actual CLI subprocesses, byte-stable locks for reordered input, and oracle comparison on 80 generated small indexes.
- On the included synthetic fixture, MRV used **8 attempts / 1 backtrack** versus **12 attempts / 5 backtracks** for alphabetical selection; the resulting locks were byte-identical. This result does not measure runtime or generalize to production dependencies. Reproduce using the README commands.

The packaged `lockgraph` console command was also installed into a temporary directory and reproduced the demo lock byte for byte outside the checkout.

Evidence paths: `lockgraph/model.py`, `lockgraph/solver.py`, `lockgraph/lockfile.py`, `tests/test_lockgraph.py`, `examples/`.

## Suggested project description

“LockGraph | Python dependency-resolution prototype: deterministic PEP-aware resolution over synthetic local indexes, with conflict chains and lock-graph diffs.”

Do not claim independent authorship, production deployment, user adoption, an original PEP parser, full pip compatibility, a remote PyPI resolver, cryptographic artifact verification, a minimal unsatisfiable core, universal performance gains, or passed remote CI without evidence. Only attribute personal work if it can be substantiated.
