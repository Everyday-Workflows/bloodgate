# Contributing to bloodgate

Contributions are welcome — bug reports, behavioral test cases, documentation improvements, and pull requests.

## Development setup

You need Linux x86_64 with:

- [Blood `0.0.25`](https://github.com/anomalyco/blood/releases/tag/v0.0.25)
- `clang-19` and `lld-19` (`export BLOOD_CC=/usr/bin/clang-19`)
- `curl` (runtime dependency for `mcp-bridge`)
- `python3` (for the behavioral parity suites)

```bash
git clone https://github.com/Everyday-Workflows/bloodgate.git
cd bloodgate
blood pkg fetch
make check lint test parity
```

## Making changes

1. Open an issue first for non-trivial protocol, CLI flag, or security changes so we can agree on scope before you write code.
2. Keep Blood package capabilities minimal in `package.blood` — do not widen `caps` without a clear reason.
3. Add or update a regression test in `parity/mcp_gateway.py`, `parity/mcp_bridge.py`, or Blood unit tests (`blood test`) for every bug fix or behavior change.
4. Preserve compatibility with `mcp-remote` 0.19 credential files under `MCP_REMOTE_CONFIG_DIR` (`mcp-remote-v1/<md5>_{tokens,client_info,refresh_in_progress}.json`).
5. Never weaken security boundaries (header-first `X-API-Key` checks, `MCP_PROXY_API_KEY` child-env stripping, 64 MiB child stdout cap, `flock` refresh serialization, or HTTPS/loopback OAuth endpoint validation).

## Before opening a pull request

Run the full local suite and confirm zero warnings or failures:

```bash
make check lint test parity
```

If you have Node `mcp-proxy` or `mcp-remote` installed locally and changed protocol behavior, you can also run side-by-side comparison checks:

```bash
MCP_PROXY_BIN=/path/to/mcp-proxy.mjs make parity-gateway
MCP_REMOTE_BIN=/path/to/mcp-remote/dist/proxy.js make parity-bridge
```

## What happens after you open one

- The `verify` check must pass, and a maintainer reviews, approves and squash-merges the change.
- A maintainer may add the `ai-review` label to a pull request or issue. The `bloodgate-ai-review` app then posts a comment, usually within a couple of hours. The pull request is read as text and its code is never run.
- AI comments are advice, not a required check. If one is wrong, say so in a reply; the maintainer decides.

## License

By contributing, you agree that your contributions will be licensed under the [MIT License](LICENSE).
