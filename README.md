# AI Agent Engineering Platform

AI Agent Engineering Platform (AEP) is a declarative, event-driven control plane for software engineering automation.

The project explores a Kubernetes-inspired architecture where AI workflows, agents, prompts, models, tools, policies, evaluations, knowledge sources, and runtime evidence are managed through explicit contracts rather than ad hoc chat sessions.

The initial MVP focuses on a GitHub-centered engineering loop:

1. Receive a GitHub Issue event.
2. Normalize the event.
3. Resolve a declarative Workflow and Task DAG.
4. Build deterministic ContextPackages.
5. Resolve Agents into ResolvedAgent runtime objects.
6. Generate a plan and patch.
7. Run validation.
8. Evaluate outputs.
9. Apply policy.
10. Open a pull request.
11. Persist execution history and GeneratedArtifacts.

## Design Principles

Repository knowledge automatically indexes Python definitions from committed revisions.
Tasks can request bounded definition evidence through the Context Builder's
`python-definitions` category; see [Python definition indexing](docs/architecture/python-definition-index.md)
for configuration, supported syntax, limits, and provenance.

Versioned Tasks can also opt into `repository-relationships` for bounded static
Python imports/references and advisory test/document neighbors. See
[bounded relationship context](docs/architecture/repository-relationships.md)
for configuration, conservative resolution, omissions, fallback and replay.
The production Resource bundle retains its existing retrieval behavior.

Opt-in KnowledgeBases can build a persistent revision-bound semantic repository
index with `aep semantic --index-file <sqlite-file> build`. The knowledge API
returns bounded advisory candidates; Agents do not query it directly. See
[semantic index operations](docs/operations/semantic-repository-index.md) for
versioned configuration, disclosure permission, inspection, and explicit retry.
Opt-in Task policies can request query-text embeddings and hybrid candidate
selection through an injected platform retriever; see
[hybrid context retrieval](docs/architecture/hybrid-context-retrieval.md).
AEP-070 remains in progress pending complete acceptance verification.

* Declarative Resources define desired AI behavior.
* Runtime objects capture observed execution state.
* Workflows orchestrate; Agents reason.
* Agents never retrieve repository knowledge directly.
* Context construction is deterministic and provenance-rich.
* Model providers are represented by Model resources, not Tools.
* Tools are non-model external capabilities governed by policy.
* GeneratedArtifacts are runtime outputs, not declarative Resources.

Agents can opt into a versioned `ModelSelectionPolicy` under
`.ai/model-selection/`. Selection evaluates Model candidates in authored order,
intersects scope restrictions, and records immutable decisions before dispatch.
Static `modelRef` behavior remains supported. See
[deterministic model selection](docs/architecture/model-selection.md) for
configuration, pricing, evidence, and replay semantics. The provider registry
supports OpenAI and OpenRouter with separate credentials and bounded retries;
see [OpenRouter operations](docs/operations/openrouter-model-provider.md).
Candidate selection and budget reservation are atomic; see
[selection and execution budgets](docs/architecture/model-selection-budgets.md)
for per-Agent priority, fallback, bounded examples, and recovery.
Inspection shows pinned selection decisions, candidate rejections, requested and
reported identities, retry usage, and reconciliation. See
[model selection inspection](docs/operations/model-selection-inspection.md) for
`show`/`explain` examples and stable JSON fields.

Issue analysis separates document conditions from explicitly requested evaluator
checks. The versioned Prompt includes worked ownership examples; see
[criterion ownership](docs/operations/issue-analysis-criterion-ownership.md) for
semantic validation failures and unsupported requirements.

Intent-grounded execution has opt-in versioned evidence contracts for intent,
grounding, scope grants, candidates, requirement results and bounded follow-up
proposals. Opt-in analysis/planning now supports these contracts through an
isolated two-Task route; production Resources retain the insertion route. See
[intent-grounded contracts](docs/architecture/intent-grounded-contracts.md) for
payload schemas, authority checks, canonical identities and historical replay.
The [planning operations guide](docs/operations/intent-grounded-planning.md)
describes route selection, grounding, requests and pre-candidate uncertainty.

## Repository Layout

```text
deploy/
  local/
  self-hosting/
  validation/
.ai/
  workspace.yaml
  events/
  workflows/
  tasks/
  agents/
  prompts/
  models/
  model-selection/
  tools/
  policies/
  evaluations/
  knowledge/
.github/
  workflows/
docs/
  prd.md
  execution-plan.md
  implementation-tasks.md
  adr/
  architecture/
  operations/
  tasks/
schemas/
  resources/
  runtime/
fixtures/
  resources/
  runtime/
skills/
  implement-aep-feature/
  review-aep-pr/
src/
  aep/
tests/
```

## Local Development

Use a repository-local virtual environment for Python development on Windows,
macOS, or Linux. This isolates local test and tooling dependencies from the host
interpreter and does not conflict with Docker; containers remain the runtime and
Tool execution isolation boundary. Python 3.12 is the pinned validation
interpreter, and newer 3.12+ interpreters are supported for development.

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev,yaml]"
python -m pytest
```

macOS or Linux:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev,yaml]"
python -m pytest
```

After running the local tests, inspect the working tree with git status --short.

`PyYAML` is installed with the base package so local `.ai/` resource files may use either YAML or JSON-compatible YAML.

Installed development package versions are captured in [requirements-dev.lock](requirements-dev.lock). Refresh it after dependency changes with `.\.venv\Scripts\python.exe -m pip list --format=freeze` on Windows PowerShell or `.venv/bin/python -m pip list --format=freeze` on macOS or Linux.

The deterministic suite runs on all three platforms. The cross-platform CI
workflow runs `pytest` on Ubuntu, macOS, and Windows with CPython 3.12. The
Docker validation gate and its published-image checks remain Linux/amd64. See
[the validation image runbook](deploy/validation/README.md) for platform
coverage and promotion commands.

## Local MVP Composition

The local composition starts the seven MVP control/execution
service adapters as separate containers. Git-backed Resources are mounted
read-only from this repository, while service readiness and future local
runtime state are externalized to the `aep-state` volume.

Windows PowerShell:

```powershell
Copy-Item deploy/local/.env.example deploy/local/.env
New-Item -ItemType Directory -Force deploy/local/secrets
Set-Content -NoNewline deploy/local/secrets/github-webhook-secret.txt "replace-with-a-random-secret"
docker compose --env-file deploy/local/.env -f deploy/local/compose.yaml up --build -d
docker compose --env-file deploy/local/.env -f deploy/local/compose.yaml ps
Invoke-RestMethod http://localhost:8081/healthz
Invoke-RestMethod http://localhost:8082/v1/resources
docker compose --env-file deploy/local/.env -f deploy/local/compose.yaml down
```

