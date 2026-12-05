# Architecture

LockGraph resolves one finite package index against one explicit PEP 508 target environment. It coordinates the validation in `model.py`, search in `solver.py`, graph serialization and report generation in `lockfile.py`, and CLI in `cli.py`. The input index contains metadata only; no code from it is imported or executed.

## 1. Normalize and validate

The parser validates its schema before search, including duplicate JSON keys, names that collide after PEP 503 normalization, PEP 440 equivalent versions, malformed requirements, and rejected direct URLs or unsupported marker variables. Inputs must be UTF-8 local JSON. Lock timings and dependency markers use the explicit target values, never the host defaults. `packaging` implements PEP 440 comparison and PEP 508 parsing, not the resolver itself.

## 2. Propagate a branch to a fixed point

A branch is a partial mapping from canonical package names to chosen releases. Start every closure from active roots. When a chosen release is reached, schedule its base dependency scan (extra name `""`). If a constraint requests a previously unseen extra for that package, schedule that extra’s dependency scan. A dependency declaration becomes active if its marker is true in any scanned mode. Record each active declaration once and its full set of successful modes. Track one witness chain per declaration and a separate witness for each extra activation.

Each chosen release and enabled mode is scanned at most once per closure. Queued activations are finite because requests and release declarations are finite. A cycle may add requests or extra activations, but re-encountering the same source declaration cannot grow the closure endlessly. Rebuilding closures from a branch’s choices prevents dependencies from dead branches leaking into later attempts. The repeated work trades performance for simplicity and auditable correctness.

## 3. Choose, constrain, and backtrack

Filter releases by active specifier intersections, Requires-Python, requested extras declared on that release, and the request-level prerelease switch. The switch is fixed for the solve; otherwise a later extra-reachable dependency could admit a previously excluded candidate and invalidate an early pruning decision. Active constraints and extra requests are additive under the documented base-or-requested-extra semantics.

Choose the name with fewest candidates (MRV), break ties lexicographically, and try releases in descending version order. The baseline chooses names alphabetically and tries the same release order. Before adding another selection, recheck all previously chosen releases because later requirements can invalidate a tentative choice. If all constrained names have valid selections, emit a lock. If every candidate branch fails, report unsatisfiable for this local index; reaching the configured decision budget instead yields an indeterminate result. Worst-case search is exponential. The returned lock is the first admitted solution under the strategy, not a global newest-version optimum.

An **attempt** is one tentative release assignment; a **state** is an inspection of a partial assignment, including the root; a **backtrack** is an attempted branch shown to fail before the search finishes. Metrics are emitted only on request or in a failure report, not hashed into lock output. The demos are deterministic but are not timing benchmarks.

## 4. Report the graph

- **Conflict:** report one deterministic failed branch, the incompatible package, active source requirement chains, and rejection reasons where applicable. This is an actionable witness, not a proof trace for every rejected branch or a minimal unsatisfiable core.
- **Explain:** show immediate constraints and one shortest root path using breadth-first traversal over the resolved edge graph; visited tracking handles cycles. The path explains reachability, not every contributing constraint. A single mode or path should not be read as recording Python packaging implementation guarantees.
- **Diff:** compare metadata fields and target/root configuration; it is not an install plan or a statement that a distribution is downloadable.

The CLI has a separate input-error outcome for unsupported metadata. Direct URL resolution, source/build artifacts, hash verification, and environment discovery are intentionally out of scope. Local atomic replacement protects a requested output from partially exposed writes but does not promise crash-durable fsync semantics.

Specifications: [PEP 440](https://peps.python.org/pep-0440/), [PEP 508](https://peps.python.org/pep-0508/).
