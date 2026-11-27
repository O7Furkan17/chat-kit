# Contributing to chat-kit

Thank you for your interest in improving chat-kit. This guide covers the
setup, the workflow and the rules every change follows.

## Prerequisites

- Node.js 22.12 or later (the repository pins 24 in `.node-version`)
- pnpm 11 (`packageManager` in `package.json`)
- uv, which installs the Python version the project needs

## Setup

```bash
pnpm install
cd python && uv sync
```

## Commands

TypeScript, from the repository root:

| Command             | What it does                    |
| ------------------- | ------------------------------- |
| `pnpm format:check` | Checks formatting with Prettier |
| `pnpm lint`         | Lints with ESLint               |
| `pnpm typecheck`    | Type-checks every package       |
| `pnpm test`         | Runs every test project         |
| `pnpm build`        | Builds every package            |
| `pnpm publint`      | Checks the built packages       |

The wire contract, from the repository root (needs both uv and pnpm):

| Command                  | What it does                                                                   |
| ------------------------ | ------------------------------------------------------------------------------ |
| `pnpm contract:generate` | Regenerates the JSON Schema, the TypeScript types and the golden fixtures      |
| `pnpm contract:check`    | Fails if the schema, the types or the fixtures are out of date with the models |

Python, from `python/`:

| Command                      | What it does               |
| ---------------------------- | -------------------------- |
| `uv run ruff format --check` | Checks formatting          |
| `uv run ruff check`          | Lints                      |
| `uv run pyright`             | Type-checks in strict mode |
| `uv run pytest`              | Runs the tests             |

## Branches and pull requests

- `main` holds released code. `dev` is the integration branch.
- Branch from `dev` and open the pull request against `dev`.
- Pull requests are squash-merged, so the pull request title becomes the commit
  message.
- `main` only moves forward to a commit already on `dev`. History stays linear.
- A pull request from a branch of this repository gets one automatic review
  from Claude when it is opened or marked ready for review. A maintainer
  decides which of its comments to act on.

## Commit messages

Pull request titles follow
[Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/), and CI
checks them:

```
feat(client): resume the stream from the last sequence number
fix(react): keep the composer focused after sending
```

Scopes: `contract`, `python`, `core`, `client`, `react`, `examples`, `ci`,
`deps`, `docs`, `repo`. A breaking change adds `!` after the scope.

## Code style

Formatting and most rules are enforced by tooling. The rest:

- English only, in code, comments, commits and documentation.
- TypeScript: named exports only; explicit types on everything exported;
  kebab-case file names; `PascalCase` for types and components, `camelCase` for
  values and functions, `UPPER_SNAKE_CASE` for constants.
- Python: full type annotations; Google-style docstrings.

## Comments

- Document every public API: TSDoc in TypeScript (`@param`, `@returns`,
  `@throws`, `@example`), Google-style docstrings in Python.
- Inline comments explain why the code is written this way, not what it does.
- Do not commit commented-out code, author or date notes, or a `TODO` without
  a link to an issue.
- Write comments as full sentences.

## Tests

Each package keeps its tests in `tests/`, grouped by kind:

| Folder         | Covers                                                                  |
| -------------- | ----------------------------------------------------------------------- |
| `unit/`        | Pure logic through its public API                                       |
| `integration/` | Real parts working together; fakes only at the network, model and clock |
| `contract/`    | Replays the shared fixtures in `contract/fixtures/`                     |
| `support/`     | Shared helpers, fakes and builders; holds no tests                      |

Write a test when it protects behaviour a user relies on or the wire
contract. Do not test types, trivial accessors or framework behaviour, and do
not use markup snapshots. A bug fix comes with one test that fails without it.

## Reporting security issues

See [SECURITY.md](SECURITY.md).