macOS or Linux:

```sh
cp deploy/local/.env.example deploy/local/.env
mkdir -p deploy/local/secrets
printf %s "replace-with-a-random-secret" > deploy/local/secrets/github-webhook-secret.txt
docker compose --env-file deploy/local/.env -f deploy/local/compose.yaml up --build -d
docker compose --env-file deploy/local/.env -f deploy/local/compose.yaml ps
curl -fsS http://localhost:8081/healthz
curl -fsS http://localhost:8082/v1/resources
docker compose --env-file deploy/local/.env -f deploy/local/compose.yaml down
```

The ports are event controller `8081`, resource controller `8082`, workflow
runtime `8083`, Agent Resolver `8084`, Context Builder `8085`, Tool Runtime
`8086`, and Evaluation Engine `8087`. Every service exposes `/healthz`; only
the Resource Controller exposes the read-only `/v1/resources` discovery
endpoint. Override the repository, Workspace, and execution-environment values
in `deploy/local/.env`. They must match the single repository-local
`.ai/workspace.yaml`, or every service fails fast. The Event Controller also
fails fast unless its GitHub webhook secret file is present and non-empty; the
other services and Resource discovery need no external credentials. The image
explicitly binds Resource validation to `/opt/aep/schemas/resources/v1`,
independently of the read-only repository mount and the installed Python
package location.

### Evaluation Regression Suites

Versioned EvaluationSuite definitions live alongside Resources and can mix
credential-free fixture cases with historical WorkflowExecution references.
Run a suite with `aep --state-file <checkpoint> eval <suite-file>`; inspect a
persisted partial or terminal result with
`aep --state-file <checkpoint> eval <evaluationsuite-run-id>`.
Case order is sorted by case ID, each case is checkpointed before the next
starts, and replay publication is disabled. Fixture cases record pinned source
and input identities, expected outcome, evaluation schema version, and optional
normalized metrics. See
[`fixtures/resources/evaluation-suite-issue-to-pr.yaml`](fixtures/resources/evaluation-suite-issue-to-pr.yaml).

Versioned AI configuration experiments compare a baseline and one or more
candidate Resource override sets against the same EvaluationSuite case list.
Run one with
`aep --state-file <checkpoint> experiment <experiment-file> --suite <suite-file>`.
The durable `ExperimentResult` links each arm to its `EvaluationSuiteRun`,
preserves case evidence, and reports absolute and relative metric differences.
Experiments disable publication. Their evidence can inform an operator's later
explicit creation and selection of a new production Resource version; the
runner never promotes or edits production configuration.

`docker compose ... down` keeps the local state volume. To intentionally reset
that recoverable local state, run the same command with `--volumes`.

## Self-Hosting Dogfood Deployment

The repository-bound dogfood profile is under `deploy/self-hosting/`. Unlike
the local topology smoke test, it requires a digest-pinned published image, an
exact detached Resource commit, durable host storage, the repository-scoped
GitHub App, webhook HMAC secret, and live Model provider credentials. It runs the image
and Resource checkout read-only, confines generated changes to durable
execution worktrees, and fails startup on identity, revision, attachment, or
working-tree drift. Workflow Runtime consumes the durable webhook outbox and
composes the checkout manager, scheduler, six production Task handlers, live
providers, and Docker validation boundary. Both Workflow Runtime and the
separately addressable Tool Runtime mount the Docker socket; only Workflow
Runtime performs the MVP end-to-end reconciliation.

Windows PowerShell:

```powershell
Copy-Item deploy/self-hosting/.env.example deploy/self-hosting/.env
docker compose --env-file deploy/self-hosting/.env -f deploy/self-hosting/compose.yaml config --quiet
docker compose --env-file deploy/self-hosting/.env -f deploy/self-hosting/compose.yaml pull
docker compose --env-file deploy/self-hosting/.env -f deploy/self-hosting/compose.yaml up -d
```

macOS or Linux:

```sh
cp deploy/self-hosting/.env.example deploy/self-hosting/.env
docker compose --env-file deploy/self-hosting/.env -f deploy/self-hosting/compose.yaml config --quiet
docker compose --env-file deploy/self-hosting/.env -f deploy/self-hosting/compose.yaml pull
docker compose --env-file deploy/self-hosting/.env -f deploy/self-hosting/compose.yaml up -d
```

Set `AEP_RESOURCE_GIT_AUTOCRLF=true` only when the pinned checkout was created
with Git's Windows CRLF normalization; macOS and Linux checkouts normally use
the default `false`.

Do not expose webhook ingress until the readiness, replay, blocked-publication,
backup, and provider checks in the
[self-hosting dogfood runbook](docs/operations/self-hosting-dogfood.md) pass.
The Windows runbook remains the canonical pilot record; macOS and Linux
operators should use the
[macOS/Linux host operations guide](docs/operations/macos-linux-host.md), which
mirrors the same gates and evidence contracts with POSIX commands.
Creating the durable emergency-disable marker rejects new deliveries and is
also rechecked at the CreatePullRequest boundary before remote mutation. The
repository implementation does not claim the controlled live pilot complete;
that requires the operator record for one real labeled issue and exactly one
open, unmerged pull request.

## Integrating A GitHub Repository

The MVP integration model is repository-bound. One AEP deployment processes
events for one configured GitHub repository and one immutable Workspace
version. An event naming an arbitrary repository does not cause AEP to clone or
onboard it. Before accepting events, the deployment must already have the
repository configuration, a revision-pinned checkout, provider credentials,
and the repository's versioned `.ai/` Resources.

> **Current implementation status:** this section defines the integration
> contract that the completed MVP must satisfy. The repository currently
> implements the underlying event, workflow, context, Agent, Tool, evaluation,
> policy, artifact, observability, and authenticated webhook-ingress components,
> plus the `AnalyzeIssue`,
> `BuildImplementationPlan`, `GeneratePatch`, `RunValidation`, and
> `EvaluateAcceptance`, and `CreatePullRequest` Task handlers and this
> repository's complete self-hosting Resource bundle. The deterministic
> end-to-end harness is available for local and CI verification. The local
> Compose stack remains a credential-free service-topology smoke test. The
> separate self-hosting profile and runbook enforce the pinned operational
> boundary; the credentialed, controlled live pilot remains an operator gate.

### 1. Add Repository-Local Resources

