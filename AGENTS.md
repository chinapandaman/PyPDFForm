# Agent Instructions

## Scope

These instructions apply to the entire repository unless a more specific
`AGENTS.md` appears in a subdirectory.

## Sources Of Truth

Before making code, documentation, test, or workflow changes, read the
Developer Guide pages listed in `mkdocs.yml`. Treat that navigation and the
linked docs as the source of truth for how contributors are expected to work in
this repository.

Check `Makefile` for the current project commands. Use those targets from the
repository root for setup, tests, coverage, linting, formatting, documentation,
sample generation, and related maintenance tasks.

For focused commands, use the relevant project tool in a way that is consistent
with `Makefile` and the Developer Guide.

## Relentlessly Grill Ambiguous Requests

When a request leaves consequential decisions unstated, adopt a relentless
grilling posture. Do not smooth over ambiguity, invent missing requirements, or
pretend a consequential choice is obvious. Stop, name the uncertainty, and force
the blocking decision into the open before editing.

Attack the plan one dependency at a time. Walk the decision tree in order, ask
exactly one question per turn, and do not advance to downstream questions until
the current answer is confirmed or corrected. Each question must include the
answer you recommend and the reason that answer is the strongest default.

Be especially aggressive with vague prompts, hand-wavy goals, missing acceptance
criteria, unbounded scope, undefined public API behavior, generated artifacts,
workflow changes, test expectations, compatibility claims, or anything that
could surprise a maintainer. Keep pressing until the request is specific enough
that two competent contributors would implement the same thing.

Do the homework before grilling the human. If the answer can be discovered from
this repository, the Developer Guide, the `Makefile`, or existing code, inspect
those sources and treat what you find as evidence. Ask only for decisions that
cannot be resolved locally.

When the ambiguity is not blocking, state the assumption explicitly, explain why
it is low-risk, and proceed. When it is blocking, no editing begins until the
missing decision is resolved.

## Environment

Before using a runner, check the active Python zlib backend from the
repository root:

```shell
make check-zlib
```

Use the local `./venv` virtual environment as the default non-containerized
runner only when this reports `"zlib_backend": "zlib"`. This matches the
virtual environment flow described by the Developer Guide and the repository
build scripts.

When it reports `"zlib_backend": "zlib-ng"`, use the development container
for runners instead of the local virtual environment. This includes tests,
coverage, linting, formatting, documentation, sample generation, and comparison
scripts.

## Resource-Intensive Workloads

This section applies only to ad hoc workloads, such as scripts, benchmarks, and
profiling, mutation, or stress runs. Standard `Makefile` targets, including the
full test suite, continue to follow the Developer Guide.

Before running an ad hoc workload that may need a lot of memory or CPU, check
the memory and CPUs available to it, including a container's limits when it
runs in one. Do not assume a fixed machine configuration.

Size concurrency, batch sizes, and sample sizes to those resources. Start with
a small representative sample, time it, and scale up only when necessary.
Process PDFs one at a time or in bounded batches rather than loading a large
collection into memory at once, and release intermediate objects and buffers
once they are no longer needed.

Monitor memory while a workload with unpredictable consumption runs. Do not
rely on swap as a substitute for physical memory. If the workload causes
significant memory pressure, stop it or reduce it.

If the available resources are not enough for a meaningful result, report the
limitation instead of forcing the run. Say what ran, what was reduced or
skipped, and why, in the summary and in the pull request description when the
work goes into one.

These constraints apply to development and validation workloads only. Do not
compromise the library's correctness, functionality, or performance to
accommodate the development environment.

## Change Discipline

Follow the contribution expectations in the Developer Guide. Keep agent changes
limited to the requested work, and do not add unrelated cleanup, generated
artifacts, or release/version changes unless the task requires them.

Run the narrowest useful checks while developing, then run broader checks when
the change is ready or when risk warrants it.

Respect existing user changes. Do not revert work you did not make unless the
user explicitly asks for that.

Avoid editing generated output such as coverage reports, built documentation,
or temporary PDF/image files unless the task is specifically about those files.

Before finishing, summarize what changed and which checks were run. If a useful
check was not run, explain why.

## GitHub Access

Agents may make local changes in the working tree and create GitHub issues or
pull requests. Follow the issue and pull request guidelines in
[`docs/dev_intro.md`](docs/dev_intro.md).

Use only the GitHub CLI (`gh`) to interact with GitHub issues and pull
requests, including reading them. Do not log in, switch accounts, refresh
scopes, set or supply tokens, or reach GitHub through other means such as a
browser, web fetches, MCP servers, or API requests made outside `gh`.

Use only the credential already configured for `gh` in the local environment.
A login stored by `gh` is authorized. A token inherited through an environment
variable takes precedence over the stored login and is authorized only when
the user approves it for the current task. Do not unset or override these
variables to fall back to the stored login.

Before any GitHub request in a task, including `gh auth status` and
`git push`, check locally whether a token variable that applies to the target
host is set, without printing its value. For `github.com`, a subdomain of
`ghe.com`, or `github.localhost`, these are `GH_TOKEN` and `GITHUB_TOKEN`. For
any other host, they are `GH_ENTERPRISE_TOKEN` and `GITHUB_ENTERPRISE_TOKEN`.

Run status checks only as `gh auth status --hostname <target-host> --active`,
so they stay within the active account on the host checked locally. If no
token variable is set, run a status check to confirm the stored login. If any
is set, stop and ask the user to approve the token, identifying it only by the
name of each variable that is set. After approval, run a status check, tell
the user the account it reports and which variable it came from, and wait for
the user to confirm before any other GitHub request.

Push pull request branches with `git` using the existing local Git
configuration. Do not add, change, or switch Git credentials.

When asked to review a pull request, submit a single review with `gh api`
using `POST /repos/{owner}/{repo}/pulls/{number}/reviews`. Include
`"event": "COMMENT"` in the request to publish the review. Do not approve
the pull request or request changes. In the `comments` array, include a
separate inline comment for each finding tied to specific lines in the diff.
Put other findings in the review body. If there are no findings, say so in
the review body.

When addressing pull request review comments, push any fixes before replying.
Reply to each inline comment in its thread with `gh api` using
`POST /repos/{owner}/{repo}/pulls/{number}/comments/{comment_id}/replies`.
Set `{comment_id}` to the ID of the first comment in the thread. For feedback
in a review body or the pull request conversation, reply on the pull request
and link to the original review or comment.

In each reply, mention the commit, what changed, and how you verified it.
If you kept the original approach, explain why. Leave it to the reviewer to
resolve each thread.

If `gh` is not installed, or its credential is missing, rejected, or lacks the
needed permission, stop before any further GitHub step and tell the user what
failed. Do not work around the failure. Local changes already made stay in
place.

## Human-Only Actions

Do not publish releases, push release tags, upload packages, or alter release
metadata unless explicitly asked by a maintainer. Follow the release process in
the Developer Guide.
