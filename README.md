<p align="center">
  <img src="assets/cover.png" alt="bloodgate — Native MCP Gateway and OAuth Bridge written in Blood" width="100%" />
</p>

# bloodgate

**Share one [MCP](https://modelcontextprotocol.io) server across multiple coding sessions.** On Linux x86_64, `mcp-gateway` serves one local stdio process over Streamable HTTP. `mcp-bridge` connects a stdio client to a hosted server and can reuse an existing `mcp-remote` 0.19 login.

Both are native binaries written in [Blood](https://github.com/anomalyco/blood). In our [benchmarks](#performance), a typical gateway used **5–17 MiB** of RAM compared with **~125 MiB** for the Node.js `mcp-proxy` wrapper.

## Try bloodgate

[Install the binaries manually](#installing) or give your coding agent the [bloodgate-setup skill](skills/bloodgate-setup/SKILL.md). The skill uses the GitHub CLI to verify the release and runs a local demo without touching your MCP logins or client settings.

```bash
npx skills add Everyday-Workflows/bloodgate --skill bloodgate-setup
```

That command installs the instructions. To skip `npx`, open a checkout in your agent and ask it to follow `skills/bloodgate-setup/SKILL.md` directly. Try one of these prompts:

> Use bloodgate-setup to test both binaries locally. Leave my client config unchanged.

> Use bloodgate-setup to share my local MCP server across two sessions. Show me the config change first.

> Use bloodgate-setup to migrate one `mcp-remote` connection and keep my existing login.

Share a server only between trusted sessions that can use the same account and server state. See [usage](#usage) and [limitations](#scope--limitations).

## Performance

Measured on Linux x86_64 against Node.js `mcp-proxy@6.7.19` and `mcp-remote@0.19` using the same local backends:

| Metric | Node (`mcp-proxy` / `mcp-remote`) | Blood (`bloodgate`) | Improvement |
|---|---:|---:|---|
| Binary size (Linux x86_64, `glibc 2.34+` PIE) | Node + `node_modules` | **776 KiB** (`mcp-gateway`) / **987 KiB** (`mcp-bridge`) release (`918 KiB` / `1.1 MiB` local) | Self-contained native binaries (no Node runtime) |
| Gateway cold start | 237 ms | **16.6 ms** | **14× faster** |
| Bridge cold `initialize` | 205 ms | **6.5 ms** | **31× faster** |
| Typical gateway RSS | ~125 MiB | **5–17 MiB** | **~7–24× less RAM** |
| Typical bridge RSS | ~122 MiB | **5–16 MiB** | **~8–25× less RAM** |
| 19 live bridges combined (16 `mcp-gateway`, 8 with `mcp-bridge`, + 3 sibling Blood gateways) | ~3.0+ GiB | **694 MiB**\* | **~4.5× less RAM (~2.3 GiB freed)** |
| Local bridge `tools/call` overhead | 43.7 ms | **4.35 ms** | **10× faster** |

\*Typical per-service memory drops ~10–25× (`5–17 MiB` vs `~125 MiB`). Two upstream servers with huge tool catalogs (333 tools and 106 tools) account for 436 MiB of the 694 MiB fleet total due to high-water JSON parse heap retention; the other 17 bridges combined use 258 MiB total.

On local loopback, `mcp-gateway` averages 2.17 ms/call vs 0.83 ms/call for Node `mcp-proxy` because `mcp-gateway` closes each HTTP connection instead of keeping connections alive. On real MCP calls against external APIs or local tools, that 1.3 ms difference is noise while the RAM, startup, and stability gains show up immediately.

## What's included

### `mcp-gateway` (replaces `mcp-proxy` + supervisor wrappers)
Serves any stdio MCP server over Streamable HTTP (`/mcp`) to concurrent clients.

- **One shared child process, up to 32 worker threads:** multiplexes concurrent JSON-RPC calls onto a single stdio backend and routes responses and progress notifications back to the right caller.
- **Clean crash semantics:** exits when its stdio child dies so `systemd` (or your process supervisor) restarts both together — no separate child-supervisor wrapper needed.
- **Stateless across restarts:** accepts any non-empty `Mcp-Session-Id` with a valid API key so clients don't drop sessions when a bridge restarts.
- **Protocol fallback:** answers `server/discover` with JSON-RPC `-32601` (`Method not found`) so MCP `2026-07-28` clients fall back cleanly to `2025-11-25` `initialize`.
- **Hardened by design:**
  - Constant-time `X-API-Key` validation happens on the HTTP headers *before* reading the request body, preventing unauthenticated body-stall DoS.
  - `MCP_PROXY_API_KEY` is read from the environment and stripped from the child process environment.
  - 4 MiB request body cap, 300 s call timeout, and a 64 MiB cap on buffered child stdout lines.
  - Empty `Mcp-Session-Id` cannot cancel another caller's in-flight request.

### `mcp-bridge` (replaces `mcp-remote`)
Connects stdio MCP clients (or `mcp-gateway`) to hosted Streamable HTTP MCP servers with OAuth 2.1 PKCE or static bearer headers.

- **Drop-in `mcp-remote` 0.19 compatibility:** reads and writes the exact `~/.mcp-auth/mcp-remote-v1/<md5>_{tokens,client_info}.json` layout, so you can switch to `mcp-bridge` (or roll back to `mcp-remote`) without signing in again.
- **Safe concurrent token refresh:** serializes rotating refresh-token renewals with an OS `flock`, atomic `0o600` lease writes, a fresh-file guard for `mcp-remote` interoperability, and a post-discovery lease heartbeat.
- **Issuer pinning & endpoint guard:** refresh tokens only go back to the issuer that minted them; remote `https://` servers cannot redirect OAuth endpoints to plaintext or loopback HTTP.
- **Battle-tested TLS:** delegates upstream HTTPS to system `curl` via stdin (so secrets never appear in `argv`, and TLS stays on OpenSSL rather than an unaudited language stack).
- **Session recovery:** automatically re-opens a hosted MCP session on HTTP 404 (serialized across concurrent workers) and cleanly handles SSE `text/event-stream` responses, progress notifications, and cancellations.

## Why Blood?

[Blood](https://github.com/anomalyco/blood) compiles straight to native machine code via LLVM/Clang with explicit capability tracking on every package (`package.blood`) and every function (`needs { std.sys.Net, std.sys.Process, ... }`), linear types for file descriptors and channels, and zero garbage-collector pauses.

Every package in this repository declares the exact OS capabilities it is allowed to touch:

- `jsonkit`: `caps: []` (pure JSON helpers — no I/O, no network, no filesystem)
- `mcpkit`: `caps: [.Env, .Stdio, .Process]` (curl HTTP/SSE transport)
- `gatekit`: shared stdio child link and HTTP wire layer
- `mcp_gateway` / `mcp_bridge`: the two executables

## Usage

### `mcp-gateway`

```bash
export MCP_PROXY_API_KEY="your-shared-secret"

# Expose a local stdio MCP server over Streamable HTTP at http://127.0.0.1:9104/mcp
mcp-gateway 127.0.0.1:9104 -- /path/to/your-mcp-server

# With a longer startup handshake timeout (default: 60s)
mcp-gateway 127.0.0.1:9110 --connect-seconds 3600 -- /path/to/your-mcp-server
```

Endpoints:
- `GET /ping` → `200 pong` (unauthenticated health check)
- `POST /mcp` → Streamable HTTP JSON-RPC (`X-API-Key` required; JSON or `text/event-stream` response based on `Accept`)
- `DELETE /mcp` → `200` (`X-API-Key` required)

### `mcp-bridge`

```bash
# Hosted MCP server with OAuth 2.1 PKCE (reuses ~/.mcp-auth/mcp-remote-v1/)
MCP_REMOTE_CONFIG_DIR="$HOME/.mcp-auth/my-service" \
  mcp-bridge https://mcp.example.com/mcp 19876 --host 127.0.0.1 --auth-timeout 1800

# Hosted MCP server with a static token file (0600, "Authorization: Bearer ...")
mcp-bridge https://api.example.com/mcp --header-file ~/.config/mcp/example-headers.txt

# Pinned OAuth client (skips dynamic client registration)
mcp-bridge https://mcp.example.com 19893 --host 127.0.0.1 \
  --static-oauth-client-info @~/.mcp-auth/example/static-client-info.json

# Custom authorize query params / disable RFC 8707 resource parameter
mcp-bridge https://mcp.example.com/mcp 19876 \
  --authorize-param scope= --disable-resource-parameter
```

### Combining both under `systemd`

Put `mcp-gateway` in front of `mcp-bridge` to share one authenticated hosted MCP connection across multiple local clients. Pass `MCP_PROXY_API_KEY` via `EnvironmentFile=` (mode `0600`) so the key never appears in process arguments:

```ini
[Service]
EnvironmentFile=%h/.config/mcp/shared-key.env
Environment=MCP_REMOTE_CONFIG_DIR=%h/.mcp-auth/example
TasksMax=192
ExecStart=/usr/local/bin/mcp-gateway 127.0.0.1:9116 --connect-seconds 3600 \
  -- /usr/local/bin/mcp-bridge https://mcp.example.com/mcp 19878 \
     --host 127.0.0.1 --auth-timeout 1800
```

> **Note on systemd `TasksMax`:** Because `mcp-gateway` and `mcp-bridge` each run a 32-worker pool, set `TasksMax=192` (or higher) if your unit file previously restricted `TasksMax=64`.

## Installing

### Prebuilt Linux x86_64 binaries (with SLSA provenance)

Requires Linux x86_64 (`glibc 2.34+`) and `curl`. Download the latest release archive from [GitHub Releases](https://github.com/Everyday-Workflows/bloodgate/releases) and verify both its SHA-256 checksum and GitHub build provenance attestation before installing:

```bash
VERSION=v0.1.0
curl -fsSLO "https://github.com/Everyday-Workflows/bloodgate/releases/download/${VERSION}/bloodgate-${VERSION}-linux-x86_64.tar.gz"
curl -fsSLO "https://github.com/Everyday-Workflows/bloodgate/releases/download/${VERSION}/SHA256SUMS.txt"
sha256sum -c SHA256SUMS.txt
gh attestation verify "bloodgate-${VERSION}-linux-x86_64.tar.gz" --repo Everyday-Workflows/bloodgate
sudo tar -xzf "bloodgate-${VERSION}-linux-x86_64.tar.gz" -C /usr/local/bin
```

## Building from source

### Prerequisites
- Linux x86_64
- [Blood `0.0.25`](https://github.com/anomalyco/blood/releases/tag/v0.0.25)
- `clang-19` and `lld-19` (`BLOOD_CC=/usr/bin/clang-19`)
- `curl` (runtime dependency for `mcp-bridge` upstream HTTPS)
- `python3` (for running the behavioral test suites)

### Build & test

```bash
# Fetch locked Blood packages
blood pkg fetch

# Type-check, lint, and run unit tests
make check lint test

# Build build/mcp-gateway and build/mcp-bridge
make build

# Run full behavioral suites against local loopback fakes (21 gateway + 23 bridge cases)
make parity
```

To compare `bloodgate` side-by-side against installed Node `mcp-proxy` or `mcp-remote`:

```bash
MCP_PROXY_BIN=/path/to/mcp-proxy.mjs make parity-gateway
MCP_REMOTE_BIN=/path/to/mcp-remote/dist/proxy.js make parity-bridge
```

## Scope & limitations

- **Streamable HTTP only:** legacy `/sse` transport and server-initiated push notifications (`listChanged`, `subscribe`, `logging`) are intentionally omitted; per-call progress notifications over SSE are supported.
- **No static header env interpolation:** `--header-file` must contain an `Authorization` header and rejects `${VAR}` interpolation.
- **Network scope:** `mcp-gateway` is designed for loopback or a trusted LAN; unauthenticated connections are rejected on headers before reading bodies, though a partial header can still hold a worker up to the 5-second header-read timeout.
- **Platform:** targets Linux x86_64 (`glibc 2.34+`, `flock` for refresh-token locking, and `curl` for TLS).
- **Blood toolchain:** Blood is pre-alpha (`0.0.25`). All TLS and HTTP client crypto in `mcp-bridge` runs through OpenSSL via `curl`, not Blood's experimental TLS package.

## Contributing & security

- See [CONTRIBUTING.md](CONTRIBUTING.md) for local setup, capability rules, and PR checks.
- See [SECURITY.md](SECURITY.md) for the security model and private vulnerability reporting.
- Participation is governed by our [Code of Conduct](CODE_OF_CONDUCT.md).

## License

[MIT](LICENSE)
