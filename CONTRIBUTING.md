# Contributing

Publishers all over run this workflow, in their own repositories, minutes after `v1` moves.
A change here is small, tested and explained.

A question about a listing or a run goes to Ai-OPs on the portal's Support page. This
repository has no issues. A vulnerability goes where [SECURITY.md](SECURITY.md) says.

## Set up

You need Python 3.12 on Linux, and Git.

```bash
python3.12 scripts/install_tools.py   # the tools of uv.lock and actionlint, into .venv
scripts/check.sh                      # every check that builds nothing
.venv/bin/python scripts/lock.py fixtures 1.x 1.3.3   # build the test listings as a run does
```

`scripts/check.sh` runs what CI's Checks job runs. With `GH_TOKEN` set, zizmor also asks
GitHub about the pinned actions. The version of actionlint and the hashes of its downloads
are in `scripts/install_tools.py`, where Dependabot does not see them. Raise them by hand.

## Pull requests

Open a pull request from a fork. The repository keeps no branch but `main`. A code owner
approves each one, and `ci-ok` has to pass.

- **What runs in a publisher's repository uses Python's standard library alone.** Those are
  `marketplace.py`, `build_inputs.py` and the modules they import.
- **What came from a repository, a release or the portal is written through `runner.py`**,
  so it can start no workflow command and no markup.
- **An action is one of GitHub's own**, pinned to a full commit with its tag in a comment.
- **`contract/` is copied.** The door's schema and the codes are the portal's own files,
  byte for byte. Copy them again when they change there, because a portal accepts no release
  with a schema it does not have. The answers in `contract/fixtures/door/` were recorded from
  the portal, and are recorded again when the schema changes what they hold.
- **The README's tables are rendered.** After a change to an input, an output, a job, a
  code, a line or an example, run `.venv/bin/python scripts/check_repo.py --write`.
- **A change a publisher can notice has a line in `CHANGELOG.md`**, under the next version.

## What cannot change

Callers name `v1`, so for as long as the version starts with 1 none of these changes or goes
away. `scripts/check_release.py` refuses a release that does it.

- The inputs, their types and their defaults, and no new input is required.
- The `results` output, its fields and its outcomes.
- The jobs, their names and their permissions.
- The portals' names, addresses and audiences.
- The codes, and what a run does on each.
- The hashes of a lock.

Each of them but the permissions can be added to. A new job may ask for no more than
`contents: read` and `id-token: write`, which is all that callers grant. A lock can be taken
away when something in it is unsafe.

What a full release adds stays for good, even if `v1` never names that release. Publish an
`-rc.1` first for anything that adds an input, an output, a job or a code. What a pre-release
adds can still be changed.

## Lock a new builder

1. Run `.venv/bin/python scripts/lock.py add 1.x <version>`. It checks that Koios's release
   published the builder on PyPI, that every package it locks was there before the builder,
   and that OSV knows none of them as malicious.
2. Run `.venv/bin/python scripts/check_repo.py --write`, and the fixtures with the new
   builder.
3. Open a pull request with the lock, `lines.json`, the README and the changelog's line.

A new Koios line is a row in `lines.json`, with its Python and its kinds, before the first
`add`. The portal has to know the line before a release can name it.

## Release

Two of the maintainers take part in each step that a publisher would notice. A portal is in
service when `contract/portals.json` says `"in_service": true` for it. The guard of `v1` and
the daily watch ask those portals alone, and name the ones they left out.

1. **Run the Release workflow** on `main` with the next version. Its Check job says what the
   version has to be and why. Someone who did not start the run approves the `release`
   environment. The release is then published, and cannot be changed. `v1` stays where it is.
2. **Accept the release on each portal in service**, on Staff › Moderation › Workflows. A
   portal signs in no run at a commit it has not accepted.
3. **Publish from a test repository** that calls the release by its commit: a library, a
   stack and a pull request.
4. **Run the Move v1 workflow** with the version. It asks each portal in service whether it
   accepts the release, and someone else approves the `v1` environment.

A pre-release, such as `v1.3.0-rc.1`, goes through steps 1 to 3 on the dev portal, which
accepts it for 14 days. `v1` never names one.

A release that `v1` no longer names stays accepted for at least 30 days, which is how long
GitHub lets a publisher run a job of it again.

### When the marketplace opens on a portal

1. Accept the release `v1` names on that portal.
2. Merge a pull request that sets the portal's `in_service` to `true`.

In the other order, the watch fails and `v1` cannot move until the release is accepted.

### Take a release back

1. **Run Move v1** with the version before it. New runs of `@v1` and a publisher's *Re-run all
   jobs* then take that one. A run of a pull request can hold up Move v1 and Release, because
   any workflow of the repository can name their concurrency group. Cancel that run.
2. **Only when the release is unsafe:** have staff of each portal in service block the commit,
   for the callers that pin it and for *Re-run failed jobs*: Staff › Moderation › Workflows,
   open the release, **Block the commit**, with a reason. Every run at the commit then fails
   with `WORKFLOW_NOT_ACCEPTED`, an upload in progress included. If only a builder is bad,
   **Block** its lock there instead.
3. **Release the correction** as the next version, and move `v1` to it.

The first release has none before it. If it is only broken, leave `v1` where it is and release
the correction. If it is unsafe, start at step 2: every publisher's run then fails until the
correction is released, accepted and named by `v1`.

A correction keeps what the release added, because `check_release.py` compares it with the
newest full release and not with the one `v1` names.

## Settings of the repository

The rulesets are the files in `.github/rulesets/`. GitHub does not read them there: import
each one on Settings › Rules › Rulesets, and import it again after it changes here.

The Watch workflow reads these each day and fails when one is not so:

- `v1` names a commit that each portal in service accepts, and each tag names the commit it
  was accepted at.
- Every release is immutable, and every `v*` tag but `v1` has a release.
- There is no branch but `main` and those GitHub makes itself.
- The repository is public once `v1` exists, with issues, the wiki and discussions off and
  private vulnerability reporting on.
- `main` requires a code owner's approval and `ci-ok`, and cannot be deleted or
  force-pushed. A push after the approval needs another one: the ruleset dismisses stale
  approvals, or requires approval of the most recent push.
- A ruleset limits who creates, moves and deletes `v*` tags.
- The environments `release` and `v1` need the approval of someone other than who started the
  run, and take `main` alone.

A workflow's token cannot read these, so a maintainer looks at them after any change to the
settings:

- Immutable releases are on.
- The tag ruleset is bypassed by deploy keys alone, and there is one deploy key. Its private
  half is the secret `TAG_DEPLOY_KEY` of the environments `release` and `v1`, and is kept
  nowhere else.
- Nobody bypasses the ruleset for `main` or the environments' reviewers, administrators
  included.
- Actions runs a pull request from any outside collaborator only after a maintainer approves
  the run, and not a first contributor's alone.
- Actions may use only GitHub's own actions, each pinned to a full commit, and a workflow's
  token reads by default.
- Secret scanning and push protection are on.
- No GitHub App but Dependabot and no automation account has write access.

GitHub turns a schedule off after 60 days without a commit, and sends the mail about a failed
one to whoever last changed the `cron` line.
