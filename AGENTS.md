# Agent instructions

## Repository map

- `workspace.blood`, `package.lock`: Blood `0.0.25` workspace manifest and locked package hashes (`http` and its transitive packages).
- `mcp_gateway/`: `mcp-gateway` executable — Streamable HTTP (`/mcp`) gateway in front of one stdio MCP (Model Context Protocol) server.
- `mcp_bridge/`: `mcp-bridge` executable — stdio-to-HTTP bridge using OAuth 2.1 with PKCE (Proof Key for Code Exchange) or static headers, compatible with `mcp-remote` 0.19 files.
- `gatekit/`: shared HTTP wire framing (`wire.blood`) and stdio child link (`link.blood`).
- `mcpkit/`: `fetch.blood` — HTTP and SSE (server-sent events) client delegated to system `curl` via stdin (keeps secrets out of `argv` and TLS on OpenSSL).
- `jsonkit/`: pure JSON helpers (`caps: []`).
- `parity/mcp_gateway.py`, `parity/mcp_bridge.py`: end-to-end behavioral test suites against local loopback fakes.
- `.github/workflows/`: `ci.yml` (required `verify` check on PRs and pushes to `main`) and `release.yml` (attested `v*` tag releases).

## Toolchain and commands

Run commands from the repository root on Linux x86_64 with Blood `0.0.25`, `clang-19`/`lld-19`, `curl`, and `python3`:

```bash
export BLOOD_CC=/usr/bin/clang-19
unset BLOOD_DB

# Fetch locked Blood packages (required on a fresh checkout or cold cache)
blood pkg fetch

# Type-check, lint, and unit tests
make check lint test

# Build release binaries into build/mcp-gateway and build/mcp-bridge
make build

# Run full behavioral suites (21 gateway cases + 23 bridge cases)
make parity
```

Targeted checks during iteration:
- Unit tests: `blood test mcpkit` or `blood test mcp_bridge`
- Single behavioral case: `python3 -B parity/mcp_gateway.py build/mcp-gateway <case_name>` or `python3 -B parity/mcp_bridge.py build/mcp-bridge <case_name>`
- Optional side-by-side comparison against Node originals:
  `MCP_PROXY_BIN=/path/to/mcp-proxy.mjs make parity-gateway` and `MCP_REMOTE_BIN=/path/to/mcp-remote/dist/proxy.js make parity-bridge`

Before handoff, run `make check lint test parity` and confirm zero warnings and zero failures.

## Blood workspace rules

- After adding or changing a dependency in any `package.blood`, run `blood pkg lock` and commit the updated `package.lock`.
- Keep package `caps` minimal (`jsonkit` stays `caps: []`). Do not widen `caps` or `workspace.blood` grants without explicit justification.
- Do not switch `mcpkit/fetch.blood` from system `curl` to Blood's experimental TLS stack.

## Security and compatibility invariants

Do not relax any of the following without updating `SECURITY.md` and adding regression coverage:

- **`mcp-gateway`:**
  - Constant-time `X-API-Key` validation runs on HTTP headers before reading the request body (`gatekit/wire.blood`, `mcp_gateway/relay.blood`).
  - `MCP_PROXY_API_KEY` is read from env and stripped from the child process environment.
  - Request body cap (4 MiB), call timeout (300 s), and child stdout line cap (64 MiB in `gatekit/link.blood`) stay enforced.
  - Empty `Mcp-Session-Id` never cancels another caller's in-flight request.
  - `server/discover` returns JSON-RPC (remote procedure call) error `-32601` so MCP `2026-07-28` clients fall back cleanly to `2025-11-25` `initialize`.
- **`mcp-bridge`:**
  - Stay format-compatible with `mcp-remote` 0.19 files under `$MCP_REMOTE_CONFIG_DIR/mcp-remote-v1/<md5>_{tokens,client_info,refresh_in_progress}.json`.
  - Write credential files atomically with mode `0600`; serialize rotating refresh-token renewals with OS `flock`, fresh-file checks, and lease heartbeat (`mcp_bridge/store.blood`, `mcp_bridge/oauth.blood`).
  - Send refresh tokens only to the issuer that minted them; keep `allowed_endpoint` blocking plaintext and loopback HTTP redirects for remote `https://` servers.
  - Pass URLs, headers, and bodies to `curl` only via stdin, never in `argv`.
  - Never renew tokens against a copy of a live `~/.mcp-auth` store (rotating refresh tokens would invalidate the original).

## Contribution and CI rules

- `main` is protected by a ruleset and `.github/CODEOWNERS` (`* @AutomatorAlex`).
- Work on a feature or fix branch and open a pull request.
- Squash merge only.
- Pin every third-party GitHub Action in `.github/workflows/` to a full 40-character commit hash with a version comment.
- Keep `ci.yml` read-only (`permissions: contents: read`).
- In `release.yml`, no job that builds or tests may hold release-publishing credentials.
- Never commit secrets, real `~/.mcp-auth` files, or private infrastructure details.
