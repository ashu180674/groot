# Contributing to Groot

Issues and pull requests are welcome. Report vulnerabilities privately through
[GitHub security advisories](https://github.com/rajtoshranjan/groot/security/advisories/new),
not in a public issue.

## Before you start

Read [AGENTS.md](AGENTS.md) for the project's conventions and
[docs/architecture.md](docs/architecture.md) for the layers and how to extend them.

**Adding a capability** never means editing the agent loop:

- **Another service** (Jira, Slack, a home server) is an existing MCP server the user
  adds, with no code here. To offer it ready-made, add a preset to
  [`config/mcp_presets.toml`](config/mcp_presets.toml).
- **A server of Groot's own** is only for what must stay under Groot's rules. It lives in
  `src/groot/servers/<name>/`, with an entry and an explicit permission level in
  [`config/servers.toml`](config/servers.toml).

## Run the checks

On Ubuntu, install `libportaudio2` first. Then, from the repo root:

```sh
uv sync --locked --all-extras
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy
uv run --no-sync pytest -ra
uv build
```

`uv run ruff format .` fixes formatting. Tests never contact a real model or Google,
so you need no API keys.

The [CI workflow](.github/workflows/ci.yml) runs these checks on pull requests and pushes
to `master`, with tests on Ubuntu and macOS. It uses the Python version in
`.python-version`, checks that `uv.lock` matches the project and checks the shell scripts'
syntax. The macOS job also builds the helper with
[`clients/macos/build.sh`](clients/macos/build.sh) and verifies its signature. It signs ad
hoc, so no personal certificate is needed.

## Open a pull request

- Add or update tests in Arrange, Act, Assert form, and make sure every check passes.
- Keep the [safety guarantees](docs/features.md#18-safety-and-privacy): nothing goes out
  without the user's confirmation, Google write scopes only when turned on, and no content
  in the usage log or log files.
- Update the guide in `docs/` when behaviour or a setting changes. Keep the
  [README](README.md) short and link to the guide from there.
