# Repository Relationship Fixtures

`repository/` is committed into a temporary Git repository by the acceptance
tests. The issue names only `Service.handle`; `helper.normalize` is absent from
the issue. `config.json` supplies explicit bounds and `expected.json` declares
relevant units and the maximum conventional association hop counts. Actual
static test imports may reach the test sooner than its heuristic path.

`route-overrides.json` describes a separate Workflow `1.1.0` / Task `2.1.0` fixture generation
based on the existing [intent-planning fixtures](../intent-planning/README.md).
The test applies those exact overrides and source files before committing the
fixture. Both handlers receive relationship context while the request, exact
grounding, constraints and assertions still name only README. No production
Resource, grant, edit applier, verifier or publication route is enabled.

Run:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_repository_relationships.py -q
```

The comparison test records a `relationship_retrieval_comparison` JUnit property
when JUnit output is requested. It compares lexical file retrieval and exact
definition discovery with relationship-expanded context under the same source
ceilings. It reports relevant evidence found, omissions, unique source bytes,
source-token estimates and total serialized context tokens separately. This
demonstrates additional relevant context, not universal token savings.
