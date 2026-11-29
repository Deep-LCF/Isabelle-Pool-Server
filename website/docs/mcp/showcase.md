---
title: Showcase
---

# Showcase

One short session per MCP server, as an agent drives it; the tools are the servers' own
([stepwise](stepwise/tools.md), [lsp](lsp/tools.md)).

## Stepwise: a proof, chunk by chunk

```text
enter_theory(name="Scratch", imports=["Main"])
verify_chunk("theorem foo: \"rev (rev xs) = xs\"\n  by (induct xs) auto")
  → success=True proof_open=False used_sorry=False        proved
verify_chunk("theorem bar: ...\nproof -\n  have step1: ... by simp")
  → success=True proof_open=True                          the open goal is kept
sledgehammer()                                            → "by (metis ...)" in suggestions
verify_chunk("  show ?thesis by (metis ...)\nqed")
close_theory()
```

| Call | What the agent learns |
|---|---|
| `verify_chunk` | the status of each command; a failed chunk is rolled back (`state: rolled_back`); a timeout names the line still running |
| `sledgehammer` | only proofs whose own theorem rests on no `sorry`; the others are in `rests_on_sorry` |
| `verify_batch` | many independent chunks at once ([MCP-side services](../services/mcp-side.md)) |

## LSP: a file the agent edits

With [`examples/mcp_lsp_demo.thy`](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/mcp_lsp_demo.thy);
every file-scoped call reads the file first, and the MCP never writes it.

```text
isabelle_open("examples/mcp_lsp_demo.thy")              bind the file to a session
isabelle_diagnostic_messages("examples/mcp_lsp_demo.thy")
  → per command: errors and warnings with line and column ranges
isabelle_goal("examples/mcp_lsp_demo.thy", line=9)      the goal before and after `show A`
isabelle_hover_info("examples/mcp_lsp_demo.thy", line=5, column=18)
  → the entity under the cursor (hd_id) and its statement
isabelle_multi_attempt("examples/mcp_lsp_demo.thy", line=5, candidates=["by simp", "by auto"])
  → per candidate: success, proof_open, the failed commands; the file is not touched
isabelle_fill_sorries("examples/mcp_lsp_demo.thy")
  → patched_text and one row per sorry; continuing: true after patience_s
```

| Call | What the agent learns |
|---|---|
| `isabelle_fill_sorries` | the server attacks each `sorry` ([the fill job](../services/fill-job.md)); `isabelle_fill_status` collects the rest |
| The advice | read from the job's words only (`stopped_by`, `final_check.cause`, each row's `outcome`) |
| Connecting | stdio or streamable HTTP: [MCP servers](index.md#connect-an-agent) |
