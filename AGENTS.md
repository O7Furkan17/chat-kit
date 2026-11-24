# Agent guide

Instructions for coding agents working in this repository. Human contributors
follow the same rules in [CONTRIBUTING.md](CONTRIBUTING.md).

## Layout

- `contract/`: the wire contract. `schema/` is generated from the Python
  models and must not be edited by hand. `fixtures/` holds recorded
  conversations that both sides replay in tests.
- `python/`: the server core (`src/chat_kit/`).
- `typescript/core`, `typescript/client`, `typescript/react`: the npm
  packages. `client` depends on `core`; `react` depends on both.

## Checks

Run these before you finish a change. All of them must pass.

```bash
pnpm format:check && pnpm lint && pnpm typecheck && pnpm test && pnpm build
cd python && uv run ruff format --check && uv run ruff check && uv run pyright && uv run pytest
```

## Rules

- English only, in code, comments, commit messages and documentation.
- Keep the repository free of plans, design notes, decision logs and
  references to private projects.
- TypeScript: named exports only. Exported functions declare their parameter
  and return types (ESLint enforces both).
- Every public API has a TSDoc comment or a Google-style docstring.
- Comments explain why, not what. No commented-out code and no `TODO` without
  an issue link.
- A change to the wire contract updates the Python models, the generated
  schema, the TypeScript types and the fixtures in the same pull request.
- Tests go in the package's `tests/{unit,integration,contract}` folder. Write
  only tests that protect user-visible behaviour or the contract.
- Pull request titles follow Conventional Commits with one of the scopes listed
  in CONTRIBUTING.md.