Commit AEP configuration to the target repository under `.ai/`. Git is the
source of truth for desired AI behavior, so every reference must name an
explicit version; floating references such as `latest` are rejected.

This repository's complete `issue-to-pr` configuration includes:

```text
.ai/
  workspace.yaml
  events/
    github-issue-created.yaml
  workflows/
    issue-to-pr.yaml
  tasks/
    analyze-issue.yaml
    build-implementation-plan.yaml
    generate-patch.yaml
    run-validation.yaml
    evaluate-acceptance.yaml
    create-pull-request.yaml
  agents/
    issue-analyzer.yaml
    planner.yaml
    code-generator.yaml
    pr-writer.yaml
  prompts/
  models/
  model-selection/
  tools/
  policies/
  evaluations/
  knowledge/
```

`workspace.yaml` binds the configuration to the exact GitHub repository:

```yaml
apiVersion: aep.dev/v1alpha1
kind: Workspace
metadata:
  name: widgets
  version: 1.0.0
spec:
  repository:
    provider: github
    owner: acme
    name: widgets
    defaultBranch: main
  resourceDiscovery:
    root: .ai
```

The Workflow must reference `Event/github-issue-created:1.0.0` and the six
Tasks in this dependency order:

```text
AnalyzeIssue
  -> BuildImplementationPlan
  -> GeneratePatch
  -> RunValidation
  -> EvaluateAcceptance
  -> CreatePullRequest
```

Tasks declare their required context, structured outputs, Agent when cognitive
work is required, Tool allowlist, Evaluations, and Policies. Agents reference
versioned Prompts and Models; model providers are Model Resources, not Tools.
Repository knowledge must be requested through the Context Builder and must
not be retrieved directly by an Agent. See `fixtures/resources/valid/` for
minimal Resource shapes and `schemas/resources/v1/` for the authoritative
contracts. Those fixtures demonstrate individual schemas; they are not a
complete ready-to-copy `issue-to-pr` Resource set. The repository-specific
bundle under `.ai/` is the reviewed source of truth for this Workspace, and
`fixtures/self-hosting/` records its deterministic expected inventory and
normalized event input.

### Version And Review The Self-Hosting Bundle

Treat a `.ai/` change like a public API change. Increment the changed
Resource's semantic version, update every reference to that exact version in
the same pull request, and never use `latest`. Review the complete reference
graph, Agent Tool allowlists, task context requirements, Policy gates,
KnowledgeBase paths, output schemas, and validation bounds before merging.
Provider credentials, webhook secrets, runtime identifiers, and generated
content remain outside Resources.

Run the bundle contract tests and the locked repository test command before
review:

```sh
python -m pytest tests/test_self_hosting_resource_bundle.py
python -m pytest
python deploy/validation/verify.py verify
```

Run the first two commands with CPython 3.12 to exercise the offline bootstrap
proof on Linux x86_64, Windows amd64, or macOS arm64/x86_64. The final command
requires a Docker-capable Linux/amd64 host and builds the validation image.

Validation starts from the separately published immutable validation image,
which includes CPython 3.12, Git, and CA certificates, and runs the repository's
`deploy/validation/offline_bootstrap.py`. Before build/test execution, the
Docker boundary checks the declared Python and Git versions inside the
network-disabled sandbox; image readiness failures are configuration evidence,
not candidate test failures. A timeout after all probes pass preserves `PASS`
readiness and is evaluated as a candidate-command timeout; incomplete probe
evidence suppresses build/test evaluations. The bootstrap installs the exact
hash-locked wheels under `deploy/validation/wheelhouse/` with `--no-index`,
installs the mounted project without dependency resolution or build isolation,
and compiles `src/` and `tests/`. The second configured command runs
`python -m pytest /workspace/tests`. Networking is disabled by the Docker Tool
boundary throughout, the writable mount is confined to the execution checkout,
and CPU, memory, timeout, and retry limits are explicit.

`deploy/validation/image.lock.json` records the consumed validation-image
digest, immutable Python base digest, pinned Debian package versions, and dated
Debian snapshot. It also records the configuration digest captured when the
published artifact was promoted and the exact production gate inputs. The checked-in verification
entrypoint rejects drift between that lock, the RunValidation Task, the
expected bundle, and the Dockerfile; builds the reviewed Dockerfile; and runs
the complete production command sequence in clean and documentation-only dirty
Linux workspaces. It independently verifies the promoted image identity and
runs the same clean/dirty suite plus both network-disabled readiness probes by
published digest. A fresh rebuild is not required to reproduce Docker's
build-created configuration metadata.
See [the validation image runbook](deploy/validation/README.md) for local,
CI, and promotion commands.

The wheelhouse includes CPython 3.12 artifacts for the Linux x86_64 validation
container and Windows amd64 and macOS arm64/x86_64 local contract proofs. Refresh it
only from `requirements-dev.lock` plus the explicitly pinned `setuptools` and
`wheel` build dependencies, update every hash in
`deploy/validation/offline-requirements.txt`, and run
`tests/test_self_hosting_resource_bundle.py`. That test verifies the complete
artifact/hash set and executes both configured commands in a fresh environment
with package indexes disabled. Its execution test skips on interpreters or
platforms that the pinned wheelhouse does not cover; run it with CPython 3.12
on a covered platform before treating it as validation evidence.

### 2. Bind AEP To The Repository

Configure every service with the same repository and Workspace identity:

```text
AEP_REPOSITORY_PROVIDER=github
AEP_REPOSITORY_OWNER=acme
AEP_REPOSITORY_NAME=widgets
AEP_WORKSPACE_NAME=widgets
AEP_WORKSPACE_VERSION=1.0.0
AEP_EXECUTION_ENVIRONMENT=production
```

Mount or synchronize the target repository at `AEP_REPOSITORY_ROOT`. Startup
fails if the configured identity differs from `.ai/workspace.yaml`. The local
Compose file currently hard-codes this repository as the read-only `/workspace`
mount; changing only `deploy/local/.env` does not switch the mounted repository.
An integration deployment must replace that mount or provide an equivalent
repository synchronization mechanism.

Resource discovery may use a read-only checkout, but patch generation requires
a separate clean, writable Git worktree for each `WorkflowExecution`. Before
execution, the repository integration must:

1. Resolve the target default-branch commit to an immutable 40-character SHA.
2. Make that exact revision available in a clean Git worktree with `origin`
   configured.
3. Assign a unique working branch to the execution.
4. Scan repository knowledge at the same revision.
5. Retain the revision on every runtime object, artifact, evaluation, and
   policy decision.

