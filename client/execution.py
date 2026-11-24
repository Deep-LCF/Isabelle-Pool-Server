"""Execution: small-step commands, diagnostics, verify_chunk, whole-document load,
sledgehammer (tip and positioned), big-step builds, and the chunk-report renderer."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from ._base import BASE_URL, ClientBase, extract_theory_name, raise_for_answer

# How long the client waits beyond the request budget of verify_chunk. It must cover the
# server's worst case past the budget, or the client gives up first on a call the server
# finishes (CLI-2; REPL-11): two post-report probes (2 x 20 s at the default
# ISABELLE_REPL_SUBGOALS_TIMEOUT), the server's grace (10 s), the request hooks (the death
# check's session_phase up to 5 s, the memory probe up to 15 s), plus a margin. The client
# imports nothing from the server; tests/test_client_verify_chunk_grace.py checks the sum.
VERIFY_CHUNK_GRACE_S = 90.0
# The server's wait for one call past its budget: the lock wait and the run each allow
# report_call_wait_s(t) = t + 2 x (probe budget + 2 snapshot waits) + grace (90 s at the
# defaults), plus the hooks. A client that gave up sooner saw a bare ReadTimeout instead of
# the server's 409 or 504 answer (caller-reporting G46). The client imports nothing from the
# server; tests/test_client_verify_chunk_grace.py ties these to the server's values.
SERVER_CALL_MARGIN_S = VERIFY_CHUNK_GRACE_S
HOOKS_MARGIN_S = 30.0
SLEDGEHAMMER_GRACE_MIN_S, SLEDGEHAMMER_MARGIN_S = 30.0, 25.0  # sledgehammer_budget


def server_wait_s(budget: float) -> float:
    """How long a client waits for a call with request budget ``budget`` (s)."""
    return 2 * (budget + SERVER_CALL_MARGIN_S) + HOOKS_MARGIN_S


def sledgehammer_wait_s(timeout_s: float) -> float:
    """The slot and lock wait, then the run, each the ATP budget plus its grace and margin."""
    one = timeout_s + max(SLEDGEHAMMER_GRACE_MIN_S, timeout_s / 2.0) + SLEDGEHAMMER_MARGIN_S
    return 2 * one + HOOKS_MARGIN_S



#: How long past a big-step request's own ``timeout`` the client waits for its answer (round 2
#: fixes C1, re-audit BIG2-4). The server answers a build that timed out only after it has
#: killed the build's process group and reaped it (``build_verify.kill_build_tree``: SIGTERM,
#: then SIGKILL, then a reap bounded by 30 s), and the answer (200 ``larger_timeout``, 503
#: ``bigstep_time_cut``) must reach the caller instead of a client timeout. At least that kill
#: bound, with room for the request's own setup.
BIGSTEP_ANSWER_GRACE_S = 60.0

class ExecutionMixin(ClientBase):
    async def execute_command(
        self,
        session_id: str,
        command: str,
        timeout: float | None = None,
        *,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        budget = timeout if timeout is not None else self.timeout
        response = await self._request(
            "POST",
            f"{BASE_URL}/{session_id}/commands",
            json_body={"command": command, "timeout": budget},
            headers=self._lease_headers(lease_id),
            # HTTP timeout must exceed the server-side command budget, else the
            # client aborts exactly when the server would report the timeout.
            timeout=server_wait_s(budget),
        )
        raise_for_answer(response)
        return response.json()

    async def diagnostic(
        self,
        session_id: str,
        command: str,
        timeout: float | None = None,
        *,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """Run a single READ-ONLY Isabelle diagnostic command and return its output.

        Use this for inspecting state WITHOUT changing the proof: ``thm <name>`` (show a
        theorem), ``term``/``prop``/``typ`` (parse & print), ``find_theorems``/``find_consts``
        (search), ``prf``, ``print_theorems``/``print_facts``/``print_*``. The command runs
        transiently (it leaves the proof script and rollback chain untouched), so it is the
        right call when ``verify_chunk`` would discard ``thm``/search output.

        Code-executing / IO commands (``ML``, ``setup``, ``*_file``, ...) are rejected by the
        server with HTTP 422. Returns ``{success, output, error, execution_time}``.
        """
        budget = timeout if timeout is not None else self.timeout
        response = await self._request(
            "POST",
            f"{BASE_URL}/{session_id}/diagnostic",
            json_body={"command": command, "timeout": budget},
            headers=self._lease_headers(lease_id),
            # grace beyond the server-side budget (same rationale as verify_chunk)
            timeout=server_wait_s(budget),
        )
        raise_for_answer(response)
        return response.json()

    async def verify_chunk(
        self,
        session_id: str,
        chunk: str,
        timeout: float | None = None,
        *,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """Verify a whole proof chunk in one call under a SINGLE wall budget.

        Returns a per-command status report in source order:
        ``{success, timed_out, stuck_line, commands: [{index, line, kind, status,
        messages}], execution_time}``. On timeout the report is partial and ``stuck_line``
        names the still-``running`` command (the likely loop) — no intermediate timeouts.
        """
        budget = timeout if timeout is not None else self.timeout
        response = await self._request(
            "POST",
            f"{BASE_URL}/{session_id}/verify_chunk",
            json_body={"chunk": chunk, "timeout": budget},
            headers=self._lease_headers(lease_id),
            # the server's worst case past the budget, plus a margin (VERIFY_CHUNK_GRACE_S)
            timeout=server_wait_s(budget) if budget is not None else None,
        )
        raise_for_answer(response)
        return response.json()

    async def get_last_report(
        self, session_id: str, *, lease_id: str | None = None,
    ) -> dict[str, Any]:
        """The retained report of the session's most recent ``verify_chunk`` call:
        ``{report, execution_time, timestamp}``. Raises for HTTP 404 if no
        ``verify_chunk`` has run yet (or ``load_document`` cleared it)."""
        return await self._get_json(f"{BASE_URL}/{session_id}/last_report", lease_id=lease_id)

    async def load_document(  # pylint: disable=too-many-arguments
        self,
        session_id: str,
        text: str,
        *,
        thy_name: str | None = None,
        imports: list[str] | None = None,
        timeout: float | None = None,
        report: bool = False,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """Replace the session's whole document with ``text`` (file-sync primitive).

        Resets the backend document and all session bookkeeping, then re-enters
        the theory and issues the text as one edit. If ``imports`` is given the
        server builds the theory header and ``text`` is the body after ``begin``
        (``thy_name`` required); otherwise ``text`` must be a full .thy source
        including its own header and ``thy_name`` defaults to the header's name.

        With ``report=True`` the response carries a per-command status report
        (same shape as ``verify_chunk``; failures are NOT rolled back, so broken
        state stays for inspection). The report is also retained server-side and
        queryable via :meth:`get_last_report`.

        Returns ``{success, theory, output, error, execution_time, report}``.
        """
        budget = timeout if timeout is not None else self.timeout
        response = await self._request(
            "PUT",
            f"{BASE_URL}/{session_id}/document",
            json_body={"text": text, "thy_name": thy_name, "imports": imports,
                       "timeout": budget, "report": report},
            headers=self._lease_headers(lease_id),
            timeout=server_wait_s(budget) if budget is not None else None,
        )
        raise_for_answer(response)
        return response.json()

    @staticmethod
    def format_chunk_report(report: dict[str, Any], *, max_msg: int = 300) -> str:
        """Render a ``verify_chunk`` report as a readable, source-ordered table.

        Saves callers from writing their own loop. ``report`` is the dict returned by
        :meth:`verify_chunk`. Per-command rows show a status marker, line, command kind,
        status, and any error/warning messages (whitespace-collapsed, truncated to
        ``max_msg`` chars). Returns a string; see :meth:`print_chunk_report` to print it.
        """
        marker = {"ok": "OK ", "failed": "ERR", "running": "RUN", "unprocessed": "..."}
        lines = [
            "verify_chunk: success={success} proof_open={proof_open} used_sorry={used_sorry} "
            "timed_out={timed_out} stuck_line={stuck_line} time={t:.2f}s".format(
                success=report.get("success"),
                proof_open=report.get("proof_open"),
                used_sorry=report.get("used_sorry"),
                timed_out=report.get("timed_out"),
                stuck_line=report.get("stuck_line"),
                t=float(report.get("execution_time", 0.0) or 0.0),
            )
        ]
        commands = report.get("commands") or []
        if not commands:
            lines.append("  (no commands reported)")
        for c in commands:
            status = str(c.get("status", "?"))
            lines.append(
                f"  [{marker.get(status, ' ? ')}] line {int(c.get('line', 0)):>3}  "
                f"{str(c.get('kind', '')):<7} {status}"
            )
            for m in c.get("messages") or []:
                text = " ".join(str(m.get("text", "")).split())
                if len(text) > max_msg:
                    text = text[: max_msg - 1] + "…"
                lines.append(f"        {m.get('sev', '')}: {text}")
        return "\n".join(lines)

    @staticmethod
    def print_chunk_report(report: dict[str, Any], *, max_msg: int = 300) -> None:
        """Pretty-print a :meth:`verify_chunk` report (see :meth:`format_chunk_report`)."""
        print(ExecutionMixin.format_chunk_report(report, max_msg=max_msg))

    async def sledgehammer(
        self,
        session_id: str,
        timeout_s: int = 30,
        *,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """Run Isabelle's sledgehammer on the current proof goal.

        Returns a dict with keys: success (bool), suggestions (list of strings),
        raw_output (str), execution_time (float), outcome, method, rests_on_sorry.

        ``success`` and ``outcome == "proved"`` only for a suggestion whose closed theorem
        rests on no ``sorry`` that the suggestion itself uses (Isabelle's record of its
        dependencies is walked, with the sort constraints solved: ``rule``, ``fact`` and the
        classical reasoner only insert them, Isabelle2026 thm.ML:2556-2558; and the
        assumptions it uses of an ``obtain … sorry`` block, or equal to a case premise of a rule
        resting on sorry: a ``consider … sorry`` case, a ``cases``/``induct`` rule, ``proof
        (rule r)``, ``subgoal premises``; FILL2-10); ``method`` is the first such one. An ``apply`` or ``prefer i apply``
        suggestion (a goal with two or more subgoals) is checked on its subgoal as a ``by``
        is. What the goal already rested on before the suggestion is not counted. A
        suggestion that rests on sorry, or that could not be checked, is listed only in
        ``rests_on_sorry`` (``[{method, lemmas, assumptions, reason}]``: the lemmas still
        containing ``sorry``, the assumptions whose block rests on one, or why the check
        could not run): ``suggestions`` and ``raw_output`` never show it. When every
        suggestion is such one, ``outcome`` is ``"rests_on_sorry"`` (or ``"error"`` when none
        could be checked), ``error`` says why, and ``retry`` is ``change_input`` (each rests on
        sorry) or ``unknown`` (a check could not run).

        ``may_rest_on`` (``[{method, names, reason}]``) lists the offered suggestions that may rest
        on sorry: ``names`` are assumptions resting on sorry (an ``obtain``/``consider`` fact, a
        case premise of a rule resting on sorry) that reach the suggestion only through a
        theorem Isabelle proved in parallel, whose theorem lists every assumption of its block;
        ``reason`` reads "unknown: Isabelle proved <fact> in parallel, so its theorem lists every
        assumption of its block, including <name>". Such a suggestion stays in ``suggestions``
        and counts for ``success``, as Isabelle accepts it (owner, 2026-11-24). The check's known
        limits are listed once, in the server's ``server/repl/src/ml/REPL.ML``.

        The session must already be in an active proof state.
        """
        # Grace covers both the prover run AND time queued on the server-wide
        # sledgehammer semaphore (requests wait there before the ML call starts).
        http_timeout = sledgehammer_wait_s(timeout_s)  # G46
        response = await self._request(
            "POST",
            f"{BASE_URL}/{session_id}/sledgehammer",
            json_body={"timeout_s": timeout_s},
            headers=self._lease_headers(lease_id),
            timeout=http_timeout,
        )
        raise_for_answer(response)
        return response.json()

    async def sledgehammer_at(
        self, session_id: str, line: int, *, subgoal: int = 1, timeout_s: int = 30,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """Position-explicit sledgehammer (overlay; no text edits):
        ``{found, results, outcome, method, rests_on_sorry, may_rest_on}`` or
        ``{found: False, error}``. ``found`` only for a suggestion that rests on no ``sorry``;
        the others are only in ``rests_on_sorry`` (``results`` never shows them), with ``state``
        and ``retry`` when none is offered, as for :meth:`sledgehammer`; an offered one that
        may rest on sorry through a theorem proved in parallel is in ``results`` and named in
        ``may_rest_on``, as for :meth:`sledgehammer`."""
        response = await self._request(
            "POST", f"{BASE_URL}/{session_id}/sledgehammer_at",
            json_body={"line": int(line), "subgoal": int(subgoal), "timeout_s": int(timeout_s)},
            headers=self._lease_headers(lease_id),
            # same grace as the tip endpoint: prover time + semaphore queueing
            timeout=sledgehammer_wait_s(timeout_s),
        )
        raise_for_answer(response)
        return response.json()

    async def fill_sorries(  # pylint: disable=too-many-arguments
        self,
        session_id: str,
        text: str,
        *,
        mode: str = "document",
        timeout_s: int = 30,
        max_total_s: float = 600.0,
        provers: str | None = None,
        load_timeout: float = 120.0,
        lease_id: str | None = None,
        try0_s: int | None = None,
        nitpick_s: int | None = None,
        isar: bool | None = None,
        split: bool | None = None,
        parallel: int | None = None,
    ) -> dict[str, Any]:
        """Start the server-side sledgehammer job on every ``sorry`` of ``text``
        (``POST …/fill_sorries``, 202). Returns the initial job state: ``status``,
        ``n``, ``eta_s``, ``queue_position``; poll with :meth:`fill_status`.
        409 ``fill_in_flight`` while a job runs on the session.

        Each proof found is checked before its row says ``proved`` (FILL2-10): the closed
        theorem of the proof is walked (what the goal already rested on is not the proof's;
        ``lemma_rests_on`` names it). A proof that rests on a lemma still containing
        ``sorry`` is ``rests_on_sorry`` (``error`` when the check could not run, or could not
        tell) and ``rests_on`` names the lemmas; ``patched_text`` never holds that proof. A
        proof that rests on other targets of this job (``depends_on``: their ``index``), or on
        an unnamed fact, a ``calculation`` or a lemma whose sorries this job may prove, is
        used only once the job's final check confirmed it: until then its row reads
        ``awaiting_check`` (no ``method``), it is not in ``filled``, and the ``patched_text``
        the status shows does not hold it. When the job ends by itself, or by a DELETE, or lost
        only a helper session, the check loads the text with those proofs in (in the job's own
        session; no load starts past ``max_total_s``, at the critical memory tier while memory
        management is on, or once a memory error suspended the session) and checks them
        again there; a confirmed row reads ``proved`` with ``confirmed: true``, one that still
        rests on a sorry is dropped (``rests_on_sorry``) with the rows resting on it. Each row
        says ``confirmed`` (true, false, or null while the job runs), and the body's
        ``final_check`` says whether that check ran, why not, and whether the session's
        document now holds ``patched_text``. At every end that runs no check (a discard of the
        session, the job's own exception, a release, a close, the reap, a stop after a memory
        error, ``max_total_s``) or when the check could not finish, a row whose own proof rests
        on no sorry stays ``proved`` with ``confirmed: false``; a row that waited for the check
        is ``rests_on_sorry`` with ``confirmed: false`` and a reason naming that end. An
        assumption a proof uses that equals a case premise of a rule resting on ``sorry`` rests
        on it, as a fact obtained by ``obtain … sorry`` does, in Isar and apply style: a
        ``consider … sorry`` case, a ``cases``/``induct`` rule (also one stated with ``∀``/``⟶``),
        ``proof (rule r)`` with ``fix``/``assume``, ``f.induct`` after ``termination sorry``,
        ``subgoal premises`` after ``apply (cases rule: r)``, also inside a raw ``{ … }`` block;
        an ``obtain``ed or ``define``d fact of the case is no case premise unless its statement
        equals one. A fact that an ``obtain`` or a ``consider`` derives from such an assumption
        rests on it too, as the same fact by ``have`` does. An assumption resting on sorry that
        reaches the proof only through a theorem Isabelle proved in parallel (in a session's
        document every local ``by``, and the proof of an ``obtain`` or ``consider``: its theorem
        lists every assumption of its block) does not stop the row: it stays ``proved``, its
        ``may_rest_on`` names the assumption and its ``reason`` reads "unknown: Isabelle proved
        <fact> in parallel, so its theorem lists every assumption of its block, including
        <name>" (owner, 2026-11-24: as Isabelle accepts it). ``lemma_rests_on`` names what
        every goal enclosing the target already rested on (a ``consider … sorry`` at ``proof
        cases``, a ``cases``/``induct`` rule, a ``using`` fact; an earlier sibling's ``sorry``
        when no proof in that goal failed), read
        again in ``patched_text`` by the final check. A goal that holds a proof that failed is
        read as a whole, as Isabelle2026 reads it: ``lemma_rests_on`` then says only "a proof
        that failed", and a sorry in that goal is not seen until the failed proof is fixed.
        Known limits: the one list is the check's own, in the server's
        ``server/repl/src/ml/REPL.ML`` ("Known limits", above ``local_mark``)."""
        body: dict[str, Any] = {
            "text": text,
            "mode": mode,
            "timeout_s": int(timeout_s),
            "max_total_s": float(max_total_s),
            "load_timeout": float(load_timeout),
        }
        if provers:
            body["provers"] = provers
        for key, val in (("try0_s", try0_s), ("nitpick_s", nitpick_s), ("isar", isar),
                         ("split", split), ("parallel", parallel)):
            if val is not None:
                body[key] = val
        response = await self._request(
            "POST",
            f"{BASE_URL}/{session_id}/fill_sorries",
            json_body=body,
            headers=self._lease_headers(lease_id),
            timeout=server_wait_s(load_timeout),
        )
        raise_for_answer(response)
        return response.json()

    async def fill_status(
        self, session_id: str, *, lease_id: str | None = None
    ) -> dict[str, Any]:
        """The job state (``GET …/fill_sorries``): status, per-sorry results (with
        ``rests_on``, ``depends_on``, ``lemma_rests_on``, ``may_rest_on`` and ``confirmed``, see
        :meth:`fill_sorries`), ``patched_text``, ``final_check``, ``eta_s``,
        ``queue_position``, parked flags, and ``stopping``: true while a cancel or a stop by the
        server waits for the job's last step (ETA 0; no step starts; the status turns terminal
        once that step left, a parallel job's helpers' too). Two fields say why, as words (read
        them, never the ``error`` or ``reason`` texts): ``stopped_by`` (also in a 404's
        ``fill_job``), null when the job ended by itself, else ``memory_error``, ``cancel``,
        ``release``, ``close``, ``reap`` or ``session_lost``; ``final_check.cause``, null when the
        check confirmed or was not needed, else ``max_total_s``, ``memory_critical`` (the tier
        alone: no memory error), ``memory_error``, ``release``, ``close``, ``reap``,
        ``session_lost``, ``job_error``, ``load_failed`` or ``second_check``."""
        return await self._get_json(
            f"{BASE_URL}/{session_id}/fill_sorries", lease_id=lease_id
        )

    async def fill_cancel(
        self, session_id: str, *, lease_id: str | None = None
    ) -> dict[str, Any]:
        """Cancel the session's job (``DELETE …/fill_sorries``). Returns the job's last state once
        its last step has left the session. A session the server discarded meanwhile (its
        prover died) raises ``ServerError`` 404 ``session_gone``, whose ``body["fill_job"]`` is
        the job's record (``stopped_by: cancel``; ``final_check.cause: memory_error`` when the
        prover ran out of memory), as a status read of that session gives."""
        response = await self._request(
            "DELETE",
            f"{BASE_URL}/{session_id}/fill_sorries",
            headers=self._lease_headers(lease_id),
        )
        raise_for_answer(response)
        return response.json()

    async def verify_bigstep_text(
        self,
        theory_name: str,
        theory_text: str,
        *,
        field: str | None = "HOL",
        dependencies: list[str] | None = None,
        timeout: float = 300.0,
    ) -> httpx.Response:
        payload: dict[str, Any] = {
            "theory_name": theory_name,
            "field": field,
            "theory": theory_text,
            "timeout": timeout,
        }
        if dependencies:
            payload["dependencies"] = dependencies
        return await self._request(  # the server answers a timed-out build after its kill (C1)
            "POST",
            f"{BASE_URL}/bigstep",
            json_body=payload,
            timeout=timeout + BIGSTEP_ANSWER_GRACE_S,
        )

    async def verify_bigstep_file(
        self,
        file_path: str | Path,
        *,
        field: str | None = "HOL",
        timeout: float = 300.0,
    ) -> httpx.Response:
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"Theory file {path} not found.")
        theory_text = path.read_text(encoding="utf-8")
        theory_name = extract_theory_name(theory_text) or path.stem
        return await self.verify_bigstep_text(
            theory_name=theory_name,
            theory_text=theory_text,
            field=field,
            timeout=timeout,
        )
