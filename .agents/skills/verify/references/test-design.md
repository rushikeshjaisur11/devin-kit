# Test design: which cases to write

Goal: the smallest set of tests that would fail if the code were wrong in any way real inputs can reach.
More tests are not better; each test must name the bug it would catch.

## 1. Start from the planner
```bash
python <skill>/scripts/test_matrix.py            # functions you changed
python <skill>/scripts/test_matrix.py path/to/file.py::Class.method
```
It lists existing tests, branch count, inferred input edge cases, boundaries and enum values found in the
code, error paths, external calls and data risks. Turn it into cases with the rules below.

## 2. Choose cases (in this order)
1. **Bug fix:** one regression test that reproduces the bug. Watch it fail first ([tdd/tdd.md](tdd/tdd.md)).
2. **Each branch:** one case per `if`/`elif`/`except`/loop-exit path (complexity N means N cases at most).
3. **Boundaries:** for every `x > 100`-style check test 99, 100, 101. For enums, each value plus one invalid value.
4. **Error paths:** every `raise` and every external call failing (mock the boundary, assert the behavior).
5. **Data risks** that real data can hit (catalog below).
6. **Properties:** if the code has an algebraic shape (roundtrip, idempotent normalizer, sort, parser),
   one property test replaces many examples. Only if the repo already uses Hypothesis, or the user agrees
   to add it ([property-based-testing/pbt.md](property-based-testing/pbt.md)).

Skip a case when the caller's contract makes it impossible (typed and validated upstream). Say so in the PR.

## 3. Write them well
- Put them in the existing test file for that module; reuse fixtures; same style as neighbours.
- Name = behavior: `test_classify_returns_mid_at_exactly_100`.
- Assert exact values you computed by hand, not values computed by the code under test.
- One behavior per test; table-driven (`@pytest.mark.parametrize`) for boundary lists.
- Mock only at the edge (DB, HTTP, model, clock). Never mock the function under test.
- No network, cloud, DB or cluster in unit tests. Tiny in-memory DataFrames for Spark/pandas.
- Freeze or inject time and randomness.
- More rules: [tdd/writing-good-tests.md](tdd/writing-good-tests.md).

## 4. Edge-case catalog

**Values:** empty / whitespace string; None; 0, -1, max; NaN and inf; float equality (use `pytest.approx`);
Decimal scale; unicode and case; very long input; duplicates; unsorted input; one element.

**Dates and time:** month end, Feb 29, year boundary, DST change day, naive vs aware datetimes,
UTC vs local, string formats, `now()` (inject it).

**Files and I/O:** missing, empty, huge, wrong encoding, partial write, path with spaces, permission denied,
re-run on existing output (overwrite vs append).

**Spark / SQL / pandas (data pipelines):**
- NULL in join keys (dropped by inner join), duplicate keys on either side (row explosion), no matches.
- NULL vs NaN vs empty string; `NOT IN` with NULLs; `count(col)` skips NULLs, `count(*)` doesn't.
- Empty input DataFrame (with schema) and empty partitions.
- Schema drift: missing, extra or renamed column; type change (int to string); column name case.
- Grouping on a NULL key; single group; very skewed key.
- Decimal precision and rounding; integer overflow in aggregations.
- Timestamps and session time zone; date truncation at midnight.
- Idempotency: running the job twice gives the same result (no double append).
- Late or out-of-order data; deduplication keeps the right row (deterministic ordering).
- Row order is never guaranteed: sort before comparing outputs.

**APIs, agents and LLM code (ADK, LangGraph):**
- Empty, malformed or non-JSON model output; missing fields; extra fields.
- Tool call raises or times out; retry happens once, not forever; retries are idempotent.
- Token / size limits; very long user input; prompt injection text in data.
- Non-determinism: mock the model; assert on structure, not exact wording.

**State and concurrency:** called twice, called in a different order, shared mutable state between calls,
caching returns stale data, two workers writing the same output.

## 5. Probable-bug checklist (read your diff once against this)
- Off-by-one in ranges, slicing, `<` vs `<=`.
- `None` reaching code that assumes a value; `if x:` treating 0 or "" as missing.
- Inverted condition or wrong boolean precedence (`a or b and c`).
- Mutable default argument; module-level state mutated by a function.
- Integer vs float division; float `==`; rounding half-to-even.
- Exceptions swallowed or too broad; error logged but execution continues with bad data.
- Resource not closed (file, DB cursor, Spark session in tests); missing `await`.
- Ordering assumptions about dict/set/Spark rows; unstable sort.
- String vs bytes; encoding not given.
- Retry around a non-idempotent call (double insert, double charge).
- Time zone mixing; comparing naive and aware datetimes.
- Copy vs reference (pandas `SettingWithCopy`, list aliasing).
- Wrong variable reused from an outer scope or loop (late binding in lambdas/closures).

`python <skill>/scripts/review_diff.py` catches the mechanical ones; this list is for the rest.