The Git Tool intentionally does not clone repositories. It accepts an existing
worktree, expected revision, and working branch, and rejects revision drift,
the wrong branch, or an unexpectedly dirty checkout.

The trusted `ExecutionCheckoutManager` implements that provisioning boundary.
It resolves the configured default branch through an injected
`RepositorySource`, verifies the recorded 40-character `WorkflowExecution`
revision, and creates a deterministic `aep/execution/<execution-hash>` branch
in a dedicated writable worktree. Its boundary metadata supplies the same
repository identity, base revision, knowledge revision, branch, and workspace
path to Repository Knowledge, Filesystem, Git, and Docker integrations. A retry
reclaims the same valid checkout; another execution receives a different path
and branch.

Operators must configure two non-overlapping durable storage roots: a trusted
bare source cache writable only by the checkout manager, and a worktree root
with one writable directory and sufficient build capacity per concurrent
`WorkflowExecution`. Source credentials are issued through
`SourceCredentialProvider` leases and injected only into Git process
environments. Do not put credentials in remote URLs or persistent Git
configuration. HTTP(S) remotes containing user information, query strings, or
fragments are rejected before any source operation.

Checkout ownership is durable state, not process memory. The local workflow
runtime initializes a transactional SQLite registry at
`AEP_STATE_ROOT/checkout-manager/registry.sqlite3`, the shared bare source cache
at `AEP_STATE_ROOT/repository-cache`, and writable checkouts at
`AEP_STATE_ROOT/execution-worktrees`. The registry uses database-enforced path
and branch uniqueness, compare-and-swap ownership, renewable leases, and
monotonic fencing tokens. Repository-cache claims use their own fencing token
so separate workers cannot clone or fetch the same cache concurrently.
Production deployments may replace SQLite through the `CheckoutRegistry`
boundary but must preserve those atomic guarantees.

Cleanup is permitted only after terminal execution evidence is durable. Clean
worktrees are removed idempotently; dirty worktrees and failed removals remain
recorded for operator recovery. After preserving or discarding useful changes,
an operator can clean the worktree and retry cleanup. Expired provisioning
claims can be recovered by a new manager worker, while live claims fail
recoverably instead of creating a second checkout. Each cache or worktree
mutation runs inside a heartbeat scope that renews and verifies both applicable
leases for the entire operation; a worker cannot be taken over merely because a
bounded Git mutation lasts longer than the base lease. A worker that resumes
after genuine takeover is fenced before it can start another mutation.
Credential and Repository Source boundary exceptions, including classified
adapter exceptions, are normalized to fixed safe diagnostics; opaque credential
values and provider messages are never copied into errors, exception cause or
context chains, formatted tracebacks, or persisted lifecycle metadata.

Production consumers are created through `CheckoutBoundOrchestration`, returned
with the checkout by `provision_orchestration`. That seam scans repository
context at the bound revision, creates Filesystem, Git, and Docker adapters from
the bound path, and canonicalizes TaskExecution and publication inputs. The
checkout branch is written to the TaskExecution `workingBranch` field consumed
by `CreatePullRequest`, so Git commit and push operations and the pull-request
head use the same branch. The seam rejects an independently supplied workspace
path, repository or knowledge revision, repository identity, branch, or
execution identity that differs from the checkout instead of allowing
downstream configuration to drift.

Repository identity remains provider-aware across this boundary: checkout and
durable Git evidence use `RepositoryIdentity.canonical`, such as
`github:owner/name`, while GitHub API requests use native `owner/name`.
The trusted publication verifier parses both forms through the checkout-owned
identity contract before checking commit and push evidence and fails closed on
malformed, unsupported, or mismatched values without calling GitHub.

### 3. Configure GitHub Delivery And Credentials

Install a GitHub App, or configure an equivalent webhook and credential
provider, on the target repository. Subscribe to the GitHub **Issues** event.
The MVP accepts only the `opened` action and normalizes it as
`github.issue.created`.

The ingress boundary must:

1. receive an `issues` webhook as JSON;
2. verify `X-Hub-Signature-256` before trusting the payload;
3. pass `X-GitHub-Delivery` as the delivery ID used for deduplication;
4. reject events whose repository identity differs from the bound Workspace;
5. call the issue-created normalizer and persist the accepted Event; and
6. submit only the first accepted delivery for Workflow resolution.

GitHub retries are deduplicated using
`github:delivery:<X-GitHub-Delivery>`. Configure the webhook URL as
`http(s)://<event-controller>/v1/webhooks/github`, content type as JSON, and
subscribe to **Issues**. Requests must include `X-Hub-Signature-256`,
`X-GitHub-Event: issues`, and a non-empty `X-GitHub-Delivery`; only the
`opened` action for the configured repository is accepted.

The Event Controller verifies HMAC-SHA256 over the raw request bytes before
decoding JSON. Inject the shared secret through
`AEP_GITHUB_WEBHOOK_SECRET_FILE` (preferred and used by Compose) or
`AEP_GITHUB_WEBHOOK_SECRET`, but never both. The default body limit is 1 MiB;
override it with `AEP_GITHUB_WEBHOOK_MAX_BODY_BYTES`.

First deliveries return `202` with `status: accepted`; authenticated replays
return `200` with `status: duplicate` and the original `eventId`.
Authentication failures return `401`, malformed or incomplete requests `400`,
unsupported or repository-mismatched deliveries `422`, oversized bodies `413`,
and transient persistence or dispatch failures `503`. GitHub may retry any
non-2xx response. The deployed adapter atomically stores the normalized Event
and one pending reconciliation request in
`<AEP_STATE_ROOT>/shared/github-webhook.sqlite3`. Replays across controller
restarts or instances return that Event without creating another outbox row;
a failed transaction is rolled back and can be retried.
Responses and redacted lifecycle evidence carry a trace ID; secrets, signature
headers, and request bodies are excluded from evidence.

The GitHub identity used by the execution environment needs the least
privileges necessary to:

* read repository metadata and issues;
* read and push repository contents/branches; and
* create pull requests.

Provide Git push credentials through the Git credential-provider boundary and
GitHub API credentials through the GitHub client boundary. Provide model
credentials through the selected Model adapter. Do not commit tokens, webhook
secrets, or provider credentials to `.ai/` Resources. Credentials should be
short-lived where the provider supports it and must remain outside Tool input,
output, logs, and GeneratedArtifact bodies.

