# Codex Development Workflow

Engineering packaging follows [controlled build inputs](BUILD_INPUTS.md): use
complete hash locks, retain both architecture inventories/smoke results, and
verify source-bound base/runtime evidence before publication. Historical
artifacts retain their original contracts. Packaging changes still require an
authorized release transition; passing checks never authorize republishing an
existing version.

Repository policy lives in [`../AGENTS.md`](../AGENTS.md). This guide is the
operator playbook for applying that policy locally or remotely.

Codex in the ChatGPT desktop app supports
[local environments](https://learn.chatgpt.com/docs/environments/local-environment)
with worktree setup scripts and reusable actions. Configure them in the app;
Codex stores the generated configuration in the repository-root `.codex/`
folder, where it can be checked in and shared. This repository does not
currently supply that configuration, so use the explicit, testable commands
below.

## Instruction Discovery

Codex builds its instruction chain from the project root through the session's
current working directory. Opening a session at the repository root reliably
loads the root `AGENTS.md`, but a root session does not automatically load a
nested instruction file merely because it later reads or edits a file in that
subtree. Before specialized work from a root session, explicitly read the
applicable nested file mapped in the root **Subtree Instructions** section into
the task context and follow it.

Starting a session with its current working directory inside a subtree can
include the applicable nested instructions in the normal discovery chain from
the project root to that current directory. Do not rely on file-edit location
alone to activate nested guidance. This rule applies equally to Desktop keyboard
work, CLI or IDE work, connected-host Remote or mobile work, and Codex cloud work
when the environment starts at the repository root.

### Verify the project entry point

Start a fresh coding/review session in the intended task worktree. Record its
path, branch or detached state, HEAD, intended base, and the root/nested
instruction files actually loaded. After an authorized fetch, compare:

```sh
git status --short --branch
git rev-parse HEAD
git rev-parse HEAD:AGENTS.md
git rev-parse origin/main:AGENTS.md
```

Different instruction blobs require an explanation, not an automatic reset:
historical investigation or an instruction-changing PR can legitimately differ.
Inspect relevant nested files and any user-level override separately. Fetching
updates `origin/main`; it does not update checkout files or rebuild an existing
session's instruction chain. Begin a fresh session in the deliberate current
worktree when the old entry point supplies unintended historical policy. Preserve
unrelated branches, worktrees, commits and uncommitted changes.

Check that the loaded root includes the owner-direction/ADR-022, independent
review and Ready contracts intended for the task. Reading current-main policy
explicitly can inform a review, but does not prove the default desktop entry
point was repaired. Record that local operational check separately from a
repository documentation correction.

## Home Assistant source authority

Before making or reviewing a claim about Home Assistant semantics, browser
frontend or dashboard behavior, a delegated `ha-mcp` contract, MCP protocol or
pinned-SDK behavior, webhook and Home Assistant Cloud transport ownership,
Supervisor behavior, Engineering container construction or provenance, or the
HAOS platform, use the boundary-specific hierarchy in
[`ADR-021`](architecture/ADR-021-HOME-ASSISTANT-SOURCE-AUTHORITY.md). Record the
exact upstream repository, tag or commit, relevant paths, and supported-version
relationship in review evidence. Moving branches, documentation examples, and
skills are useful discovery or guidance, but they do not replace exact source or
executable validation.

## GitHub Actions runtime

The workflow actions below explicitly use Node 24. All references remain full
commit pins; release names in comments are review aids, not floating authority.
Node 24 actions require Actions Runner 2.327.1 or later. The current workflows
use GitHub-hosted runners; verify the actual runner version in candidate CI.

| Action | Reviewed release | Immutable commit |
| --- | --- | --- |
| `actions/checkout` | v5.1.0 | [`fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09`](https://github.com/actions/checkout/blob/fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09/action.yml) |
| `actions/setup-python` | v6.3.0 | [`ece7cb06caefa5fff74198d8649806c4678c61a1`](https://github.com/actions/setup-python/blob/ece7cb06caefa5fff74198d8649806c4678c61a1/action.yml) |
| `actions/upload-artifact` | v6.0.0 | [`b7c566a772e6b6bfb58ed0dc250532a479d7789f`](https://github.com/actions/upload-artifact/blob/b7c566a772e6b6bfb58ed0dc250532a479d7789f/action.yml) |
| `docker/setup-qemu-action` | v4.4.0 | [`99012661954931238ded8c8b007157a8430204e1`](https://github.com/docker/setup-qemu-action/blob/99012661954931238ded8c8b007157a8430204e1/action.yml) |
| `docker/setup-buildx-action` | v4.4.1 | [`f87e5991a6d7451dcb8d9637bfbc97413f497069`](https://github.com/docker/setup-buildx-action/blob/f87e5991a6d7451dcb8d9637bfbc97413f497069/action.yml) |
| `docker/login-action` | v4.6.0 | [`dbcb813823bdd20940b903addbd779551569679f`](https://github.com/docker/login-action/blob/dbcb813823bdd20940b903addbd779551569679f/action.yml) |
| `docker/build-push-action` | v7.4.0 | [`c3c9e263c25d99ce0380d002d59b67737d91b0dc`](https://github.com/docker/build-push-action/blob/c3c9e263c25d99ce0380d002d59b67737d91b0dc/action.yml) |

These are scoped compatibility selections, not a blanket upgrade to every newest
major. Checkout v5.1 retains the existing credential-storage model and includes
the upstream fork-checkout guard; no workflow opts out of that guard. Existing
trusted base/release refs and `persist-credentials` choices remain unchanged.
Setup-python v6.3 preserves the configured Python/cache inputs; optional package
installation inputs are unused. Upload-artifact v6 explicitly selects Node 24
while retaining the ZIP contract consumed by handoff verification. Artifact
names, paths, retention, hidden-file policy and missing-file failures are unchanged.

The Docker actions retain the configured GHCR login, local build context,
push-by-digest output, SBOM and maximum provenance. Removed Buildx inputs
`install`, `config`, `config-inline` and legacy outputs `endpoint`, `status`,
`flags` are unused. Removed build-push summary/export environment aliases are
also unused. QEMU's optional emulator reset remains disabled. The selected
Docker releases include scoped-credential path and metadata-log fixes. Their
existing builder/image defaults are not new immutable build-input guarantees.

For future refreshes, inspect exact upstream metadata, release notes and relevant
source changes before changing pins. Run the existing checkout/permission,
artifact/handoff, publication/refusal and recovery tests, then candidate CI and
independent workflow/security review. Ordinary CI exercises checkout, Python,
artifact upload, QEMU and Buildx; it does not prove a new production registry
login or publication. Do not publish a release merely to test a maintenance PR.
Keep publication eligibility/scheduling changes separate from action updates.

## Keyboard Workflow

1. Open the repository or a clean Codex-managed worktree. Use one worktree and
   one chat per logical pull request. Before working in Engineering runtime,
   tests, or workflow files, read the corresponding nested `AGENTS.md` listed in
   the root **Subtree Instructions** section.
2. Fetch `origin` when authorized, then run:

   ```powershell
   python scripts/codex-context.py --format markdown
   ```

3. Confirm the exact `origin/main` base, HEAD, branch, worktree state, stable and
   Engineering versions, staged version, and derived tool-count expectations.
   For deployment of the advertised version, require `documents` resolution to
   be `exact` and `documents.active_acceptance_document` to be known. For
   promotion of a declared next version, require `staged_release.documents`
   resolution to be `exact` and its `active_acceptance_document` to be known.
   A `missing`, `partial`, `unsupported`, or unknown result is a stop condition.
   Historical references cannot authorize current acceptance, and release notes
   are not acceptance instructions. Also stop if the base moved unexpectedly or
   the context reports an unexplained inconsistency.
4. Inspect before editing. During implementation run a supported focused area,
   for example:

   ```powershell
   .\scripts\check.ps1 -Tier Fast -Area Workflow
   .\scripts\check.ps1 -Tier Fast -TestTarget tests.test_readonly_upstream_gateway
   ```

   Use an explicit test target for source areas outside the documented workflow
   areas; bounded inference stops instead of guessing when a path has no safe
   mapping.

5. Review `git diff`, `git diff --cached`, and the base-to-HEAD diff. Resolve
   security-boundary, compatibility, and unsupported-evidence concerns.
6. Before pushing, run one of:

   ```powershell
   .\scripts\check.ps1 -Tier Full
   .\scripts\check.ps1 -Tier Evidence
   ```

   `-Tier Evidence` runs the full local gate and writes schema-v2 validation
   evidence. It does not generate a PR draft; `scripts/pr-evidence.py` is the
   separate bounded PR-draft generator.

   Both tiers run the complete unittest suite in one process by default. On a
   quiet multi-core host, `-Parallel <1-4>` opts in to the sharded local run
   described in **Local sharded unit tests** below, for example
   `.\scripts\check.ps1 -Tier Evidence -Parallel 4`.

   Evidence also runs the HAMCP-738 event-loop block probe
   (`tests/test_hamcp738_loop_block_probe.py`) as its own step after the unit
   suite, alone, in every mode including `-ReuseCiRun`; the suite itself never
   runs it. The step sets `HAMCP738_LOOP_BLOCK_PROBE=1` and a fresh
   `HAMCP738_LOOP_BLOCK_PROBE_NONCE`. `Verify HAMCP-738 probe report` then fails
   Evidence unless `.artifacts/hamcp738-loop-block.json` was written by that run
   (the nonce matches) for the Evidence head and measured at least one path, so
   a skipped or missing probe cannot pass silently. It then runs the probe's own
   fail decision on the report (`python -m tests.test_hamcp738_loop_block_probe
   --verify-report <report>`, which calls `probe_failures`), so a bounded path
   over 1,000 ms or over its count bound fails Evidence even if the probe test
   stopped asserting it. `scripts/pr-evidence.py` requires both steps in a
   passed Evidence record.

   If the external task explicitly names a protected file or subtree, declare
   that exact repository-relative scope on any tier, for example:

   ```powershell
   .\scripts\check.ps1 -Tier Full -AuthorizedProtectedPath 'hass_mcp_engineering_beta/ha_mcp_engineering/provider.py'
   ```

   Directory declarations must end in `/`. Pass a PowerShell array for multiple
   paths:

   ```powershell
   .\scripts\check.ps1 -Tier Full -AuthorizedProtectedPath @(
       'hass_mcp_admin/example.py',
       '.github/workflows/ci.yml'
   )
   ```

   The wrapper rejects unmatched, unused, absolute, parent-relative, and wildcard
   declarations. This parameter records bounded task scope for human review; it
   does not grant authorization or waive tests, review, release, or deployment
   restrictions.

   The protected-path preflight, changed-file inference and Evidence compare
   against one base reference. An explicit `-BaseRef` always wins. Without one,
   the "Verify base reference" step chooses the base in this order and prints
   which one it chose and why:

   1. The base of the open pull request whose head is the current branch, from
      `gh pr view <branch> --repo github.com/<owner>/<repo> --json number,state,baseRefName,headRefName,isCrossRepository,url`
      (prompts disabled, 10-second limit). The repository is the one this
      worktree's `origin` URL names, and an inherited `GH_REPO` is not passed to
      gh, so a same-named branch in another repository cannot supply the base.
      A base of `release/2.6.0` becomes `origin/release/2.6.0`. It must already
      exist locally; the wrapper never fetches, so fetch it or pass `-BaseRef`.
      An answer for another repository, another branch or a fork, or with an
      unusable number, state or base name, fails the preflight instead of being
      trusted or ignored.
   2. If gh is not on PATH, `origin` is not a github.com repository URL
      (`https://github.com/<owner>/<repo>`, `git@github.com:<owner>/<repo>` or
      `ssh://git@github.com/<owner>/<repo>`, with or without `.git`), or gh is
      not authenticated, is offline, does not answer in time, or finds no open
      pull request: the branch upstream, but only when
      it is `origin/main` or an `origin/release/*` branch other than the
      branch's own remote copy (`git push -u` changes the upstream to that copy).
   3. Otherwise the preflight refuses, naming each reason detection did not
      apply, before any repository code runs. Pass `-BaseRef` with the pull
      request's base (HAMCP-458). There is no default base: a guessed
      `origin/main` judged pull requests into a release branch against the
      wrong base.

   A detached HEAD skips gh and the upstream. gh's own output is not printed.
   Pass `-BaseRef` whenever the base matters for a record, for example the
   Evidence run of a stable review candidate, and use the same value as
   `scripts/pr-evidence.py --base`. Evidence records the base it used in
   `base_ref`.

   The step resolves the chosen base to a commit once and prints it. Every
   comparison in the run (protected paths, changed files, committed
   whitespace) uses that commit, which Evidence records in `base_sha`. A fetch
   in another worktree that moves the reference meanwhile does not change the
   result; the final snapshot recheck reports the move and still requires the
   pinned commits to exist.

   The deployment-metadata check (`scripts/validate_addon_metadata.py`,
   including its "not bumped" version comparison) uses a second, separate
   base: `origin/main`, the deployed line, exactly as CI's "Validate deployment
   metadata" step does. It is never the pull-request base, so item pull
   requests into a release branch, which share the release's declared
   version, are judged as CI judges them. The same step pins `origin/main` to
   a commit and prints it; Evidence records it in `version_check_base_ref` and
   `version_check_base_sha`. If `origin/main` does not resolve to a commit, the
   preflight refuses before any repository code runs instead of skipping the
   check or using another base. There is no override.

7. Generate or refresh the bounded draft body if needed:

   ```powershell
   python scripts/pr-evidence.py --base origin/main --head HEAD --output .artifacts/pr-evidence.md
   ```

   The generator trusts only schema-v2 Evidence from this exact clean repository
   root, base reference and commit, and head commit. If the artifact is stale,
   foreign, malformed, from another tier, or the working tree is dirty, the draft
   reports local validation as unavailable. Rerun the Evidence tier after the
   final commit before generating the draft body. These checks prevent accidental
   stale or foreign reuse; the local JSON is not cryptographically signed and can
   still be forged by someone who can edit it.

8. Push only the named task branch and open a draft pull request. Agents stop
   before marking it ready, merging, publication, or deployment. Josh may mark
   the same-repository pull request ready after its final state is reviewable;
   that action authorizes the bounded review and exact-head merge contract
   described below.

For a pull request that declares `.release/next-version`, materialize the release
state in that same branch before the pull request is marked ready:

```powershell
python scripts/promote_next_release.py
python scripts/promote_next_release.py --apply
```

Review and commit the resulting authoritative version updates and deletion of
`.release/next-version`, rerun Full/Evidence, and update the draft. Pull-request
CI fails closed while an unmaterialized declaration remains, so a second
promotion pull request is neither created nor required.

## Sandbox-local scratch

Keep test and validation scratch inside the task worktree, under the ignored
`.artifacts/` directory. Under the Codex `workspace-write` sandbox this needs
no escalation.

Codex's [Sandbox and approvals](https://learn.chatgpt.com/docs/agent-approvals-security#protected-paths-in-writable-roots)
page says the workspace is the current directory plus temporary directories
such as `/tmp`. The [Configuration Reference](https://learn.chatgpt.com/docs/config-file/config-reference)
adds `$TMPDIR` unless `sandbox_workspace_write.exclude_tmpdir_env_var` is set,
and `/tmp` unless `exclude_slash_tmp` is set. Everything else needs
`writable_roots` or an approval. Inside a writable root, `.git` (and, for a
worktree, the resolved Git directory), `.agents`, `.codex` and `.aws` stay
read-only. Outbound network is off unless
`sandbox_workspace_write.network_access` is enabled.

`codex sandbox -P :workspace` (codex-cli 0.163.0, Linux) confirms this from a
task worktree. The worktree, including `.artifacts/`, and `/tmp` are writable.
`/var/tmp`, `~/.cache/pip`, `~/.local/share/powershell` and the main
checkout's `.git/worktrees` are read-only, and outbound network is blocked.

| Scratch | Location | Notes |
| --- | --- | --- |
| Temporary files | `TMPDIR=$PWD/.artifacts/tmp` | Disk-backed. Avoids the shared `/tmp` tmpfs. |
| pip cache | `--cache-dir $PWD/.artifacts/pip-cache` | `pip --isolated` (the CI form) ignores `PIP_CACHE_DIR`; pass the flag. |
| Offline wheels | `$PWD/.artifacts/wheelhouse` | Filled once by `pip download` (needs network). |
| Virtual environments | `$PWD/.artifacts/venv` | One per worktree. |
| Disposable clones | `$PWD/.artifacts/clones/<name>` | `git clone --shared`, not `git worktree add`. |
| PowerShell caches | `XDG_CACHE_HOME`, `XDG_DATA_HOME` under `.artifacts/` | For `check.ps1` on Linux. |

```sh
A="$PWD/.artifacts"
export TMPDIR="$A/tmp" PIP_CACHE_DIR="$A/pip-cache"
export XDG_CACHE_HOME="$A/xdg-cache" XDG_DATA_HOME="$A/xdg-data"
mkdir -p "$TMPDIR" "$PIP_CACHE_DIR" "$XDG_CACHE_HOME" "$XDG_DATA_HOME"

# Network: run once with approval or outside the sandbox.
python3.12 -m pip --isolated --cache-dir "$A/pip-cache" download \
  --require-hashes --only-binary=:all: --index-url https://pypi.org/simple \
  -d "$A/wheelhouse" -r tests/requirements.lock

# No network or escalation needed from here on.
python3.12 -m venv "$A/venv"
"$A/venv/bin/python" -m pip --isolated --cache-dir "$A/pip-cache" install \
  --no-index --find-links "$A/wheelhouse" \
  --require-hashes --only-binary=:all: -r tests/requirements.lock
git clone --shared --no-checkout . "$A/clones/review"
git -C "$A/clones/review" checkout --detach <commit>
```

Then pass `-PythonExecutable "$A/venv/bin/python"` to `check.ps1`. When no
`-PythonExecutable` is given and no `python` is on PATH (for example under
`systemd-run`), `check.ps1` uses this worktree's `.artifacts/venv` interpreter
(`.artifacts/venv/Scripts/python.exe` on Windows) itself. It first checks that
the interpreter reports Python 3.12 and stops if it reports another version,
does not answer, or does not exist. A `python` on PATH still takes precedence,
so pass `-PythonExecutable` when PATH may hold another interpreter.

Whichever interpreter it uses, `check.ps1` then compares it with
`tests/requirements.lock` before any step or repository code runs (HAMCP-458).
The interpreter, run isolated (`-I`), lists its installed distributions; every
`name==version` pin in the lock must be installed at exactly that version.
A missing distribution, another version, an interpreter that cannot list its
distributions, a missing lock, or a lock line that is not a plain pin stops the
run and names the differences. Names and versions are compared; the wheel
hashes are the `--require-hashes` install's job above. A venv built from an
older lock is refused, so rebuild it from the current lock.

The check covers the interpreter's installed distributions only. A
`PYTHONPATH` entry or the user site cannot change its answer, but the later
steps run the interpreter normally, so they still import from `PYTHONPATH` and
the user site. Run `check.ps1` with `PYTHONPATH` unset.

`git worktree add` writes into the main checkout's `.git/worktrees`, which is
outside the writable root or protected. A `--shared` clone borrows objects
read-only through `objects/info/alternates` and writes only under
`.artifacts/`. It shares objects with the source repository, so it must not
outlive the task, and the source must not be garbage-collected while the clone
exists.

The tests tolerate this layout. Repository-wide `*.py` walks skip
dot-prefixed parts such as `.artifacts` and `.git`, so a clone or venv there
adds no definitions. The built-image import closure exempts its own isolated
tree and the interpreter prefix, but still refuses the checkout root and
repository source directories. The Supervisor discovery test runs on a path
relative to its temporary root. A `TMPDIR` inside `.artifacts/` therefore no
longer trips the dot-prefixed-part guard.

Package downloads, `gh`, `git fetch` and `git push` still need network, and
writing a worktree's Git metadata still needs approval; scratch placement does
not change either. Tests that open loopback sockets need a sandbox that allows
local sockets (see `tests/AGENTS.md`). `.artifacts/` can grow to hundreds of
megabytes per worktree. Delete it with the worktree.

## Required CI check

The public required check remains `validate`. It is an aggregate over every
required CI job family, not the source/unit-test worker alone:

- `validate_prerequisites`: source, dependency audit, generated registry
  comparison, metadata/release and syntax checks;
- `unit_test_shards`: every deterministic shard of complete unit discovery;
- `validate_source`: the shard aggregation that proves complete discovery and
  records the `source_validation` receipt, after prerequisites and all shards;
- `validate_packaging`: Engineering packaging, embedded build identity and all
  declared architectures, after successful prerequisites;
- `real-ha-contract-tests`: every disposable Core contract lane in the tier;
- `prepare_exact_image_matrix`: support-window matrix derivation, cross-checked
  against the reviewed gateway registry;
- `exact-image-read-gateway`: every derived exact-image gateway lane;
- `exact-addon-runtime-acceptance`: every derived exact add-on runtime lane;
- `exact-image-admission-lanes`: the six HAMCP-319 design section 5.1 lanes
  (8.5-only, 9.1-only and side by side, each on native amd64 and arm64
  runners). A lane whose configuration the reviewed registry does not admit
  yet is dormant: it executes no case, writes a `NOT_EXECUTED` manifest with
  its reason, and is never reported as a pass. It activates automatically once
  `scripts/support_window.py admission_matrix` finds the reviewed registry row;
  and
- `exact-image-admission-manifest-gate`: verifies all six lane manifests
  together. A missing lane, a listed case that did not execute or was skipped
  in an active lane, a dormant lane that reports a result, or image identity
  that differs from the reviewed registry row fails it.

The aggregate and its result-checking step use `always()` so a failed dependency
does not merely skip the required gate. Every expected job must report exactly
`success`. Failure, cancellation, an unexpected skip, missing/malformed results,
or a different result set makes the gate fail. A final cancellation-refusal step
uses `cancelled()` in its supported step condition and fails the gate even if
the dependency result check succeeded. Matrix preparation is independently
required; its success cannot override a failed or skipped gateway job. Existing
matrix coverage and failure collection remain unchanged.

Ordinary code and documentation-only pull requests run the same required jobs;
there is no path-based exemption. Intentional version-specific step skips inside
a successful matrix job remain distinct from a skipped required job family.
Candidate evidence must identify the unique pull-request `validate` check, its
actual producer and CI run, and the exact PR/base/head or verified synthetic merge checkout.
The required status must be bound in the main ruleset to the observed GitHub
Actions app (`integration_id: 15368`). This settings change is separate from the
aggregate implementation and requires explicit owner authorization. Preserve the
exported prior ruleset and verify that no other rule, bypass, or enforcement
setting changes. App binding alone does not identify the owning workflow.

The protected-base `scripts/validate_ci_provenance.py` therefore verifies the
unique pull-request check's app, PR/base/head association, and check suite;
resolves that suite through this repository's `.github/workflows/ci.yml`; and
binds its current run attempt's `validate` job to the exact check. Only a
successful PR-triggered CI run and job for the authorized base/head are
accepted. A head may also carry `validate` checks from full-tier
`workflow_dispatch` runs of the same workflow (HAMCP-521). Each such extra must
resolve to exactly one `workflow_dispatch` run of `ci.yml` on the same head,
with the same app, run and job binding, and must pass too; a dispatch run names
no pull request, so its head and repository bind it. Exactly one check must
come from a pull-request run, and the PR binding still applies to it. Another app or
workflow, foreign repository, ambiguous/incomplete evidence, obsolete attempt,
unsuccessful conclusion, or changed evidence refuses. Only an absent or pending
check/run may remain pending within the existing bounded wait. GitHub API reads
are limited to fixed GET routes, 100-item complete collections, 4 MB responses,
and 30 seconds per request, with secret-safe failure categories. The merge job
adds only `actions: read` for this metadata; existing merge permissions remain.

The provenance check runs again immediately before the head-matched merge, after
Ready/lifecycle and current PR revalidation. GitHub's strict base protection and
required checks still enforce the final merge boundary; separate API reads are
not an atomic transaction. Rollout evidence must distinguish the active ruleset
binding from the workflow change, which takes effect only after its reviewed
merge. A draft PR's passing fixtures do not prove a live negative merge test.

The publisher continues to call the entire reusable CI workflow before release
detection or publication. Its enclosing job is also named `validate`; it is not
the renamed `validate_source` worker. The aggregate adds no publishing authority.

When changing a workflow trigger, validate its complete reusable call chain.
GitHub [preserves the caller's context in a reusable workflow](https://docs.github.com/en/actions/reference/workflows-and-actions/reusing-workflow-configurations#github-context),
so a passing PR run does not establish a passing `workflow_run` invocation.
`tests/test_rc1_publication.py` and `tests/test_publication_handoff.py` derive
the publisher triggers and the reusable `validate` call from the workflow
files. HAMCP-437 retired the disposable exact add-on harness and its offline
`workflow_run` regressions with the add-on runtime lane.

### CI scheduling and bounds

Standalone PR CI uses a repository/PR-number concurrency group in the dedicated
`hass-mcp-ci-` namespace. A newer run replaces obsolete validation for that PR;
another PR has a different group even when its branch name matches. The guard
checks the PR event and exact caller workflow reference for `ci.yml`. Reusable
workflows inherit their caller's GitHub context, so the guard does not infer
standalone CI from the display name or a hypothetical `workflow_call` event.

Other invocations use a run-ID/attempt-specific group and disable in-progress
cancellation. Unique groups also prevent replacement of pending publication or
recovery validation; `cancel-in-progress: false` alone would not prevent that
replacement in a shared group. Publication retains its separate serialized
concurrency policy. No triggers, merge authority or permissions are added.

Unit shards start immediately; packaging starts after prerequisites succeed.
Every worker checks out the same event revision without overriding the ref.
Source tests install the same declared dependencies in their own job; packaging
uses its existing Docker builds. Generated registry comparison finishes inside
the prerequisite job and requires no transfer to later workers. No built image
or validation result is reused from another run. Local Evidence can reuse a CI
run's unit results (**Reusing CI unit-shard results** below); CI itself never
does.

### Sharded unit discovery

`scripts/unit_test_shards.py` partitions the tests found by
`python -m unittest discover -s tests` across the shards declared in
`ci/unit-test-shards.json`. The scheduling unit is a module, except that each
module named in `split_modules` contributes its individual tests as units, so a
single very long module cannot set the shard floor. The partition is
deterministic: longest-processing-time first over measured `module_seconds`
(and `test_seconds` for split modules), ties broken by name. A unit containing
a test marked `@real_time_measurement` (`tests/support/real_time.py`) is
isolated in the final shard, so wall-clock bounds are not distorted by CPU-bound
neighbours. To rebalance, re-weigh the plan from CI manifests (below); any plan
change changes the plan hash bound into every manifest. The `unit_test_shards` matrix list must equal the output of
`python scripts/unit_test_shards.py count`; a unit test pins this.

Each shard re-runs the complete discovery, executes only its assigned tests
and uploads a run/attempt-named manifest that binds run ID and attempt, source
commit, discovered test IDs, plan hash, assignment and every per-test outcome.
`validate_source` downloads only this attempt's manifests and runs
`aggregate`, which re-discovers the suite at its own checkout. It refuses unless
every shard is present exactly once, the union of executed tests equals the
discovered set with no test missing or repeated, every outcome succeeded (an
import failure is a failing `_FailedTest`, never an omission), and run, attempt,
commit and plan agree. Only then does `source_receipt` record the same receipt
fields as before; `COMMAND` names the sharded aggregation, and the shard script
and plan are bound files.

Two rerun rules apply, and they differ (HAMCP-223):

- **Pull-request CI, and any run whose unit shard or `validate_source` failed:
  "Re-run all jobs" only.** "Re-run failed jobs" yields mixed-attempt shard
  manifests, which `aggregate` refuses as `shard_manifest_count_mismatch`, so
  no receipt is produced. That refusal is unchanged; beta.42 (run 40574215773,
  a shard 10 timing flake rerun with failed jobs) was this case.
- **Publication runs whose `validate_source` succeeded: "Re-run failed jobs"
  is safe.** GitHub then reuses the earlier attempt's successful
  `validate_source` and its receipt. `publication_validation.py decide` accepts
  a receipt from an earlier or equal attempt of the same run, for the same
  trigger commit, workflow, ref and event, with every other field exact. It
  still refuses a different run ID, commit, workflow, ref or event, a receipt
  attempt greater than the current one, any other altered field, and a failed,
  skipped or cancelled complete-CI result. beta.32 (run 39891520683, attempt 2
  refused as `validation_receipt_identity_mismatch`) is the case this fixes.
  "Re-run all jobs" keeps working: it records and decides on the same attempt.

Rebalance by re-weighing `ci/unit-test-shards.json` from the shard manifests of
recent successful CI runs (HAMCP-702). Download each run's
`unit-test-shard-*` artifacts (`gh run download <run> -p 'unit-test-shard-*'
-D .artifacts/weigh/<run>`), then run
`python scripts/unit_test_shards.py weigh --manifests .artifacts/weigh --write`.
Manifests are grouped by the run ID and attempt they record. Each
module's weight becomes the median, over the runs that ran it, of its summed
per-test seconds, and each test of a `split_modules` module gets its own median; values are
rounded to hundredths. Every run/attempt must be complete (each shard exactly
once, under one shard count, with no test assigned twice) and successful, and
every manifest well formed, or `weigh` refuses (`weigh_run_incomplete`,
`weigh_run_unsuccessful`, `weigh_manifest_malformed`, `weigh_no_runs`) and
leaves the plan unchanged. It keeps `general_shards`, `default_module_seconds`
and `split_modules` from the current plan and validates the result with the
same checks as the loader. Without `--write` it prints the new plan. Modules
absent from every run fall back to `default_module_seconds`. Changing the shard
count or `split_modules` remains a manual edit, and adding a shard also
requires the matching matrix entry.

A rebalance can place any module first in its shard process, so a test module
must not rely on another module having altered `sys.path` or other process
state. `tests/test_module_isolation.py` runs the modules that once depended on
suite order alone, loaded as a shard loads them, in a fresh interpreter. It also
requires each module that initializes an upstream read gateway to restore the
empty process-wide dynamic catalog the gateway publishes.

### Local sharded unit tests

`check.ps1 -Tier Full` and `-Tier Evidence` accept `-Parallel <N>` with
`1 <= N <= 4`. If you omit it, the unittest step is the unchanged
single-process `python -m unittest discover -s tests -v`. The parameter is
rejected on `-Tier Fast`.

With `-Parallel`, `scripts/local_unit_test_shards.py` runs CI's plan locally. It
imports `scripts/unit_test_shards.py` and does not copy its logic:

- Each shard process calls `run_shard`, which re-discovers the suite, executes
  only its `plan` assignment and writes a manifest.
- At most `N` general shards run at once.
- The final real-time shard (every `@real_time_measurement` unit) starts only
  after all general shards have exited, and runs alone.
- `verify`, the same function CI's `aggregate` uses, then re-discovers the suite
  and refuses unless every shard manifest is present exactly once. The union of
  executed test IDs must equal the discovered IDs with nothing missing or
  repeated. Every outcome must have succeeded. Run, commit and plan must all
  agree.

The local run identity is a fresh random run ID. It is passed to these functions
directly and never placed in the test environment.

The step fails closed if any of these happens:

- a shard reports a failing test;
- a worker crashes, is killed or exits nonzero;
- a manifest or the unittest summary is missing;
- a shard exceeds the per-shard timeout (default one hour);
- the suite changes during the run;
- the completeness proof refuses.

The output of each failed shard is printed. A partial result is never reported
as passing.

The completeness proof can refuse after every worker exited cleanly with
unittest's `OK`. Then no shard is reported as passed. A separate
`Completeness check FAILED` line names the refusal and, per shard, the missing,
duplicated, unassigned or multiply executed test IDs read from the manifests.
Those shards are marked failed and their output is printed; the rest are marked
`unproven`. If no manifest names an offending test, every shard is marked failed
and every shard's output is printed. The test IDs are diagnostic only; the
pass/fail verdict comes from `verify` alone.

The reported totals are the sum of each shard's own unittest summary
(`Ran N tests`, `skipped=K`). They equal the single-process totals because each
test runs exactly once. One caveat: a module- or class-level `SkipTest` in a
module whose tests are split across shards would be counted once per shard.

Evidence keeps schema v2 and the same step names. It adds `unit_test_execution`:

- Single-process runs record `mode`, `sharded`, `workers` and `executed`.
- Sharded runs also record the result, shard counts, run ID, proof digests and
  totals. They record the proof's `source_sha`, which must equal the Evidence
  head.
- Reused runs (`-ReuseCiRun`) record `mode: reused_ci` and `executed: false`;
  see **Reusing CI unit-shard results** below.

Shard logs, manifests and `summary.json` use the fixed ignored
`.artifacts/unit-test-shards/latest/` directory, replaced on each Full/Evidence
run. `.hamcp-unit-run` identifies runner-owned output and is written before
workers start, so an interrupted run remains recoverable. Unmarked directories
are never removed automatically.

`latest.lock` records the owner PID and run start time (Unix epoch seconds).
An OS lock serializes recovery. A dead PID is reclaimed with a warning naming
its PID and start time; a valid live PID never expires. Corrupt or unreadable
metadata can be reclaimed only when the lock's modification time is more than
one hour old; its warning names the owner as unknown. If the file cannot even
be opened/locked safely, recovery refuses. PID reuse conservatively refuses.
Normal completion and failure remove the lock. If automatic recovery refuses,
remove `.artifacts/unit-test-shards/latest.lock` only if no Evidence run is active
in this worktree; inspect any unmarked receipt separately before moving it.
Do not remove a live owner's lock.

Prefer the default serial run when:

- the host is shared with another suite, mutation or build process;
- the host has fewer than about `2 * N` free cores or little free memory;
- you are diagnosing a timing-sensitive or order-dependent failure;
- you need the canonical single-process transcript.

Tests with unmarked wall-clock bounds can fail spuriously under CPU contention.
A test that fails only under `-Parallel` should be rerun serially, and its
timing bound reviewed for `@real_time_measurement`. Whether `-Parallel` becomes
the default is a separate owner decision.

The full tier (schedule, `workflow_dispatch` and `workflow_call`) also
regenerates the Beta 6 compatibility fixtures from their exact historical
writer in `validate_prerequisites` and compares them byte-for-byte with the
committed copies; pull requests rely on the committed fixtures and their tests.

### Reusing CI unit-shard results (HAMCP-365)

`check.ps1 -Tier Evidence -ReuseCiRun <run-id>` runs every other Evidence step
locally but runs no unit test except the HAMCP-738 event-loop block probe
(above). In place of the unittest step,
`Reuse CI unittest shard results` takes the unit-suite result from that
`ci.yml` run. The option is opt-in; without it Evidence runs the suite as
before. It is rejected on Fast and Full and beside `-Parallel`, and the run ID
must be a decimal number of at most 20 digits with no leading zero. The
repository is the `OWNER/NAME` of the `origin` remote, which must be on
github.com, and `gh` must be signed in with read access to it. No write request
is made.

The step runs `scripts/reuse_ci_unit_shards.py`. It reads the run only through
bounded GET requests (`scripts/github_retry.py`) and accepts it only when all
of these hold:

- the checkout is clean, and the run is a completed, successful `ci.yml` run of
  this repository, not a fork, for exactly the Evidence head, with every shard
  job and `validate_source` successful in its latest attempt;
- for a pull-request run, none of the files that make, read and judge the
  reused result differs between the head and the pull request's base commit
  that GitHub records for the run, which must be present locally (fetch the
  base branch first): `.github/workflows/ci.yml`, `ci/unit-test-shards.json`,
  `scripts/check.ps1`, `scripts/pr-evidence.py`,
  `scripts/reuse_ci_unit_shards.py`, `scripts/unit_test_shards.py`, and the
  helper's imports `scripts/github_retry.py` and
  `scripts/local_unit_test_shards.py`. Otherwise the proof would be made and
  accepted by the code under review, so reuse refuses with
  `ci_machinery_changed` and Evidence for such a change runs the suite locally.
  Schedule and `workflow_dispatch` runs test a branch head with that branch's
  own machinery and are not compared;
- each shard's artifact from that attempt is present and unexpired, matches the
  digest and size GitHub records for it, and holds exactly one manifest;
- `unit_test_shards.py aggregate --binding tree`, CI's own completeness proof,
  accepts the manifests against this checkout: the same discovery and shard
  plan, every discovered test executed exactly once and succeeding, and every
  manifest naming the head's tree;
- GitHub records the commit CI tested with the head's tree, and that commit is
  the head or, for a pull-request run, GitHub's merge commit whose second
  parent is the head; and
- neither the run nor the checkout changed while the proof was made.

Anything else is a refusal with a fixed category, such as
`ci_artifact_expired` or `ci_proof_refused:shard_source_tree_mismatch`, and the
step fails. No GitHub response text is printed. `check.ps1` then requires the
summary to name the requested run, the origin repository, the Evidence head and
its tree, with a passed result and totals for every discovered test. Otherwise
the step fails and records no test count. A refusal never falls back to a local
run: rerun Evidence without `-ReuseCiRun`.

Binding is by tree because a pull-request run tests GitHub's merge commit, not
the head. If the base has commits the head lacks, the merge tree differs and
reuse refuses; merge the base into the branch and use the new head's CI run.
Only runs whose manifests name their tree (written after HAMCP-365) can be
reused; older runs refuse with `ci_proof_refused:shard_source_tree_missing`.
`ci.yml` keeps the shard artifacts for 14 days.

The reused result is CI job output read back from GitHub. It is trusted as CI
output, not independently signed, and the Evidence record says it did not run
locally:

- `unit_test_execution` records `mode: reused_ci`, `executed: false`, the run ID
  and the result. Once the summary is bound to the run, head and tree, it also
  records the attempt, run URL, event, CI commit, shard counts, proof digests,
  totals and Python versions.
- The `unit_test_suite` coverage row is `reused_from_ci` or `not_reused`, and
  the `full_local_gate` row is `executed_locally_except_unit_suite`, or
  `failed_locally` when any step failed.
- `scripts/pr-evidence.py` names the reused run and attempt, or says the unit
  suite did not run.

The receipt, the downloaded manifests and the proof log go to
`.artifacts/unit-test-shards/latest/` under `latest.lock`, as a local sharded
run's output does.

CI is unchanged. Every pull request still runs the full suite, which remains
the merge gate, and no workflow is path-filtered. Publication still validates
its release source itself, and its rule that an equal tree does not transfer
results to another commit (`scripts/publication_validation.py`) is unchanged.
Whether a reused unit result satisfies a contract that requires Evidence is a
separate owner decision; the pull request states which mode ran.

### Compatibility support window

Compatibility lanes cover only the support window in `ci/support-window.yaml`:
the current, candidate and rollback slots for Core and ha-mcp, each pinned by
digest. `scripts/support_window.py` derives the real-HA, exact-image gateway
and add-on runtime matrices in `prepare_exact_image_matrix`:

| Event | Tier | Slots |
| --- | --- | --- |
| `pull_request` | `pr` | current + candidate |
| `schedule` (nightly), `workflow_dispatch`, `workflow_call` (release and publication gate) | `full` | current + candidate + rollback |

Real-HA lanes pair each Core slot with the current ha-mcp; gateway lanes take
each ha-mcp slot's reviewed-registry row (a pin that differs from the registry
refuses); add-on lanes run each ha-mcp slot's declared runtime lanes on the
current Core, keeping amd64 and arm64 where declared. Lane pairing varies one
component at a time from the deployment.

Only a candidate slot may be explicitly `null`; current and rollback are always
required for both components, and every non-empty ha-mcp slot declares at least
one add-on runtime lane. `core.candidate: null` creates and requires no candidate
Core lane, Alarmo job or lane provenance; `ha_mcp.candidate: null` creates and
requires no candidate exact-image gateway or add-on runtime job.

Current window (HAMCP-173, Josh 2026-10-13): Core current 2026.10.1, rollback
2026.10.0, no Core candidate (2026.9.4 left the window); ha-mcp current 8.5.0,
rollback 8.4.3, no ha-mcp candidate. 8.6.0 is on production HOLD (upstream defect
#2695) and will not be adopted, so it no longer runs CI candidate lanes; it is
unchanged in the compiled registry and the runtime, and the add-on acceptance
script keeps its reviewed 2026.9.4 and 2026.10.0 pairings. The signed Core
registry still admits 2026.9.4, which is now outside the window; retiring it is
a follow-up for the next signing session.

Rotation among Cores already in the window (candidate to current, current to
rollback, rollback dropped) edits only `ci/support-window.yaml`, copying digests
from reviewed evidence (contract amendment, Josh 2026-10-11). Adding a
brand-new Core, normally as candidate, first adds its exact reviewed binding to
the one consolidated list in `scripts/core_lane_bindings.py` as a single
deliberate review step; the window never supplies or derives a binding. Window
validation refuses a Core slot without a reviewed binding
(`core_<slot>_binding_unreviewed`) or with a different digest
(`core_<slot>_binding_mismatch`) before any matrix is generated, so no row
advertises Alarmo or baseline coverage that the executable path would not run.
A Core slot also needs its lane-provenance fixture and contract-script support;
the derivation refuses otherwise rather than skipping a lane. The window never changes
admission policy, the signed registries or any upstream HOLD.

Per-Core owner signing is retired for CI (HAMCP-656, Josh D17 Q-H). A rotation to a
new current Core needs the reviewed binding, its lane fixture and passing Core
evidence groups from `main`; the Core need not be signed in the registry first.
Core evidence acceptance (`core_evidence_workflow.py` `acceptance_target`) follows
the current slot, signed or not: an unsigned current takes the new reviewed anchor
path over the newest signed entry below it. Holds and revocation stay: CI refuses a
current or release Core the signed journal revokes or denies (`core_release_revoked`);
CI blocks only on signed revocations, and runtime still enforces `surface_denied`.
The handoff job only pushes `registry-candidates/<version>` as a record and
dispatches no signing. The `LANE_CORES` and `PREDECESSORS` tables in the
`scripts/core_*_local.py` lanes do not name a Core until it is signed, so local mode
does not cover a rotated-but-unsigned current such as 2026.12.2.

Window as of HAMCP-867 (release 2.20.0): Core current 2026.12.2, rollback 2026.12.1,
candidate 2026.12.3. HAMCP-867 added it with the reviewed binding and lane fixture only
(no per-Core signing), so the Core evidence groups run from `main` once the release
reaches it; until then main's scheduled run refuses 2026.12.3 with
`core-release-refused` or, after that refusal, selects nothing. Once HAMCP-867 is
on `main`, a schedule that skips a refused, still unbound release warns about it.

Alarmo acceptance, and the automation-baseline proof bound to it, runs in every
real-HA lane whose Core slot is non-empty (HAMCP-159). Pull requests cover
current and candidate; the full tier adds rollback. Each slot binds its exact
version, digest and lane provenance, and a Core outside the window refuses. An
explicitly `null` `core.candidate` creates and requires no candidate lane; an
empty `ha_mcp.candidate` does not change Alarmo, which always pairs with the
current ha-mcp. A candidate Alarmo failure caused by a production-path difference
stays failing as a candidate-blocking compatibility finding; it is never fixed by
adjusting fixtures.

Publication may reuse the successful sharded full discovery from its own
completed reusable CI call. `scripts/publication_validation.py` binds the job
output to the repository, run and attempt, caller workflow/ref/commit, event,
tested source commit/tree, Python version, both dependency locks and the verifier
and workflow files. The publisher requires complete CI success independently,
checks the lock actually selected for its dependency installation, and requires a
clean release checkout at that same commit. Missing, malformed, failed, skipped,
canceled or mismatched evidence refuses publication; it is not permission to
replace complete CI with an isolated test run. This receipt is trusted job output
within the existing protected workflow, not an independent signature.

When historical recovery selects a different release commit, full discovery runs
on that checkout even if its tree happens to match. The verifier is loaded from
the current protected workflow-authority commit, so an older release need not
contain it. Release metadata, ancestry, staging, version, artifact-absence, image
and provenance guards still run. The publisher records whether discovery was
reused or executed; reuse must not be counted as a second test execution. Actual
wall-time savings require a subsequent authorized publication observation.

Explicit limits are 15 minutes for prerequisites, 20 per unit shard, 15 for the
shard aggregation, 30 for packaging and 10 for matrix preparation. Shards are
planned to finish well under eight minutes each; the aggregation re-runs
discovery only, not the tests. Existing 50/25/20-minute runtime-family limits and the
five-minute aggregate limit are unchanged. A timeout cannot satisfy `validate`.
Existing exit-trap and `always()` cleanup remain; forced runner termination can
prevent cleanup completion and must not be reported as verified cleanup.

Measure elapsed time, unit/build overlap, summed job durations and cancellation
of obsolete work separately. Parallel jobs can reduce elapsed time while adding
setup work and runner usage. Offline scheduling tests establish the intended
policy; they do not establish GitHub cancellation behavior or billed savings.

If a gate correction is needed, keep the failed evidence and use a reviewed
corrective or revert PR with all checks intact. Before rolling out a gate change,
identify Josh's existing repository-admin recovery access. If a malformed gate
cannot validate its own correction, stop and prepare an exact, separately
authorized owner recovery covering the affected protection, correction SHA,
restoration and verification. Do not automatically disable the gate, use an
administrative merge bypass, or infer that reverting source undoes publication
or deployment.

## Independent review and Ready automation

Review begins only after implementation reaches a stable candidate and
Full/Evidence validation has completed, or the Fast checks and CI when the
"Scope pre-review validation by change type" bullet in the root `AGENTS.md`
allows them instead. Use this bounded default sequence:

1. A separately tasked reviewer/session that did not implement the change reviews
   the exact base/head without editing. A separate worktree is optional file
   isolation; moving the implementer to another worktree is still self-review.
   Findings state severity, file-and-line evidence, impact, cause, correction,
   and a proving test.
2. The implementer verifies and batches accepted findings into one correction
   pass.
3. One focused delta rereview verifies every accepted finding, the
   reviewed-head-to-final-head delta, and affected surrounding contracts. A full
   rereview is warranted only when corrections materially alter architecture or
   scope.
4. Provider, write, workflow, cryptographic, persistence, and release-authority
   changes include a security section in that independent review. A second
   specialized reviewer is exceptional rather than the default, and does not
   add to or replace the reviewer recorded on the register row.

The implementer must not serve as its own independent reviewer. The
default review budget is one full independent review and at most one delta
rereview, not a fresh exact-head review after every corrective commit.
The budget does not make a newly discovered serious unresolved defect acceptable.

Native Codex and CodeRabbit remain available as optional manual escalation
tools. Neither runs automatically and neither is a merge prerequisite. Josh may
request native Codex by posting the exact comment `@codex review`. No repository
workflow observes or validates that review (HAMCP-437 retired the optional
receipt observer); it does not authorize merge or replace Josh's Ready action.
The merge workflow loads its scripts only from the protected base commit,
never candidate code. CodeRabbit automatic and
incremental reviews are disabled; `@coderabbitai review` remains available for
a manual review. CodeRabbit Autofix, CI fixing, merge-conflict resolution,
branch-writing finishing touches, unsolicited chat, web search, knowledge
retention, Jira/Linear integrations, and code-generation features remain
disabled.

Josh's `Ready for review` action on a same-repository `jeter-1` pull request
targeting `main` attests that the independent review is complete and acceptable.
Ready does not start another CI run for an unchanged head. The authorization
workflow reuses the existing exact-head aggregate `validate` result produced when
the pull request was opened, reopened, or synchronized; a missing, failed, stale-base, or
ambiguous result remains a hard stop.
The protected-base authorization workflow verifies the repository, base, actor,
and exact authorized head, waits only for that head's deterministic `validate`
check whose producer and owning CI attempt are verified and whose pull-request
association is bound to the same protected base and head, then revalidates the complete Ready lifecycle, open/non-draft disposition,
protected base commit, same-repository head, and exact head immediately before
one non-administrative, head-matched merge. A new base therefore requires a new
base-bound validation result. Remaining required statuses and review-thread
resolution stay enforced by GitHub at that merge boundary. The workflow never
force-pushes and never polls model-review evidence.

The workflow deliberately does not leave a persistent native auto-merge request
armed while checks run. GitHub guarantees automatic revocation after a head push
only when the pusher lacks write permission; therefore persistent auto-merge is
not a commit-bound authorization for this same-repository owner workflow. See
GitHub's [auto-merge behavior](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request).

A push, force-push, draft conversion, closure/reopening, head restoration, or
base change withdraws Ready authorization, cancels the in-flight merge run, and
disarms any persistent auto-merge request inherited from the retired workflow.
The corrected head must receive the bounded delta rereview before Josh marks it
Ready again. An exact Josh-authored `@merge` comment may retry a transient merge
workflow failure only when the latest applicable Ready action still authorizes
the unchanged current head. It does not request or directly inspect model review
evidence. `@codex review` requests only the optional review and cannot
authorize merge.

If the reviewed merge includes a final Engineering version transition, the
protected-main publication workflow validates and publishes that exact merge
commit. Because materialization occurred before review, publication does not
trigger another model review. It does not deploy the add-on or modify Home
Assistant.

The publisher also receives the successful completion of `Merge owner-authorized
pull request` through `workflow_run`. This bridges the `GITHUB_TOKEN` push-event
suppression without another credential or routine owner approval. The merge
workflow retains a bounded JSON receipt in an immutable, run/attempt-named
artifact. A read-only publisher job independently verifies the workflow ID/path,
repository, source event, owner and rerun actor, completed merge job, current
attempt, artifact digest, PR, Ready lifecycle, reviewed base/head, two-parent
merge and recomputed tree. The exact merge must remain on main's first-parent
history; Engineering source and staged state must agree with current authority.
The receipt is data, not executable code or a substitute for these checks.

After binding the receipt and retaining its artifact, the auto-merge workflow's
last step deletes the merged PR head branch through the REST API (HAMCP-284).
The repository's `delete_branch_on_merge` setting was true, but the heads of
#343 and #342 survived Actions-token merges. The inference is that the setting
does not cover this workflow merge path; GitHub documentation has not confirmed
that cause. Explicit cleanup avoids relying on the setting.

Cleanup freshly reads the merged PR and requires matching head/base repositories,
the authorized merged head SHA, a strictly validated branch name, an explicitly
unprotected branch, and an exact ref still pointing at that SHA. It excludes
`main`, `registry` and `registry-candidates/*`. API head names and SHAs pass
through environment variables, including for owner-comment retries. Skips and
failures warn in the job summary and exit successfully; cleanup never retries
DELETE or changes the merge, receipt or publication decision. Existing
`contents: write` suffices; no permission is added.

A post-merge `head_ref_deleted` timeline event remains accepted by publication
handoff verification. Cleanup adds one event per PR; the existing fewer-than-100
events cap is unchanged, so a PR reaching that cap still requires reconciliation.
Recovery and the advertised-image watchdog use retained commits/main history and
publication evidence, not the deleted head branch. The REST delete endpoint has
no expected-SHA parameter: the last ref read detects an already-moved ref but
cannot atomically exclude a push between that read and DELETE. Do not reuse a
merged branch while its merge workflow is completing. Revert this workflow
change to disable future cleanup; restoring a deleted ref is a separate owner
action using the retained merged head SHA.

API contracts: [delete a reference](https://docs.github.com/en/rest/git/refs#delete-a-reference)
and [get a branch](https://docs.github.com/en/rest/branches/branches#get-a-branch).

GitHub can report the merge run complete before its job records settle
(beta.50, HAMCP-258). The verifier therefore re-reads only the triggering run
attempt's jobs, six times over at most 80 s. It stops only at a complete job
list with exactly one merge job that is `completed` with `success` or
`skipped`. It logs each read's counts and every listed job's bounded name,
status, conclusion and attempt. An absent or duplicated merge job, a job count
that disagrees with the listed jobs, and a skip that is not yet `completed` are
re-read like any unfinished job. A merge job bound to another run, attempt or
head, and a malformed or oversized list, refuse at once after logging the read.
After the window, a changed job set refuses `source_job_mismatch`, a job that
never reached a final state refuses `source_merge_not_final`, and a completed
unsuccessful job refuses `source_merge_unsuccessful`. The refusal logs the
final job names and counts.

The read-only detector runs before complete publication CI. After authenticating
the handoff and rechecking source-run identity, it reads the bounded, unambiguous
Engineering version at the reviewed base and merged commit and refuses staged
release records. An unchanged version returns only `release_action=none`, with
no publication binding. This also permits authenticated maintenance merges that
change producer-policy bytes, such as an action-pin refresh: there is no release
authority to transfer. Complete publication CI, recovery-source work and the
write-capable publication job are skipped. A failed detector cannot start them.

For `workflow_run`, the detector uses the existing pinned Python version and
restores the existing hash-locked runtime requirements to obtain PyYAML. No
dependency version or lock is added. It composes YAML nodes without constructing
objects, requires one semantic root `version` field and checks its value against
the bounded scalar spelling. Alternate duplicate keys, root merges/complex keys,
multiple documents and version-looking text inside multiline content cannot
silently become no publication. Missing parser or malformed/ambiguous input
refuses detection. The producer and later authority guards remain standard-library
only; push and manual detection do not need this parser setup. Full configuration
validation remains a separate release gate.

For an actual version transition, every producer-policy path must still match
protected base policy exactly before a handoff binding is emitted. Combining a
policy change with a release continues to refuse. A release handoff must then
pass complete CI, exact release-document authority, materialized version/metadata
checks and all existing publisher guards. Push and owner-requested manual
recovery use the same early detector order; eligible digest recovery still
requires complete CI and the original verified source binding, without another
attempt claim or build. Publication cannot run after failed, cancelled or
skipped validation or recovery-source verification.

Offline regression coverage composes a disposable Git merge, synthetic GitHub
API evidence, the real handoff producer/verifier and the workflow's detector.
It proves useful release eligibility and the unchanged-version policy-edit
case, alongside refusal and job-dependency checks. The dependency model is not
a GitHub scheduler run. After an authorized maintenance merge, verify that its
actual publisher run detects no publication and skips full publication CI and
publication writes. Do not create a release or dispatch recovery solely to test
this optimization; actual release acceptance remains separately required.

Admission and revalidation depend on the event:

- For the protected `workflow_run` handoff, the release SHA may initially be an
  earlier first-parent commit retained under the publisher's captured current
  main authority SHA. Reviewed producer policy, Engineering/release state and
  absence of staging must still match the guard's requirements. At each later
  guard, fetched `origin/main` must equal that captured authority SHA. Main
  movement stops that run even when the release remains an ancestor.
- Owner `workflow_dispatch` recovery likewise binds the current main authority
  captured for that request and rechecks its exact historical release/run/digest
  eligibility. It is not an automatic substitute for a refused handoff.
- The protected `push` route binds its triggering release commit and applies its
  own ancestry and pre-write guards. Do not substitute ancestry alone for the
  stronger handoff or manual-recovery checks.

Revalidation occurs before registry access, final image tags, the release Git
tag and GitHub Release. See `scripts/publication_handoff.py` and the publisher's
event-specific guards; the later recovery decision must reconcile any claim or
partial artifacts before proceeding. Publication never installs or deploys.

The workflow installation itself may be merged by the older producer, which has
no handoff artifact. That receiving run must refuse rather than invent a receipt.
That installation case is historical, not a request to reinstall the handoff.
Automatic publication uses the protected producer already present in the release
PR's base. Verify each release's actual run/attempt and final artifacts; offline
tests and PR CI do not establish successful publication.

Historical review-pipeline rollout required its migration PR to cross the old
receipt-required pipeline one final time. Removing `codex-review-receipt` and
changing native Codex review settings were separate administrative actions.
This is not a current rollout checklist or authority to change settings. The
2026-09-22 repository ruleset observation at source `df860ee` required only
`validate`, bound to GitHub Actions integration `15368`, with strict checks.
Native Codex installation settings were not inspected in that observation.
Reinspect effective rules and applicable installation settings when a task
depends on them; do not revive a completed migration from historical prose.

### Missed protected-main publication recovery

GitHub does not start new workflow runs for most events created with the
repository `GITHUB_TOKEN`. Consequently, a merge performed by the protected
merge workflow can reach `main` without starting the publication workflow's
ordinary `push` event. This is a GitHub event-suppression boundary, not evidence
that the reviewed release failed validation. See GitHub's
[workflow-trigger documentation](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow).

The publication workflow has one recovery-only manual entry point. It does not
publish its own workflow-fix commit. A dispatch either performs the original
fresh digest build when no attempt has been consumed or, only when all three
recovery fields are supplied, resumes
one exact digest from one exact failed publication run. It accepts an earlier
release commit only when all of these conditions remain true:

- Josh dispatches the workflow from the current protected `main` ref with an
  exact lowercase 40-character release SHA and exact expected version, and Josh
  remains the triggering actor for any rerun of that dispatch;
- that SHA appears on the current protected-main first-parent chain, so a
  same-tree feature-branch commit cannot substitute for its reviewed merge;
- the entire `hass_mcp_engineering_beta/` tree is unchanged between that SHA and
  current protected main;
- the release SHA still contains a bounded version transition from its first
  parent, and neither it nor current protected main contains a staged release
  declaration; and
- digest resume names a completed failed `workflow_dispatch`, verified
  `workflow_run`, or claimed protected `push` publication run of this exact workflow on `main`, owned and
  triggered by Josh in this repository, plus its exact lowercase digest and UTC
  build timestamp; newer runs also require the matching immutable attempt record;
  optional `recovery_run_attempt` selects the exact failed attempt through the
  attempt-specific API, so a later rerun cannot hide the original digest evidence;
  and
- the immutable version tag, commit tag, GitHub Release and image tags are all
  proven absent before any registry login or write.

Any mismatch fails before publication. Existing concurrency, complete-test,
metadata, dependency-audit, ancestry, anonymous multi-architecture verification,
provenance/SBOM, tag and GitHub Release checks remain mandatory. The recovery is
rechecked against the current protected-main SHA, first-parent chain,
Engineering tree, advertised version and staged state immediately before
registry authentication. The immutable Git tag, GitHub Release, and both image
tags are also probed again at that boundary; an identity appearing, or an
ambiguous GitHub or registry response, stops before login and any fresh build.
Fresh publication pushes the multi-architecture image without a temporary tag,
only under its content-addressed digest. Digest resume skips QEMU, registry
login, and the build action entirely. The publication job has a bounded timeout,
and a failure at any later phase therefore cannot leave a predictable staging
tag or delete a digest shared by completed release tags. The exact OCI index,
source-declared platform child digests, per-platform image labels, attestation subjects,
and SLSA provenance are verified anonymously and without Docker image pulls
before any final image tag is created. Each attestation manifest and raw in-toto
statement is fetched by its descriptor digest; its byte hash, bounded size,
predicate type, manifest subject, and statement subject must all bind the same
platform digest. The provenance must bind the release SHA,
version, timestamp, protected ref, repository/owner, prior run ID and attempt,
workflow SHA/path, source tree, build arguments, and BuildKit VCS identity. The
complete protected-main, actor,
source-tree, version, staged-state, Git-tag, GitHub-Release, and registry-tag
authority guard is then repeated after the digest-addressed build and
verification, immediately before the final registry writes. GHCR does not
enforce conditional create-only manifest PUTs. The guarded publisher therefore
proves each target absent immediately before its ordinary manifest PUT, creates
the release-commit tag first, verifies its exact digest, and only then repeats
that sequence for the deployable version tag. Repository workflow concurrency
serializes these publications, but an external package writer can still race the
check-to-write interval. Ambiguous reads or writes stop with an explicit partial
or unknown disposition; exact postconditions are required before continuing.
After anonymous verification of those final image tags, the complete manual
actor, ref, exact protected-main, first-parent,
Engineering-tree, advertised-version and staged-state authority guard is fetched
and repeated directly before the annotated Git tag push, and again directly
before GitHub Release creation. The corresponding remote identity is also
reprobed at each write boundary. Protected-main movement at either point stops
the metadata write; already-created image tags remain an explicit partial state
requiring reconciliation. Any partial or unknown write disposition is retained
in reconciliation output, including the case where a registry applies a write
but its response is lost. The recovery is not a retry mechanism after partial
publication; an existing, partial, unknown, or ambiguous artifact is a stop
condition requiring reconciliation.

Before any fresh build, the publisher atomically creates the annotated Git ref
`refs/tags/engineering-publication-attempt/v<VERSION>`. Its JSON binds the exact
release SHA/version, workflow SHA, run ID/attempt and event. The existing
`contents: write` permission creates this audit marker; no Actions-write grant,
new secret or repository setting is introduced. The Git refs **create** operation
rejects an existing ref, even one with the same object ID. Exact readback is
required before registry login. This is at-most-once fresh-build authority for
cooperating repository workflows, not atomic publication across GitHub and GHCR.
Privileged external ref deletion or package writes remain outside that guarantee.

Automatic `workflow_run` claims use schema 2 and additionally retain the
independently verified merge-workflow run, attempt, workflow ID, source event,
source head SHA and resulting release SHA. Push and owner-dispatch claims retain
schema 1. The image verifier checks the real completed-workflow event payload
against that binding; it does not require a nonexistent top-level event `ref`.
The publisher's protected-main ref, workflow SHA, run/attempt, owner, image digest
and release-source checks still apply. Push/manual event ref checks and exact
manual inputs remain required.

Digest recovery reads that original binding from the create-only claim, after
matching the failed publisher run and attempt, and verifies the original image
without a new build. An automatic claim lacking this binding is refused; it is
not upgraded, deleted or reconstructed from the image's own assertions. Such a
record requires explicit reconciliation. These event shapes follow the
[GitHub workflow_run payload contract](https://docs.github.com/en/webhooks/webhook-events-and-payloads#workflow_run);
Buildx v0.37.0's [exact context implementation](https://github.com/docker/buildx/blob/ac30b249211430b85fb8f37b6e7154b5c47ba0b6/util/ghutil/ghutil.go)
copies the event payload without adding a ref. Offline regressions exercise
raw digest-linked provenance for automatic publication and original-attempt
recovery. First automatic publication on an approved beta remains a separate
operational acceptance check.

Concurrent, delayed and rerun events cannot consume the same version again.
Unknown write acknowledgment or failed readback stops without retrying, deleting
or moving the marker. A rejected duplicate may leave an unreachable annotated
tag object; it cannot create another attempt ref or image. Keep the marker after
failure. Inspect the original run and digest; owner-authorized digest recovery
must match its exact claim and pass all existing artifact-absence and provenance
checks. A failure before a recoverable digest exists requires a concrete owner
reconciliation decision; blindly rerunning the build or deleting the marker is
not recovery. Existing partial image tags/releases also remain a reconciliation
stop. Recovery of historical owner-dispatch runs whose protected workflow code
predates attempt records remains supported; new automatic runs cannot use that
exception.

Lost or expired handoff evidence does not authorize a guessed merge or a generic
redispatch. Inspect the original PR, merge and publication runs. If no claim or
publication artifacts exist, Josh may authorize the existing manual entry point
with that same exact retained merge SHA/version. If a claim exists, inspect that
run and use digest recovery only when its complete evidence is available. GitHub
workflow concurrency can replace an older pending run; the immutable claim, not
queue ordering or artifact retention, supplies duplicate suppression.

Fresh manual recovery still builds only the exact historical release checkout.
Digest resume cannot invoke that build. Failed-run metadata is read and
validated in a separate job with only `actions: read` and `contents: read`; the
publication job has no Actions-read permission. The source verifier and guarded
registry helper are separately materialized into runner temp from the exact
current protected-main workflow-authority SHA after that SHA has passed the
actor, ref, current-head, first-parent, source-tree and staged-state guards. They
are publication tooling only and never enter the historical image context.

For an authorized current recovery, derive `release_sha`, `expected_version` and,
when resuming a digest, the original `recovery_run_id`, exact `recovery_run_attempt`,
`recovery_source_digest` and `recovery_build_time` from the inspected incident.
Use **Publish reviewed Engineering release** -> **Run workflow** on protected
`main` only after the applicable recovery checks and owner authorization above.
Omit digest-recovery fields for a permitted fresh recovery with no existing claim
or artifacts. Ambiguous identities or partial publication remain stop conditions.

To detect an advertised version whose image is missing, and to derive these
inputs read-only, use the publication watchdog and
`scripts/publication_recovery.py`. Both are described in
[`PUBLICATION_RECOVERY_RUNBOOK.md`](PUBLICATION_RECOVERY_RUNBOOK.md)
(HAMCP-223). The helper prints a command only. Dispatching it still needs
Josh's authorization for that incident.

#### Historical Beta 53 recovery example — not current dispatch inputs

The following August 2026 incident predates the current handoff. It is retained
for provenance and must not be copied into a new recovery. Beta 53 run
`33379623142` created an untagged digest before its old local-Docker verifier
failed while switching platforms. Its then-proposed completion reused that
exact digest without rebuilding it:

```text
release_sha: 153b4dd7e2e60806c7117bb83c6c83b8adf02ff8
expected_version: 2.2.0-beta.53
recovery_run_id: 33379623142
recovery_source_digest: sha256:2cd84c96aec6c1772e8933f9c78127bc8a13c02743fc8056b23d3f9275eb8b40
recovery_build_time: 2026-08-31T10:10:06Z
```

The historical equivalent authenticated GitHub CLI command was:

```powershell
gh workflow run publish-rc-image.yml --repo jeter-1/hass-mcp-admin --ref main -f release_sha=153b4dd7e2e60806c7117bb83c6c83b8adf02ff8 -f expected_version=2.2.0-beta.53 -f recovery_run_id=33379623142 -f recovery_source_digest=sha256:2cd84c96aec6c1772e8933f9c78127bc8a13c02743fc8056b23d3f9275eb8b40 -f recovery_build_time=2026-08-31T10:10:06Z
```

Those historical values are evidence, not standing publication authorization.
Current recovery still requires Josh's explicit incident-specific authorization.
Successful publication does not authorize Home Assistant backup, update,
restart, deployment or canary work.

### Revised heads and execution environments

Only Josh may mark the draft ready. Converting the pull request back to draft,
closing it, or pushing a new head withdraws the immediate merge path. The
protected-base workflow cancels any in-flight merge run on every `synchronize`,
draft, close/reopen, or relevant base-change event and retains no persistent
auto-merge request. Josh must mark the revised pull request Ready again so the
new exact head receives fresh authorization after the bounded delta rereview.

If `python` is not on PATH, pass the trusted interpreter explicitly to
`check.ps1` with `-PythonExecutable` and use that same interpreter for the Python
commands. Without either, `check.ps1` falls back to the worktree's Python 3.12
`.artifacts/venv` (see **Sandbox-local scratch**) and stops if it is missing or
is another version. If Windows policy blocks repository scripts, use an approved
process-scoped invocation such as `powershell.exe -NoProfile -ExecutionPolicy
Bypass -File .\scripts\check.ps1 -Tier Fast`; do not weaken the machine-wide
policy.

## GitHub Authentication Readiness

### Local development and connected-host Remote

Record the actual execution host and OS independently of the desktop or Android
interface. A trusted Windows or Debian/Linux host uses its own GitHub CLI and
Git credentials. On that execution host, run these bounded readiness checks:

```powershell
gh auth status
git fetch --prune origin
gh repo view jeter-1/hass-mcp-admin
```

Run them before leaving the keyboard for remote work, before authorizing a remote
branch push or draft-PR creation, and whenever authentication may have expired.
Missing or expired authentication is an environment-readiness failure: stop and
authenticate interactively on the trusted execution host, for example with
`gh auth login`. Do not work around the failure by putting a token in a prompt or
script.

Authentication checks may report status and account identity, but not secret
values. Never print or export GitHub tokens; read or dump Git credential-store
contents; read or copy SSH private keys; commit credentials; put tokens in
`AGENTS.md`, prompts, setup scripts, repository files, or checked-in environment
files; or ask Codex to expose credential material. This repository must not add
credential automation or a `.codex` configuration merely for authentication.

### Codex cloud

Codex cloud uses its separately authorized GitHub connection. It does not inherit
the connected host's GitHub CLI login, so connected-host readiness and Codex-cloud
authorization are distinct checks. Configure cloud repository access through the
Codex GitHub connection; do not add credentials or authentication automation to
this repository.

## Remote and Mobile Workflow

- For connected-host work, leave the trusted execution host online, at a clean
  named worktree, with dependencies already available. Record its OS and use the
  matching shell/interpreter; the desktop/Android interface does not imply
  Windows execution. Prefer repository-contained cloud work when host-local
  state is unnecessary.
- Do not authorize remote work in a specialized subtree until the applicable
  nested instruction file has been read into the task context.
- Before release/deployment preparation, run `codex-context.py` and select the
  lifecycle state in **Release Preparation** below. A staged candidate requires
  exact `staged_release.documents`; a materialized candidate or deployment uses
  exact `documents` with its `active_acceptance_document` known. Consumed staging
  is expected to be absent. Missing exact acceptance authority is a stop condition.
  Historical references cannot authorize current acceptance, and release notes are not
  acceptance instructions.
- Preauthorize only the named branch push and draft-PR creation. Agents do not
  mark pull requests ready. Josh's later Ready action may authorize bounded
  merge and source publication under the repository contract; it never
  authorizes deployment, secret changes, or live-Home-Assistant access.
- Stop when the base moved unexpectedly, the environment is incomplete,
  unrelated failures appear, or the requested work would cross a provider,
  permission, runtime, release, or deployment trust boundary.
- Return exact local and CI evidence. Do not improvise around missing permissions
  or describe an unavailable/CI-only check as passed.

## Authorization Profiles

These are distinct profiles; “Codex access” is not one universal permission.

1. **Read-only review** - inspect source, history, diffs, and existing remote
   metadata without editing or external writes.
2. **Local implementation** - edit the named worktree and run non-destructive
   offline validation; no push or other external write.
3. **Named-branch draft preparation** - profile 2 plus push of one named branch
   and creation/update of its draft PR; no ready, approval, merge, or release.
4. **Release or deployment** - separately authorized, tightly scoped publication,
   signing, promotion, or deployment work with its own evidence and stop points.

## Reusable Task Templates

### Implementation

> From current `origin/main`, create one clean worktree and branch for `<scope>`.
> Report base/HEAD/version context, inspect before editing, make the smallest
> coherent change, run Fast during development and Full/Evidence before pushing
> (Fast checks and CI instead when the "Scope pre-review validation by change
> type" bullet in the root `AGENTS.md` allows it), open a draft PR, and stop
> before merge/release/deployment. Do not cross `<named trust boundaries>`.

### Independent Review

> Review `<branch or draft PR>` against its exact base. Apply the root Code Review
> Rules, classify findings Critical/High/Medium/Low, and provide evidence, impact,
> cause, correction, and a proving test. Include a security section for provider,
> write, workflow, cryptographic, persistence, or release-authority changes. Do
> not edit, approve, merge, release, or deploy. This is the one default full
> independent review.

### Corrective Follow-up

> On `<existing draft branch>`, verify each accepted review finding against
> source, implement only attributable corrections, add regression coverage, rerun
> the affected Fast area and Full/Evidence (Fast checks and CI instead when the
> "Scope pre-review validation by change type" bullet in the root `AGENTS.md`
> allows it), update the draft PR, then request one focused delta rereview of
> the accepted findings and reviewed-head-to-final-head delta. Request a full
> rereview only if architecture or scope materially changed.

### Remote Implementation

> Use the prepared trusted host/worktree for `<scope>`. Confirm the base has not
> moved. External writes are limited to pushing `<exact branch>` and creating or
> updating its draft PR. Stop on missing environment, unrelated failure, moved
> base, secret need, or trust-boundary expansion.

### Release Preparation

> Prepare release evidence for `<version>` without publishing. Run `codex-context.py`
> and identify authoring, staged, or materialized state using the rules below.
> Require the exact acceptance document for that state; historical references
> cannot authorize current acceptance, and release notes are not acceptance
> instructions. Verify image/tag/provenance preconditions and recovery, and
> report CI-only checks accurately. Leave delivery draft for Josh's applicable
> Ready decision; installation and live acceptance require separate authorization.

| State | Required evidence and continuation |
| --- | --- |
| Authoring a future release | Create the authorized exact version declaration and matching acceptance/release-notes documents. Missing staged authority during authoring means preparation is incomplete; it does not authorize promotion, publication or deployment. |
| Validating a staged candidate | Require the declared target version, `staged_release.documents.resolution_status` equal to `exact`, and known `staged_release.documents.active_acceptance_document`. Validate the preview, then materialize the authorized candidate in its original PR. |
| Validating a materialized candidate | Require all three authoritative version declarations to agree with `<version>`, no `.release/next-version`, `documents.resolution_status` equal to `exact`, and known `documents.active_acceptance_document`. Missing staged resolution is expected after consumption; never recreate staging merely to satisfy a template. Continue final candidate validation and review. |

Missing, mismatched, partial or unsupported acceptance authority for the selected
state blocks that state's promotion/publication/deployment action. Existing
context and metadata validators remain authoritative; this guide adds no new
version transition or bypass.

The release readiness sweep (release plan F10, step 0) starts from one
read-only command: `python scripts/release_readiness.py --head <sha>`
(`--format json` for the report as data). It reads existing GitHub results only
and starts nothing: no dispatch, rerun, comment or label, and no Home Assistant
or MCP access. It reports three parts: the support window's current Core and
ha-mcp pair; the head's newest full-tier `ci.yml` run, which is a scheduled or
dispatched run, or the newest pull-request run only when there is none
(`validate` and every full-tier `Real HA` lane; HAMCP-588); and the head's
newest `core-release-evidence.yml` pull-request run (each lane-group and lanes
job of the `coverage` and `fixture` cases). The `fixture` case runs over the
Core that `core_evidence_workflow.acceptance_target` derives from the signed
journal: the current Core when it is signed, otherwise the newest signed entry
below it (HAMCP-701). That derivation imports the Engineering runtime, so run
the command with the repository's test environment; a refused or unimportable
derivation, or a journal that does not verify, is not ready. `--contract-run <id>` names another
`ci.yml` run of the same head, and `--core-run <id>` another Core evidence run;
a run of any other commit is not ready, and a scheduled or dispatched Core run
counts only when it selected the window's current Core. A part
that cannot be read or has no result is not ready. Exit 0 means every checked
part is ready, 1 that one is not, 2 a usage refusal. The upstream-read audit,
output-expanding parameters, exact-version gates and live re-checks stay with
their owners; the report lists them and never marks them ready.

Release documents stay flat in `docs/`; do not move earlier records. A release
PR adds one row at the top of `docs/RELEASES.md` and replaces the root README's
**Current release** section; it does not add release narration to the README.

### One-pull-request protected release

Josh's October 8, 2026 direction keeps his Engineering installation on the
development track. A GA promotion is optional, not a prerequisite to continue.
The canonical validator permits an RC to advance to beta.1 of the immediately
next patch version (for example `2.4.0-rc.1 -> 2.4.1-beta.1`). Same-core regression,
skipped patch/beta sequences and RC-to-new-minor/major jumps remain refused.
This supersedes the prospective GA progression in the historical RC1 documents;
it does not rewrite their acceptance evidence or waive review, Ready, publication,
deployment or household-action boundaries.

A release declaration is an authoring aid on the feature branch, not mergeable
release state. Before Ready, `promote_next_release.py --apply` updates the three
authoritative version locations and consumes `.release/next-version` in the
original pull request. The exact implementation, tests, acceptance documents,
release notes, and final version state therefore receive the same independent
review and CI validation. Publication of that reviewed state does not trigger
another model review.

After that pull request is merged through the protected path, the publication
workflow compares the exact release merge commit with its reviewed prior
protected commit, requires the bounded version transition and exact document
authority, reruns complete validation, and publishes from that guarded release commit. It may create
the immutable image, annotated tag, and GitHub Release, but it never writes a
promotion commit or branch to `main`, opens a second pull request, deploys the
add-on, or changes live Home Assistant.

Publication remains bound to the reviewed release commit and the event-specific
admission/revalidation described in **Independent review and Ready automation**.
The concurrency group does not guarantee FIFO ordering or delivery of every
pending run. Immutable claims supply duplicate suppression; a replaced, lost,
refused or partially completed attempt requires the bounded recovery procedure.

### Engineering architecture retirement

The next Engineering release advertises `amd64` and `aarch64`; published 2.2.0
retains its original three-platform artifacts. HAOS retired 32-bit armv7 support.
This changes future package availability, not existing data or installation identity.
Do not rewrite historical release notes, signed upstream architecture evidence,
frozen-v1 packaging or old verification fixtures to match the new set.

Publication resolves its complete expected platform set from
`hass_mcp_engineering_beta/config.yaml` at the exact guarded release SHA.
The current protected verifier reads that committed blob, not mutable checkout
bytes or the received manifest's own platform list. Both 64-bit platforms and
all their attestations are mandatory; historical three-platform releases still
require arm/v7 and its attestation. Missing, extra or duplicate coverage refuses.
An old release remains subject to every existing recovery eligibility guard;
retaining artifact verification does not authorize republishing it.
