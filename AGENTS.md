# Ai-OPs Marketplace publishing workflow

`.github/workflows/publish.yml` is a reusable GitHub Actions workflow. Publishers call it at
`@v1` from their own repositories, and it publishes their listings on the Ai-OPs Marketplace.
What is merged here runs in other people's repositories once `v1` moves, with a token that
signs in as them. This repository and everything written in it is public.

Read [README.md](README.md) for what the workflow promises publishers, and
[CONTRIBUTING.md](CONTRIBUTING.md) for the checks, the release steps, the settings and what
cannot change.

## Boundaries

- Never push a tag, move `v1`, publish a release, approve an environment or change a setting.
  Those are a maintainer's steps.
- Never write a token, a grant, a private address, the name of a private repository or an
  internal document into a file, a commit or a pull request.
- Never edit a file under `locks/` by hand, or `contract/door.schema.json` and
  `contract/codes.json` at all: they are the portal's.
- Never add a dependency to a script that runs in a publisher's repository, or a permission, a
  secret or an action that is not GitHub's to `publish.yml`.

## Layout

| Path | What it is |
| --- | --- |
| `.github/workflows/publish.yml` | The workflow publishers call: the jobs Find, Build and Publish |
| `scripts/marketplace.py` | What Find and Publish run. `plan.py` chooses each listing's file, `door.py` speaks to the portal, `github.py` to GitHub, `files.py` takes what the builds left and `runner.py` writes logs, outputs and the summary |
| `scripts/build_inputs.py` | What Build runs: reads what a library or a stack needs without running it |
| `scripts/lock.py`, `locks/` | The builders of each Koios line, each installed by hash |
| `scripts/run_build.py` | Runs the steps of the Build job on this machine, for the fixtures |
| `contract/` | What the portal and the workflow agree on, the portals and which are in service, and answers recorded from the portal |
| `examples/` | The file a publisher commits. The portal gives the same text |
| `.github/rulesets/` | The rules for `main`, other branches and `v*` tags, which a maintainer imports on GitHub |
| `scripts/check*`, `scripts/watch.py` | CI, the release, the guard of `v1` and the daily watch |

## Work here

```bash
python3.12 scripts/install_tools.py                   # once
scripts/check.sh                                      # before every commit
.venv/bin/pytest -q tests/test_plan.py                # one file
.venv/bin/python scripts/lock.py fixtures 1.x 1.3.3   # after a change to Build or a lock
.venv/bin/python scripts/check_repo.py --write        # after a change the README shows
```

- Test on what a publisher or the portal relies on. `tests/stubs.py` stands in for GitHub and
  the portal over HTTP, and answers with what the portal was recorded to say.
- A code that a script raises is in `contract/codes.json`. A new one starts in the portal.
- Say why in a comment only where the code cannot, in one or two lines.
- Write American English in plain technical words, in files, messages and commits. A message a
  publisher sees says what happened and what to do.
