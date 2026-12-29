# Security Policy

## Supported Versions

Security fixes are applied to the `main` branch and the latest tagged release.

## Reporting a Vulnerability

**Please do not open a public GitHub issue for security vulnerabilities.**

Instead, report vulnerabilities privately through GitHub's **Security Advisories** feature (**Security → Advisories → Report a vulnerability** on this repository), or email `alex@everydayworkflows.com` with `[bloodgate security]` in the subject line.

Please include:

- A description of the vulnerability and the affected binary (`mcp-gateway`, `mcp-bridge`, or a shared library).
- Steps to reproduce or a minimal proof of concept.
- Potential impact (credential exposure, SSRF, DoS, cross-client request/session leakage, etc.).

We aim to acknowledge reports within 48 hours and coordinate a fix before public disclosure.

## Security Model & Scope

`bloodgate` handles shared API keys and OAuth 2.1 access/refresh tokens. Key invariants we treat as security bugs if broken:

- **`mcp-gateway`:**
  - Constant-time `X-API-Key` verification occurs on HTTP headers *before* reading the request body. (Note: `mcp-gateway` is designed for loopback or a trusted LAN; an unauthenticated client can still hold a worker up to the 5-second header-read timeout.)
  - `MCP_PROXY_API_KEY` is stripped from the child process environment.
  - Request bodies (4 MiB) and child stdout lines (64 MiB) are strictly bounded.
  - Requests with an empty `Mcp-Session-Id` cannot cancel another caller's in-flight call.
- **`mcp-bridge`:**
  - Credentials and tokens are written with mode `0600` atomically and never passed via `argv` (`curl` receives URLs, headers, and bodies on stdin).
  - Refresh tokens are sent only to the OAuth issuer that originally minted them.
  - Remote `https://` servers cannot redirect OAuth discovery, registration, authorization, or token endpoints to plaintext HTTP or loopback HTTP (`http://127.0.0.1`). Literal HTTPS loopback or private-IP hosts are not blocked at the IP layer.
  - Concurrent refresh-token renewals are serialized via OS `flock` and atomic lease files so rotating refresh tokens are not spent twice.
  - All upstream HTTPS/TLS runs through system `curl` (OpenSSL), not Blood's experimental TLS library.
