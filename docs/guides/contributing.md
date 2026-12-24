# Contributing

The [development guide](https://github.com/jesse-slaton/python/blob/main/DEVELOPMENT.md)
has the details of every step. This page is the short path from a clone to a merged
pull request:

```mermaid
flowchart TB
  commit([git commit]) --> precommit["pre-commit hook<br>secrets, spelling, Markdown, workflows, characters"]
  precommit --> message["commit-msg hook<br>conventional commit, characters"]
  message --> push([git push])
  push --> prepush["pre-push hook<br>signatures, then the local gate"]
  prepush --> pr([Pull request])
  pr --> required["Required checks<br>Lint, Test, Security, CodeQL"]
  pr --> other["Other checks<br>Typecheck, Characters, Windows locks, Build site"]
  required --> review["One approval, all threads resolved"]
  review --> merge([Squash merge to main])
  merge --> deploy["Deploy site"]
```

## Set up once

1. Install [uv](https://docs.astral.sh/uv/). It brings the right Python, and runs
   every other tool from the repository's hash locks.
2. Install [pre-commit](https://pre-commit.com/) and the git hooks. Without pre-commit
   the commit hooks print a warning and skip most of their checks:

    ```bash
    uv tool install pre-commit
    bash scripts/install-hooks.sh
    ```

    Do not run `pre-commit install`; it would replace these hooks.

3. Set up [commit signing](https://docs.github.com/authentication/managing-commit-signature-verification).
   `main` accepts signed commits only, and the pre-push hook checks for them.

## Make a change

1. Start a branch from `main`.
2. Change the code, its tests and its docstrings together. The
   [standards](standards.md) say what a change needs; the reference pages on this site
   [follow from the docstrings](documentation.md#change-a-reference-page).
3. Run the checks you touch, or all of them:

    ```bash
    nox -s lint typecheck tests
    nox -s full
    ```

    [Task runner](https://github.com/jesse-slaton/python/blob/main/DEVELOPMENT.md#task-runner-nox)
    explains how to start nox with uv and lists every session.

4. Commit with a [conventional commit](https://www.conventionalcommits.org/) message,
   for example `fix(update-catalog-fetcher): ...`.
5. Push. The pre-push hook checks the signatures and runs the
   [local gate](https://github.com/jesse-slaton/python/blob/main/DEVELOPMENT.md#git-hooks-and-the-local-gate),
   which covers the static checks but not the tests.

To add or upgrade a tool that CI installs, see
[updating CI tool pins](https://github.com/jesse-slaton/python/blob/main/DEVELOPMENT.md#updating-ci-tool-pins).

## Open the pull request

Write `Closes #N` or `Part of #N` in the description: the pull request then takes over
the labels and the milestone of that issue.

It can be merged when the required checks pass, a reviewer has approved it and every
review thread is resolved. Each pull request becomes one commit on `main`.

Report a vulnerability in private, as the
[security policy](https://github.com/jesse-slaton/python/blob/main/SECURITY.md)
describes, and not in an issue or a pull request.
