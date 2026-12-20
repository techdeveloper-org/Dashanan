# Dashanan MCP server

`python -m dashanan.mcp` serves the memory engine over the Model Context Protocol
(JSON-RPC 2.0, newline-delimited stdio), so any MCP client can call:

| Tool | What it does |
|:--|:--|
| `memory_remember` | Store one item (episodic by default, or `1-working`); records provenance, embeds and indexes it into Zone 6 when an embedding provider is configured; honours `idempotency_key` replays |
| `memory_recall` | Budget-fitted `context.assemble` for a query (default 2048 tokens, 20 items) |
| `memory_stats` | Per-zone item counts, shape (a/b) and embedding model id |

## Environment

| Variable | Meaning |
|:--|:--|
| `DASHANAN_MCP_TENANT` | Tenant id the server is bound to (default `mcp-default`); clients cannot cross tenants |
| `DASHANAN_EMBEDDING_URL` | Optional intel-arc runner origin (e.g. `http://127.0.0.1:11434`); when set, `memory_remember`/`memory_recall` embed with `/v1/embeddings` (model `all-minilm-l6-v2` unless `DASHANAN_EMBEDDING_MODEL` says otherwise) |
| `DASHANAN_TENANT_CREDENTIAL_SIGNING_KEY`, `DASHANAN_JWT_SIGNING_KEY` | Hex keys; ephemeral random keys are generated when absent (stdio MCP has no HTTP auth) |

## Claude Code registration

Project `.mcp.json` (or `~/.claude/settings.json` `mcpServers` block):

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

Or from the CLI: `claude mcp add dashanan-memory python -m dashanan.mcp`.

## Protocol notes

- Lifecycle: `initialize` request, then the `notifications/initialized` notification;
  `initialize` advertises only the `tools` capability (no resources/prompts).
- Missing or wrong-typed required arguments are JSON-RPC `-32602 Invalid params`;
  business failures (blank text, provider issues) come back as `isError: true`
  inside a valid result so the model can reason about them.
- Every tool property carries a `description`; `memory_recall`/`memory_stats` are
  `readOnlyHint: true`, `memory_remember` is non-destructive and `idempotentHint: true`.
