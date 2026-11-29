"""Execution: small-step commands, diagnostics, verify_chunk, whole-document load,
sledgehammer (tip and positioned), big-step builds, and the chunk-report renderer.

A timed-out answer (``retry: larger_timeout``: a step, a chunk, a document load, a diagnostic, a
tip sledgehammer, a big-step build) also carries the memory facts the server has, since neither
the server nor Isabelle records why a run was slow: ``memory_state`` (the server's memory tier on
a fresh reading when the call ended), ``heap_mb`` and ``probe_age_s`` (the session's prover's
latest ML heap from Isabelle's statistics stream and its age; None for a big-step build). They
are None on every other answer. The client repeats no call: whether a larger timeout helps is
the caller's choice."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from ._base import BASE_URL, ClientBase, raise_for_answer

# How long the client waits beyond the request budget of verify_chunk. It must cover the
# server's worst case past the budget, or the client gives up first on a call the server
# finishes: two post-report probes (2 x 20 s at the default
# ISABELLE_REPL_SUBGOALS_TIMEOUT), the server's grace (10 s), the request hooks (the death
# check's session_phase up to 5 s, the memory probe up to 15 s), plus a margin. The client
# imports nothing from the server; tests/client/test_client_waits.py checks the sum.
VERIFY_CHUNK_GRACE_S = 90.0
# The server's wait for one call past its budget: the lock wait and the run each allow
# report_call_wait_s(t) = t + 2 x (probe budget + 2 snapshot waits) + grace (90 s at the
# defaults), plus the hooks. A client that gives up sooner sees a bare ReadTimeout instead of
# the server's 409 or 504 answer. The client imports nothing from the
# server; tests/client/test_client_waits.py ties these to the server's values.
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


#: How long past a big-step request's own ``timeout`` the client waits for its answer. The
#: server answers a build that timed out only after it has killed the build's process group
#: and reaped it (``build_verify.kill_build_tree``: SIGTERM,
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
        """Run one small-step command. A failure says why (``error``), what it left (``state``)
        and whether a retry helps (``retry``); a timed-out step (``retry: larger_timeout``) also
        carries ``memory_state``, ``heap_mb`` and ``probe_age_s`` (see the module docstring)."""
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
        ``find_theorems`` and ``find_consts`` run as Isabelle's own query operations (no edit,
        so also while a fill job runs; no proof state after their output); the others are
        inserted, read and removed again (refused with ``fill_in_flight`` during a fill job).

        Code-executing / IO commands (``ML``, ``setup``, ``*_file``, ...) are rejected by the
        server with HTTP 422. Returns ``{success, output, error, execution_time}``; a timed-out
        diagnostic (``retry: larger_timeout``) also carries ``memory_state``, ``heap_mb`` and
        ``probe_age_s`` (see the module docstring).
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
        names the still-``running`` command (the likely loop) — no intermediate timeouts. A
        timed-out chunk (``retry: larger_timeout``) also carries ``memory_state``, ``heap_mb``
        and ``probe_age_s`` (see the module docstring).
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
        self,
        session_id: str,
        *,
        lease_id: str | None = None,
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

        Returns ``{success, theory, output, error, execution_time, report}``; a timed-out load
        (``retry: larger_timeout``) also carries ``memory_state``, ``heap_mb`` and
        ``probe_age_s`` (see the module docstring).
        """
        budget = timeout if timeout is not None else self.timeout
        response = await self._request(
            "PUT",
            f"{BASE_URL}/{session_id}/document",
            json_body={
                "text": text,
                "thy_name": thy_name,
                "imports": imports,
                "timeout": budget,
                "report": report,
            },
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
        raw_output (str), execution_time (float), outcome, method, rests_on_sorry; a timed-out
        run (``retry: larger_timeout``) also carries ``memory_state``, ``heap_mb`` and
        ``probe_age_s`` (see the module docstring).

        ``success`` and ``outcome == "proved"`` only for a suggestion whose own closed theorem
        holds no ``sorry`` (Isabelle's oracles of the theorem the suggestion closes at
        its subgoal, read as ``thm_oracles`` reads them; a sorry is the oracle ``skip_proof``);
        ``method`` is the first such one. An ``apply`` or ``prefer i apply`` suggestion (a goal
        with two or more subgoals) is checked on its subgoal as a ``by`` is. What the goal
        already rested on before the suggestion is not counted. A suggestion whose theorem holds
        ``skip_proof``, or that could not be checked, is listed only in ``rests_on_sorry``
        (``[{method, lemmas, reason}]``: the sorried theorems the walk of its theorem names,
        possibly none, or why the check could not run): ``suggestions`` and ``raw_output`` never
        show it. When every suggestion is such one, ``outcome`` is ``"rests_on_sorry"`` (or
        ``"error"`` when none could be checked), ``error`` says why, and ``retry`` is
        ``change_input`` (each rests on sorry) or ``unknown`` (a check could not run).

        An assumption the suggestion uses (an ``obtain``/``consider`` fact, a case premise, a
        ``subgoal`` premise) is no theorem: its sorry is in the lemma around it, not in the
        suggestion's theorem, so the suggestion is offered, as Isabelle accepts it, and the step
        that uses it reports ``used_sorry``. The check's known limits are listed once, in
        ``client/fill_limits.py``.

        The session must already be in an active proof state.
        """
        # Grace covers both the prover run AND time queued on the server-wide
        # sledgehammer semaphore (requests wait there before the ML call starts).
        http_timeout = sledgehammer_wait_s(timeout_s)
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
        self,
        session_id: str,
        line: int,
        *,
        subgoal: int = 1,
        timeout_s: int = 30,
        lease_id: str | None = None,
    ) -> dict[str, Any]:
        """Position-explicit sledgehammer (overlay; no text edits):
        ``{found, results, outcome, method, rests_on_sorry}`` or ``{found: False, error}``.
        ``found`` only for a suggestion whose own closed theorem holds no ``sorry``; the others
        are only in ``rests_on_sorry`` (``results`` never shows them), with ``state`` and
        ``retry`` when none is offered, as for :meth:`sledgehammer`."""
        response = await self._request(
            "POST",
            f"{BASE_URL}/{session_id}/sledgehammer_at",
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
        r"""Start the server-side sledgehammer job on every ``sorry`` of ``text``
        (``POST …/fill_sorries``, 202). Returns the initial job state: ``status``,
        ``n``, ``eta_s``, ``queue_position``; poll with :meth:`fill_status`.
        409 ``fill_in_flight`` while a job runs on the session.

        Each proof found is checked before its row says ``proved``: Isabelle accepts it at its
        place, and its own closed theorem rests on no oracle. One that rests on ``sorry`` (a
        sorry lemma, by name or through the simpset, a ``have … sorry`` fact, ``instance …
        sorry``, or another target of this job, which still has ``sorry`` in the job's
        document) is ``rests_on_sorry``, and ``rests_on`` names the sorried theorems; one whose
        check could not run is ``error`` with the reason; ``patched_text`` never holds either.
        One that rests on another oracle (``eval``, ``normalization``) is proved, as Isabelle
        accepts it, and ``oracles`` names it. A row never waits on another row. An assumption a
        proof uses (an ``obtain … sorry`` fact, a case premise of a rule resting on ``sorry``) is
        no oracle of the proof's theorem: the row is proved, as
        Isabelle accepts the step. When the job ends by itself, by a DELETE, or with only a
        helper session lost, ``patched_text`` is loaded once in the job's own session (no load
        starts past ``max_total_s``, or once the job's prover died of memory): each row says
        ``confirmed`` (true: the load accepted its proof where it stands; false: Isabelle rejected
        it there, so it left ``patched_text``, with Isabelle's error in ``reason``, and the text was
        loaded again; null: no load covered it), and the body's ``final_check`` says whether the
        load ran, why not, and whether the session's document now holds ``patched_text``. The load
        that accepts every kept proof also reads Isabelle's record of each lemma of
        ``patched_text``: ``lemmas: [{name, line, verdict, cause, rests_on, sorry_lines, oracles,
        error}]``, one per theory-level goal statement, ``name`` as Isabelle's statement grammar
        reads it; ``verdict`` is ``proved`` (no ``skip_proof`` in its record, no ``sorry`` left in
        its text; another oracle such as ``eval`` named in ``oracles``), ``rests_on_sorry``
        (``skip_proof`` in its record, ``rests_on`` naming the sorried theorems the walk names, or a
        ``sorry`` or ``\<proof>`` left in its text, ``sorry_lines``, which an Isabelle build rejects
        even when the record is clean; this is where an ``obtain … sorry`` fact or a case premise of
        a sorried rule shows), or ``cannot_be_read`` with its ``cause``: ``failed_proof`` (a failed
        proof or command, Isabelle's ``error``; ``oops``), ``unnamed`` (name it to have it read)
        or ``read_failed`` (the record could not be read). ``lemmas`` is null when no load
        ran (``final_check.cause`` says why), also in a 404's ``fill_job``. Known limits:
        ``client.fill_limits.FILL_CHECK_LIMITS``."""
        body: dict[str, Any] = {
            "text": text,
            "mode": mode,
            "timeout_s": int(timeout_s),
            "max_total_s": float(max_total_s),
            "load_timeout": float(load_timeout),
        }
        if provers:
            body["provers"] = provers
        for key, val in (
            ("try0_s", try0_s),
            ("nitpick_s", nitpick_s),
            ("isar", isar),
            ("split", split),
            ("parallel", parallel),
        ):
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

    async def fill_status(self, session_id: str, *, lease_id: str | None = None) -> dict[str, Any]:
        """The job state (``GET …/fill_sorries``): status, per-sorry results (with
        ``rests_on`` and ``confirmed``, see :meth:`fill_sorries`), ``patched_text``,
        ``final_check``, ``lemmas`` (see :meth:`fill_sorries`), ``eta_s``,
        ``queue_position``, parked flags, and ``stopping``: true while a cancel or a stop by the
        server waits for the job's last step (ETA 0; no step starts; the status turns terminal
        once that step left, a parallel job's helpers' too). Two fields say why, as words (read
        them, never the ``error`` or ``reason`` texts): ``stopped_by`` (also in a 404's
        ``fill_job``), null when the job ended by itself, else ``memory_error``, ``cancel``,
        ``release``, ``close``, ``reap`` or ``session_lost``; ``final_check.cause``, null when the
        load confirmed or was not needed, else ``max_total_s``, ``memory_error``, ``release``,
        ``close``, ``reap``, ``session_lost``, ``job_error``, ``load_failed``, ``second_check`` or
        ``late_proof`` (a proof that landed after the final load: the lemma verdicts were for the
        text that load read). A job a memory error stopped carries ``memory_scope`` (``prover_cap``,
        ``container``, or ``gateway`` after its gateway's memory end); ``split_end`` is null, or why
        the split pass ended early (``cause``, ``reason``, a timed-out reload's ``memory_state``,
        ``heap_mb``, ``probe_age_s``, ``memory_record``)."""
        return await self._get_json(f"{BASE_URL}/{session_id}/fill_sorries", lease_id=lease_id)

    async def fill_cancel(self, session_id: str, *, lease_id: str | None = None) -> dict[str, Any]:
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
        """Build the theory with ``isabelle build`` on the server. A build that timed out with
        its full time answers 200 ``retry: larger_timeout`` with ``memory_state`` (the server's
        tier when it ended; ``heap_mb`` and ``probe_age_s`` are None: no session)."""
        payload: dict[str, Any] = {
            "theory_name": theory_name,
            "field": field,
            "theory": theory_text,
            "timeout": timeout,
        }
        if dependencies:
            payload["dependencies"] = dependencies
        return await self._request(  # the server answers a timed-out build after its kill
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
        """Big-step verification of a ``.thy`` file: its theory name is the file's name, as
        Isabelle's build reads it (a header naming another theory is Isabelle's refusal)."""
        path = Path(file_path)
        if not path.is_file():
            raise FileNotFoundError(f"Theory file {path} not found.")
        theory_text = path.read_text(encoding="utf-8")
        return await self.verify_bigstep_text(
            theory_name=path.stem,  # Isabelle's build checks the header against the file's name
            theory_text=theory_text,
            field=field,
            timeout=timeout,
        )