Static OpenAI Models use the live Responses API adapter with
`spec.provider: openai`. Mount their key through `AEP_OPENAI_API_KEY_FILE` in the
AgentInvocation execution process; `AEP_OPENAI_API_URL` optionally selects a
clean HTTPS-compatible endpoint. Model identity, parameters, output-token
limit, timeout, and retry policy come only from the immutable Model Resource.
The same Resource declares request/token admission capacities. The single-worker
self-hosting runtime reserves estimated input plus the 32,000-token output
allowance, paces shared requests, honors uncapped numeric `Retry-After` minima,
and persists safe retry eligibility and normalized rate-limit evidence. Its
process-local coordinator rejects multi-worker configuration until a durable
cross-process implementation is supplied.
The single-worker coordinator atomically checkpoints safe quota deadlines below
`AEP_STATE_ROOT`, restores active windows after restart, and rechecks newer
provider throttle state before each delayed dispatch.
See the [OpenAI Model provider operator guide](docs/operations/openai-model-provider.md)
for supported configuration, safe evidence, and credential-free verification.

The provider registry also supports `spec.provider: openrouter` through the
Responses API. OpenRouter Models declare one `providerRouting.endpoint` and
structured-output capability; routing fallback is disabled. Credentials come
from `AEP_OPENROUTER_API_KEY_FILE`, and `AEP_OPENROUTER_API_URL` defaults to
`https://openrouter.ai/api/v1`. Live composition requires credentials only for
referenced providers and can dispatch both providers in one workflow. See the
[OpenRouter operator guide](docs/operations/openrouter-model-provider.md) for
request parameters, cost fidelity, failure mapping, and self-hosting configuration.
The production Agents use explicit OpenRouter selection policies and workflow/task
budgets. The single self-hosting `compose.yaml` mounts the required OpenRouter
secret using `AEP_OPENROUTER_API_KEY_FILE` and retains the OpenAI secret. The unused static OpenAI Model remains available.

On self-hosting host bind mounts, Resource checkout verification uses the host
checkout's configured line-ending normalization and read-only, lock-free Git
probes with a bounded 60-second timeout. This avoids false dirty or transient
startup failures under concurrent container checks without allowing actual
tracked or untracked changes. Windows checkouts created with
`core.autocrlf=true` must set `AEP_RESOURCE_GIT_AUTOCRLF=true`; macOS and Linux
checkouts normally use `false`. A host-clean checkout that appears dirty only
inside Docker usually indicates this setting differs; correct the active `.env`
and recreate containers with `docker compose ... up -d` so it takes effect.
The shared container image runs the copied `/opt/aep/src` tree so its
source-relative runtime validators resolve the matching `/opt/aep/schemas`
bundle included in the same immutable image.

OpenAI and OpenRouter Agent output schemas are recursively checked against the strict
Structured Outputs subset while Resources load and again before provider quota
admission. Every nested object must be closed with `additionalProperties: false`
and require every declared property. Optional values remain required fields and
use a nullable `anyOf` branch; the complete AEP schema is still applied after
generation.
For the deployed Responses API / `gpt-5` contract, discriminators use typed
singleton enums; `const` is rejected before admission. Exact projected
self-hosting schemas are audited against one reviewed keyword matrix.

The concrete repository-bound provider uses GitHub App installation tokens for
both API calls and ephemeral Git askpass leases. It performs duplicate-PR
reconciliation before creation, caches tokens only until their refresh window,
and exposes secret-free App/installation and askpass-executable readiness
diagnostics. Askpass binds to the running service's absolute Python executable,
runs with no inherited `PATH`, proxy, home, or Git configuration, and is
preflighted before push enters the remote-mutation boundary. See the
[GitHub App operator guide](docs/operations/github-app.md) for exact webhook
subscription, least-privilege permissions, runtime inputs, installation, and
key-rotation procedures.

### 4. Process The Issue Into A Pull Request

For an accepted event, the controllers perform the following bounded flow:

1. Resolve the explicitly versioned `issue-to-pr` Workflow and deterministic
   Task DAG.
2. Create one idempotent `WorkflowExecution` bound to the Event, repository
   revision, knowledge snapshot, and trace.
3. Build provenance-rich `ContextPackages` from each Task's explicit input
   budget and optional-context policy; bounded relevance queries and
   cross-category deduplication keep repository evidence compact. Agents
   receive these packages and cannot query the repository directly.
4. Analyze the issue and persist a schema-valid `ISSUE_ANALYSIS` artifact.
5. Build and persist a schema-valid `IMPLEMENTATION_PLAN` artifact.
6. Authorize scoped Filesystem and Git capabilities, generate changes in the
   execution worktree, persist a content-addressed patch, and verify that it
   applies and changes only allowed paths.
7. Authorize Docker execution, run the configured build and test commands with
   networking disabled, and persist separate build and test evidence.
8. Aggregate required artifacts and EvaluationResults without an LLM and fail
   closed if evidence is missing, failed, or from another revision.
9. Evaluate Publication Policy before any Git mutation. Its canonical evidence
   summary contains `patchGenerated`, `validationRan`,
   `requiredArtifactsPresent`, `requiredEvaluationsPresent`,
   `allRequiredEvaluationsPassed`, `noPriorPolicyViolation`, and `failures`.
   Every boolean must be true and `failures` empty for the self-hosting
   `github.create_pr` rule to match. Then separately authorize `git.push` and
   `github.create_pr` through Pre-Execution Capability Policy.
10. Push the execution branch, create one idempotent pull request against the
    configured default branch, link the triggering issue, and include the plan
    and validation summary. The MVP never merges the pull request.

A denial, missing approval, failed patch check, failed build or test, stale
revision, or incomplete evidence stops publication. Retrying a GitHub delivery
or external operation must reuse persisted identity and evidence rather than
creating another WorkflowExecution, branch mutation, or pull request.

### 5. Verify The Integration

Before enabling a real webhook, verify the deployment in this order:

1. Start every service and require `/healthz` to report the same repository and
   Workspace identity.
2. Query the Resource Controller's `/v1/resources` endpoint and confirm that it
   discovers the Workspace, Event, Workflow, all six Tasks, four Agents, and
   every referenced Prompt, Model, Tool, Policy, Evaluation, and KnowledgeBase.
3. Scan a known repository revision and confirm the knowledge snapshot records
   that exact SHA.
4. Replay `fixtures/github/issue-created.json` through the authenticated ingress
   with a fixed delivery ID, then replay it again and confirm deduplication.
5. Run the deterministic end-to-end harness with fake model and GitHub clients;
   confirm all TaskExecutions, GeneratedArtifacts, EvaluationResults,
   PolicyDecisions, lifecycle events, and the final PR URL.
6. Exercise at least one blocked-publication path, such as a failed test or
   denied `github.create_pr`, and confirm that no branch is pushed and no pull
   request is created.

