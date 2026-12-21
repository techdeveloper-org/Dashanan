# Dashanan MCP server

`python -m dashanan.mcp` serves the memory engine over the Model Context Protocol
(JSON-RPC 2.0, newline-delimited stdio), so any MCP client can call:

| Tool | What it does |
|:--|:--|
| `memory_remember` | Store one item (episodic by default, or `1-working`); records provenance, embeds and indexes it into Zone 6 when an embedding provider is configured; honours `idempotency_key` replays |
| `memory_recall` | Budget-fitted `context.assemble` for a query (default 2048 tokens, 20 items) |
| `memory_forget` | Delete one item from episodic/working stores and Zone 6 (idempotent, destructive) |
| `memory_ask` | Recall budget-fitted memory and ask the configured local chat model (`DASHANAN_CHAT_URL`, or `DASHANAN_EMBEDDING_URL` origin) to answer from it; returns answer, model, degraded flags and items used |
| `memory_stats` | Per-zone item counts, shape (a/b) and embedding model id |

## Environment

| Variable | Meaning |
|:--|:--|
| `DASHANAN_MCP_TENANT` | Default tenant id the server is bound to (default `mcp-default`); clients cannot cross tenants |
| `DASHANAN_MCP_TRANSPORT` | `stdio` (default) or `http` (Streamable HTTP `POST /mcp` on `DASHANAN_MCP_HOST:DASHANAN_MCP_PORT`, default `127.0.0.1:8765`) |
| `DASHANAN_MCP_TENANTS` | Optional comma-separated additional tenant ids allowed over HTTP; each `initialize` allocates its own `Mcp-Session-Id` bound to one tenant, selected by the optional `X-Dashanan-Tenant` header (unknown tenant or cross-session tenant mismatch -> 403) |
| `DASHANAN_MCP_REQUIRE_AUTH` | `1`/`true` enables fail-closed bearer-JWT authentication on every HTTP request; `initialize` derives the tenant from the verified JWT `tenant_id` claim, `DASHANAN_MCP_REQUIRED_SCOPE` (default `mcp:access`) is checked, and `DASHANAN_JWT_SIGNING_KEY` must be set at startup. Startup refuses a non-loopback `DASHANAN_MCP_HOST` or `DASHANAN_MCP_TENANTS` unless this is enabled |
| `DASHANAN_EMBEDDING_URL` | Optional intel-arc runner origin (e.g. `http://127.0.0.1:11434`); when set, `memory_remember`/`memory_recall` embed with `/v1/embeddings` (model `all-minilm-l6-v2` unless `DASHANAN_EMBEDDING_MODEL` says otherwise) |
| `DASHANAN_CHAT_URL` | Optional chat-completions base URL for `memory_ask` (defaults to `DASHANAN_EMBEDDING_URL` when unset); model via `DASHANAN_CHAT_MODEL` (default `qwen-2.5-coder-3b`), timeout `DASHANAN_CHAT_TIMEOUT_SECONDS`, key `DASHANAN_CHAT_API_KEY`. Non-local endpoints are refused unless the tenant residency is `global` |
| `DASHANAN_TENANT_CREDENTIAL_SIGNING_KEY`, `DASHANAN_JWT_SIGNING_KEY` | Hex keys; ephemeral random keys are generated when absent (stdio MCP has no HTTP auth) |

## Claude Code registration

The repository ships a ready `.mcp.json` (same shape as the user `~/.claude/settings.json` `mcpServers` block):

```json
{
  "mcpServers": {
    "dashanan-memory": {
      "command": "python",
      "args": ["-m", "dashanan.mcp"],
      "env": {
        "PYTHONPATH": "C:/path/to/Dashanan/src",
        "DASHANAN_EMBEDDING_URL": "http://127.0.0.1:11434"
      }
    }
  }
}
```

Or from the CLI: `claude mcp add dashanan-memory python -m dashanan.mcp` (or the installed
console script `dashanan-mcp`).

## Protocol notes

- Lifecycle: `initialize` request, then the `notifications/initialized` notification;
  `initialize` advertises the `tools` and `resources` capabilities (resources/list and
  resources/read are served; prompts are not offered).
- Missing or wrong-typed required arguments are JSON-RPC `-32602 Invalid params`;
  business failures (blank text, provider issues) come back as `isError: true`
  inside a valid result so the model can reason about them.
- Every tool property carries a `description`; `memory_recall`/`memory_ask`/`memory_stats`
  are `readOnlyHint: true` (`memory_ask` is non-idempotent and `openWorldHint: true` because
  a configured model may be remote for `global` tenants), `memory_remember` is non-destructive
  and `idempotentHint: true`, and `memory_forget` is `destructiveHint: true`.
