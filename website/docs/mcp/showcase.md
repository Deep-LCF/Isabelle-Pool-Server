---
title: Showcase
---

# Showcase

Two short sessions, one per MCP server, as an agent drives them. The tool names and the fields are
the servers' own ([stepwise tools](stepwise-tools.md), [lsp tools](lsp-tools.md)); the text between
the calls says what each answer means.

## stepwise: a proof, chunk by chunk

The chunk-centric server suits an agent that writes Isar text and wants each piece checked. The
agent never sees a session id.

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

- `verify_chunk` is the one execution tool. A chunk that fails is rolled back in the same call
  (`state: rolled_back`), so the document stays as it was; the per-command status names the line
  that failed, and on a timeout the line still running.
- `sledgehammer` offers only proofs whose own theorem rests on no `sorry`; the others are in
  `rests_on_sorry`, never to be pasted.
- `verify_batch` checks many independent chunks at once, each on a session of its own
  ([MCP-side services](../services/mcp-side.md)).

## lsp: a file the agent edits

The file-sync server suits an agent that edits a `.thy` file with its own tools. Every file-scoped
call reads the file from disk first and loads it when it changed; the MCP never writes the file.
With [`examples/mcp_lsp_demo.thy`](https://github.com/Deep-LCF/Isabelle-Pool-Server/blob/main/examples/mcp_lsp_demo.thy):

```text
isabelle_open("examples/mcp_lsp_demo.thy")              bind the file to a session
isabelle_diagnostic_messages("examples/mcp_lsp_demo.thy")
  → per command: errors and warnings with line and column ranges
isabelle_goal("examples/mcp_lsp_demo.thy", line=9)      the goal before and after `show A`
isabelle_hover_info("examples/mcp_lsp_demo.thy", line=5, column=18)
  → the entity under the cursor (hd_id) and its statement
isabelle_multi_attempt("examples/mcp_lsp_demo.thy", line=5, candidates=["by simp", "by auto"])
  → per candidate: success, proof_open, the failed commands; the file is not touched
```

When the agent leaves a `sorry` in the file, `isabelle_fill_sorries(file_path)` asks the server to
attack each one ([the fill job](../services/fill-job.md)) and returns `patched_text` with a row per
`sorry`; after `patience_s` it returns the partial state with `continuing: true`, and
`isabelle_fill_status` collects the rest. The MCP's advice reads only the job's words
(`stopped_by`, `final_check.cause`, each row's `outcome`), never its texts.

## Connect your agent

Both servers run over stdio (one process per agent) or streamable HTTP (several agents on one
process). The [MCP servers page](index.md) has the commands for Claude Code, Claude Desktop,
Cursor and your own loop.
