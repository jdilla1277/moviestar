# Moviestar development guide

Moviestar is a Python CLI for deterministic, agent-driven video editing. The
package lives in `app/`, tests live in `app/tests/`, and repository helpers live
in `bin/`.

## Setup

Moviestar requires Python 3.10 or newer and FFmpeg plus ffprobe on `PATH`.

```bash
python3 -m venv app/.venv
source app/.venv/bin/activate
python -m pip install -e './app[transcribe]' pytest
```

Use `bin/test` for the fast test suite and `bin/test --run-slow` for the full
suite. Run `bin/preflight` before every push.

## Development rules

- Use red/green TDD: add a failing test, implement the smallest fix, then
  refactor while green.
- Work on a feature branch. Never commit directly to `main`.
- Check open pull requests before editing shared code.
- Preserve structured JSON output and deterministic, non-destructive behavior.
- Keep local and Cloud behavior contracts in sync. Before changing clocks,
  frame selection or response meaning, check the Cloud worker/service, remote
  CLI and hosted MCP counterparts. Reuse fixture expectations and verify both
  paths; track unfinished counterparts and keep parity explicitly pending.
  Distinguish local tests from installed-worker/deployment and live acceptance.
- Send progress narration to stderr; keep stdout machine-readable.
- Do not commit generated media, environments, secrets, credentials, user data,
  or material copied from private repositories.
- Do not add a dependency or bundled asset without recording and checking its
  redistribution terms.

## CI failures block readiness

Before marking a PR ready or recommending merge, run `gh pr checks PR --watch
--fail-fast` and inspect the completed checks for the exact current head. Passing
focused/local tests does not establish that broad CI passed. A failed test is a
blocker even when it also fails on main: diagnose and fix it, then rerun the
actual failing platform and broad suite. Do not carry it into the next feature
as an accepted baseline or call the PR ready with an unrelated failure note.
Never skip/xfail a regression, weaken a valid assertion, or suppress a failed
check just to get green. If a test expectation is wrong, replace it with a
stronger independent oracle and preserve coverage of the original behavior.

Pending, cancelled or unavailable CI is not green. Keep the checkpoint explicitly
blocked/draft if checks cannot run; report infrastructure failures separately
from test failures. An owner may explicitly choose an exception; an agent must
not infer one from a request to make progress. Manual merge/release boundaries
still apply.

## Pull requests

Open every pull request with two plain-language sentences before any headings or
lists. The first says what an agent or user can now do; the second says what was
missing or broken before.

Agents must never merge pull requests or enable auto-merge. They may prepare a
green pull request, then must hand the merge to a human repository owner. The
same explicit-owner boundary applies to publishing packages, creating releases,
changing repository visibility, and configuring credentials.