The deterministic harness, authenticated webhook ingress, execution checkout,
GitHub App integration, live Model adapter, and pinned dogfood deployment
profile and reconciliation consumer are implemented. Runtime objects are
atomically checkpointed under `AEP_STATE_ROOT/runtime` with a cross-process
single-writer fence and collision-safe fsync/replace protocol, artifact bodies use a
filesystem content-addressed store, and accepted outbox rows are retired only
after terminal workflow evidence. AEP-043 remains in progress until an
authorized operator completes and records the credentialed live pilot.

### Inspecting Execution Evidence

The installed `aep` command inspects the durable runtime checkpoint without
starting a worker or materializing artifact bodies. Inspection reads redact
prompt, source, event, Tool input/output, and artifact content by default.
Issue-derived definition identifiers, ambiguity labels, and matching selection
reasons are also redacted from retrieval reports during normal inspection;
`--unsafe-debug` is an explicit, controlled local-investigation switch.
`aep replay`, `aep eval`, `aep experiment`, and `aep approvals decide` are the
explicit commands that create new evidence or mutate durable state.

Install the repository package into the local virtual environment to register
the `aep` command:

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,yaml]"
.\.venv\Scripts\aep.exe --help
```

macOS or Linux:

```sh
.venv/bin/python -m pip install -e ".[dev,yaml]"
.venv/bin/aep --help
```

After activating the virtual environment, `aep --help` is available directly
on `PATH`.

```sh
aep --output json executions list
aep --output json executions list --status FAILED
aep --output json executions show workflowexecution-...
aep explain workflowexecution-...
aep contexts show contextpackage-...
aep artifacts show generatedartifact-...
aep policy-decisions show policydecision-...
aep approvals list --status PENDING
aep approvals show approval-...
aep approvals decide approval-... --actor alice --decision APPROVED \
  --reason "Reviewed target, revision, and digest."
aep replay workflowexecution-...
aep replay workflowexecution-... --override Prompt:planner:2.0.0
```

By default the checkpoint is `$AEP_STATE_ROOT/runtime/objects.json` (Windows
PowerShell: `$env:AEP_STATE_ROOT/runtime/objects.json`); its
sibling writer fence is managed automatically and should not be shared with a
second active runtime writer. Use
`--state-file <path>` for an offline backup. `aep executions list` discovers
execution IDs in creation order and optionally filters by runtime status.
`aep executions show` traces the Workflow, revision, task DAG, elapsed time,
and linked evidence. `aep explain`
uses deterministic runtime evidence, prioritizing pending approvals, policy
denials, failed evaluations, and failed Tasks rather than generating text with
a model. Drill-down families are `tasks`, `contexts`, `invocations`,
`artifacts`, `evaluations`, `policy-decisions`, and `approvals`, each followed
by `show <immutable-id>`. `approvals` additionally supports
`list [--status <status>]` and `decide <id> --actor <identity>
--decision APPROVED|REJECTED --reason <text> [--digest <sha256>]`; see
[the approval-gate operator guide](docs/operations/approval-gates.md).

To trace an issue-to-PR run, start with `aep executions list`, select the
WorkflowExecution whose `eventId` corresponds to the normalized Event, and run
`aep executions show <id>`. Follow each task's attached ContextPackage,
invocation, artifact, and EvaluationResult IDs, then inspect the final
`PolicyDecision` ID before treating publication as authorized. `aep explain
<id>` identifies the decisive terminal evidence. The CLI never renders an Event
body by default; use the persisted Event ID only as the correlation key.

`aep replay <id>` writes a new durable WorkflowExecution with an explicit
source link. It preserves the source repository revision and immutable
Resource references, rejects missing historical provenance, and never changes
the source record. `--override Kind:name:version` accepts explicit versions
for Agent, Prompt, Model, Evaluation, or Policy resources; repeat the option
for multiple overrides. Replay dispatch uses the configured self-hosted runtime
and exact source revision. Publication is disabled by default;
`--publication` enables the normal capability and publication policy checks.
`--plan-only` explicitly creates a pending replay record without dispatching
Tasks. The replay command displays the persisted execution after dispatch,
including its final status, elapsed time, and linked Tasks, just like
`aep executions show <id>`. A plan-only replay shows `PENDING`, `not started`,
and no Tasks. Exact replay reuses historical ContextPackages by default;
`--context rebuild` reconstructs each package and checks its stable input
identity before invoking the Agent. Model-provider outputs may still vary
across calls, provider versions, and nondeterministic sampling, so later
rebuilt contexts can fail their identity check after an earlier model output
changes.

AEP-062 adds first-class execution budgets. Workflow, Task, and Agent
Resources accept positive bounded limits for `maxModelInvocations`,
`maxInputTokens`, `maxOutputTokens`, `maxElapsedMs`, and optional
`maxCostUsd`. The runtime intersects every applicable scope, persists a
durable reservation before dispatch, clamps the provider output allowance to
the remaining aggregate budget, and reconciles actual provider usage after the
invocation. A WorkflowExecution may carry a narrowing execution-level override;
a replay starts a new ledger. Context input budgets remain independent from
aggregate token budgets. `aep executions show` renders configured, consumed,
reserved, and remaining amounts, and `aep explain` reports `BUDGET_BLOCKED`
with the responsible Task, dimension, scope, and Resource. See
[Execution Budgets](docs/architecture/workflow-runtime.md#81-execution-budgets)
for bounded issue-to-PR and evaluation-suite examples.

## Key Documents

* [Product Requirements](docs/prd.md)
* [Architecture Overview](docs/architecture/overview.md)
* [Runtime Object Model](docs/adr/ADR-002-runtime-object-model.md)
* [MVP Vertical Slice](docs/adr/ADR-003-mvp-vertical-slice.md)
* [Self-Hosting Repository Integration](docs/adr/ADR-004-self-hosting-repository-integration.md)
* [Post-MVP Platform Evolution](docs/adr/ADR-005-post-mvp-platform-evolution.md)
* [Distributed Execution And Shared Artifacts](docs/adr/ADR-006-distributed-execution-and-shared-artifacts.md)
* [Repository Registration And Multi-Repository Isolation](docs/adr/ADR-007-repository-registration-and-multi-repository-isolation.md)
* [Small-Scale Deployment On Hetzner](docs/adr/ADR-008-hetzner-postgresql-r2-small-scale.md)
* [Distributed Execution Architecture](docs/architecture/distributed-execution.md)
* [Repository Registration Architecture](docs/architecture/repository-registration.md)
* [Small-Scale Deployment Architecture](docs/architecture/small-scale-deployment.md)
* [Structured Observability](docs/architecture/observability.md)
* [Execution Plan](docs/execution-plan.md)
* [GitHub App Provider Operations](docs/operations/github-app.md)
* [Approval Gate Operations](docs/operations/approval-gates.md)
* [OpenAI Model Provider Operations](docs/operations/openai-model-provider.md)
* [OpenRouter Model Provider Operations](docs/operations/openrouter-model-provider.md)
* [Self-Hosting Dogfood Runbook](docs/operations/self-hosting-dogfood.md)
* [macOS/Linux Host Operations](docs/operations/macos-linux-host.md)
* [Validation Image Runbook](deploy/validation/README.md)
* [Implementation Tasks](docs/implementation-tasks.md)

## Current Status

This repository is in active MVP implementation. The declarative and runtime
contracts are established, and 71 of the 94 implementation tasks are complete.

The accepted [intent-grounded execution design](docs/architecture/intent-grounded-execution.md)
separates intent, context, edit authority and candidate verification. AEP-085's
evidence contracts and AEP-086's opt-in grounded analysis/planning are complete.
AEP-087's opt-in bounded relationship context is also complete. AEP-088 through
AEP-094 remain Not Started; their target design retains hard safety boundaries
while adding scope, editing, verification
and correction/publication control. See [ADR-009](docs/adr/ADR-009-intent-grounded-execution.md).
Current production behavior and historical evidence remain unchanged. Existing
curated KnowledgeBase paths cover these README, architecture, ADR and task sources;
no source configuration change or manual derived-knowledge edit is required.

The implementation plan is split into independent task files under [docs/tasks](docs/tasks/). Each task includes context, dependencies, deliverable, and acceptance criteria.

Task status is tracked in [docs/execution-plan.md](docs/execution-plan.md).

The post-MVP roadmap extends the proven issue-to-PR control loop without
changing its completion boundary. It includes deterministic execution
inspection, replay and resume, artifact-bound human approvals, first-class
budgets, AI-regression suites and versioned experiments, symbol-aware and
semantic repository knowledge, hybrid candidate retrieval, a pull-request
review workflow, and governed GitHub Actions evidence. These increments are
tracked by AEP-056 through AEP-065 and AEP-069 through AEP-070 and are organized
in [ADR-005](docs/adr/ADR-005-post-mvp-platform-evolution.md).

Further target designs are proposed but not yet implemented:
[ADR-006](docs/adr/ADR-006-distributed-execution-and-shared-artifacts.md)
defines multi-machine execution with shared artifact and evidence storage, and
[ADR-007](docs/adr/ADR-007-repository-registration-and-multi-repository-isolation.md)
defines explicit registration and isolation for additional repositories. Their
architecture is described in [Distributed Execution](docs/architecture/distributed-execution.md)
and [Repository Registration](docs/architecture/repository-registration.md).
[ADR-008](docs/adr/ADR-008-hetzner-postgresql-r2-small-scale.md) selects the
first small-scale production-like profile: Hetzner Cloud with PostgreSQL and
Cloudflare R2, described in
[Small-Scale Deployment](docs/architecture/small-scale-deployment.md).
AEP-073 through AEP-078 track the first small-scale profile, and AEP-079 and
AEP-080 track repository registration and multi-registration isolation. These
tasks are Not Started; the current single-host, single-repository deployment
remains authoritative.

AEP-059 approval gates are implemented. Versioned reviewer declarations,
durable request and decision evidence, canonical
action/target/revision/artifact binding, stale-request rejection, authorized
approval and rejection recording, scheduler wake-up, and AEP-056 inspection are
available. Operators find pending requests with `aep approvals list --status
PENDING` and record a decision with `aep approvals decide`; see the
[approval-gate operator guide](docs/operations/approval-gates.md). A gated
TaskExecution remains durably `AWAITING_APPROVAL`, the owning WorkflowExecution
remains `RUNNING` so reconciliation can resume it after a valid decision, and a
rejected or expired wait becomes a non-retryable `POLICY` failure.

AEP-066 tracks the issue #88 GeneratePatch remediation: localized
preimage-bound edit operations, server-derived region-local anchor matching,
deterministic preservation evidence,
consistent multiline-insertion checks, retained non-publishable rejected
artifacts, and explicit pass, review-required, or reject dispositions. Accidental
unrelated deletion remains fail-closed; an explicitly authorized risky rewrite
may proceed only through artifact-bound human approval.

AEP-071 tracks durable runtime checkpoint and audit-event recovery for the
self-hosted workflow worker. It preserves fail-closed dispatch while making
checkpoint failures safely diagnosable and idempotently recoverable across
restart.

Structural insertions use the same canonical logical-line comparison during
application, reconciliation, and patch evaluation. Newline transport variants
are accepted, while indentation and line boundaries remain exact. A localized
anchor is one complete logical line without its LF or CRLF terminator; the
control plane resolves `before` and `after` offsets, supplies the required line
boundary, preserves the target line-ending convention and final-newline state,
and rejects substring or inline anchors before a patch is created.

AEP-067 extends that contract: localized-edit authority is derived server-side
from immutable planning evidence. Model region labels are not authorization;
the persisted operation evidence records the trusted selector, selection, and
resolved span separately from any legacy diagnostic label. The strict model
shape uses nullable `regionId`, while the runtime records whole-file authority
with an explicit server-derived `WHOLE_FILE` selector. Diagnostic labels are
bounded identifiers and cannot persist arbitrary model-copied source text.

Implemented foundations currently include:

* Resource and runtime-object JSON Schemas, fixtures, and validation.
* Repository-local Resource loading with immutable version enforcement.
* A complete self-hosting `.ai/` bundle for the six-Task `issue-to-pr`
  Workflow, with deterministic inventory, resolution, DAG, knowledge,
  validation, and policy-gate tests.
* In-memory runtime persistence, idempotent claims, and immutable terminal evidence.
* GitHub issue-created event normalization and deduplication.
* Deterministic Event-to-Workflow resolution with explicit versioned references.
* Deterministic Task DAG resolution with dependency metadata and parallel-ready groups.
* Retry-safe Workflow scheduling with dependency blocking, numbered attempts,
  provider-neutral Task executors, and append-only lifecycle events.
* Provider-neutral structured lifecycle logging with shared trace correlation,
  service-boundary propagation, Resource/revision fields, and recursive secret
  and artifact-body redaction.
* Stateless Agent resolution into immutable, execution-scoped ResolvedAgent
  inputs with explicit Prompt, Model, non-model Tool, and Policy versions.
* Bounded AgentInvocation coordination with deterministic Prompt and
  ContextPackage assembly, provider evidence, and structured-output validation.
* Idempotent WorkflowExecution trace-root creation with provenance events.
* TaskExecution lifecycle and retry semantics.
* Provider-neutral ModelInvocation and Tool Runtime contracts, including
  provider-aware Model admission pacing, coordinated retry eligibility, and
  safe rate-limit diagnostics.
* Deterministic pre-execution capability policy with persisted decisions.
* Workspace-confined Filesystem Tool reads and policy-authorized writes with
  trusted control-plane reads, race-safe handle confinement, and idempotent
  persisted invocation evidence.
* Repository-bound Git Tool operations for branch creation, status, diff,
  policy-authorized publication commit, and push through an injected isolated sandbox with
  short-lived credentials, explicit remote-mutation state, and redacted command
  evidence.
* Policy-gated, workspace-scoped Docker validation with digest-pinned images,
  disabled networking, bounded execution, and per-command execution evidence.
* Deterministic build and test evaluation with separate immutable outcomes,
  durations, logs addresses, and timeout or missing-output evidence.
* A policy-gated GitHub Tool adapter for issue reads and pull-request creation.
* Deterministic JSON Schema evaluation.
* Deterministic patch applicability and allowed-path evaluation with immutable
  changed-file and Git diagnostic evidence.
* Deterministic Publication Policy with fail-closed evidence checks,
  restrictive versioned-rule composition, and immutable explainable decisions.
* AnalyzeIssue Task handling that composes ContextPackage construction,
  versioned Agent resolution, bounded model invocation, schema Evaluation, and
  immutable `ISSUE_ANALYSIS` GeneratedArtifact publication.
* BuildImplementationPlan Task handling that consumes the successful prior
  issue analysis through deterministic ContextPackage construction, invokes
  the versioned Planner, validates every required plan section, and publishes
  an immutable `IMPLEMENTATION_PLAN` GeneratedArtifact without checkout writes.
* Revision-bound repository scanning and repository-knowledge queries.
* Non-cognitive RunValidation Task handling with versioned Docker configuration,
  retry-safe ToolInvocation evidence, separate build/test outcomes, and an
  immutable validation report for pass and failure paths.
* Non-cognitive EvaluateAcceptance Task handling that walks prior execution
  evidence, verifies artifact and evaluation completeness, identity,
  provenance, revision, and outcomes, and persists an immutable final summary.
* Policy-gated CreatePullRequest Task handling that consumes accepted evidence,
  commits the accepted working-tree patch, binds and pushes the resulting head,
  authorizes Git push and GitHub PR creation separately, prevents duplicate
  provider mutations, and persists the PR description, URL, provider identity,
  and trace evidence.
* Immutable GeneratedArtifact metadata with content-addressed content storage.
* Deterministic, budget-aware ContextPackage construction with Task-level input
  limits, bounded relevance retrieval, cross-category source-slice
  deduplication, safe category accounting, and provenance for repository
  knowledge, Resources, events, policies, and prior artifacts.
* Revision-bound GeneratePatch editable-target context with exact UTF-8
  preimages, digest-bound model replacements, mandatory planned-file
  dispositions, explicit absent preimages for planned creations, and
  plan-authorized destructive-change evidence. Candidate-file
  discovery remains bounded metadata for analysis and planning.
* Deterministic planning-evidence predicate, inspection-budget, and reconciliation contract
  primitives bind path decisions to a repository revision and content digest.
  The trusted Context Builder evaluates bounded predicates derived by the
  evaluated issue analysis; exact paths bypass relevance ranking and bounded
  prefixes fail rather than truncate. Exact absent paths carry revision-bound
  empty-preimage evidence for planned file creation. Model-declared byte values
  are diagnostic hints; versioned Task configuration supplies per-file,
  aggregate, and structured-status scan ceilings. Inspection bytes are separate
  from serialized ContextPackage tokens. BuildImplementationPlan publishes only
  evidence-classified path sets, and
  GeneratePatch persists reconciliation before applying effective dispositions;
  late no-change proves exact required insertions, while authorized deletes use
  an explicit absent-file post-state.
  Patch, acceptance, and publication gates consume both patch and reconciliation
  EvaluationResults.
* Authenticated, repository-bound GitHub issue webhook ingress with shared-store
  deduplication, an atomic durable reconciliation outbox, restart-safe replay,
  and redacted lifecycle evidence.
* Local composition of the seven MVP service boundaries with
  explicit ports, health checks, one repository and Workspace, and externalized
  local persistence.
* Trusted, revision-bound execution-checkout provisioning with provider-neutral
  repository sources and credential leases, atomic execution ownership,
  isolated deterministic branches, and evidence-gated cleanup and recovery.
* A repository-bound GitHub App provider with renewable installation-token
  caching, live issue/PR REST operations, duplicate reconciliation, scoped Git
  credential leases, absolute-interpreter askpass preflight, stable provider
  failures, and secret-free readiness.


The repository now aligns `publication-evidence:1.1.0` with the canonical
runtime evidence contract through `create-pull-request:1.2.0` and
`issue-to-pr:1.39.0`. Credential-free local and source/published exact-image
verification pass. The subsequent live run passed validation, acceptance, and
Publication Policy but exposed AEP-049 at authenticated push. The corrected
helper now uses the running service's verified absolute interpreter, private
one-operation lease directories, minimal-environment startup preflight, and
pre-/post-mutation failure separation. Remaining work includes finishing
model-rate-limit verification, publishing this corrected immutable generation,
and then resuming the controlled live dogfood pilot. AEP-047's
automated clean and dirty source-built and exact-published-image gates pass
locally and on the clean Linux CI worker, and the latest MTP-10 run recorded
passing build, repository-test, acceptance, and publication-policy evidence
before authenticated Git push failed at askpass startup. See
[ADR-004](docs/adr/ADR-004-self-hosting-repository-integration.md) for the
repository-bound, generational self-hosting decision.

Repository-specific agent workflows live under [skills/](skills/):

* `implement-aep-feature` implements tasks from their contracts and acceptance criteria.
* `review-aep-pr` independently reviews implementations, local diffs, and pull requests.

## MVP Scope

The first vertical slice targets one repository, one workspace, one workflow, and one GitHub event type: `github.issue.created`.

The MVP intentionally excludes pull request merge, deployment, multi-tenant authentication, multi-repository workflows, workflow generation, and LLM-as-judge evaluation.

## License

See [LICENSE](LICENSE).
