"""Heavy, live: a project heap's staleness is Isabelle's own answer, `build -n`.

Each test starts a second server (port 8001) with a heap pool state folder, allowed root and admin
token of its own, builds a small project's heap on the HOL image (never HOL-Analysis) through the
heap route, and starts sessions on it through the session route. The project has its own ROOT, a
theory in a subfolder and an ML file. Each change a hash of the ROOT text and the top-level
theories cannot see is made in its own test: the user ROOT edited, a theory added in a subfolder
(and imported there), the ML file edited. After it, a session start must answer 422
``heap_not_ready`` (stale) and leave the image as it was; after its rebuild, a session start must
answer 200 and see the new code. Also:

- a theory added in a subfolder that nothing imports is no change of the session: it stays current;
- the `-n` check itself (the pool's build tool, as the pool runs it) is timed, three times on a
  current heap and three times on a stale one, and run once while a build of the same heap runs;
  a session start during that build must say the heap is being built;
- for a project without a ROOT of its own (the pool writes one), a new top-level theory is not in
  the written ROOT, so Isabelle cannot see it: it must still read stale.

Every answer is recorded and printed (``RECORD``), and each test asserts at its end, so a run on
code that answers otherwise records its answers too. Whether an idle session started on the old
image is handed out again by an acquire after the rebuild is recorded, not asserted. Before each
session start and build the test waits (at most ``MEMORY_WAIT_S``) for the server's memory tier to
read ``ok``, and records the wait: under the heavy runs' cap two gateway JVMs share 6 GB. The
heaps, their images and build logs are deleted at the end of each test. Run it only on an idle
container, under the cap the heavy runs use."""

from __future__ import annotations

import glob
import json
import os
import statistics
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import httpx
import pytest

from server.app.core import isabelle_env
from server.app.core.config import Heap

from .support import Api, LiveSession, poly_pids

pytestmark = pytest.mark.heavy  # isabelle builds and a second server

GROUP = "live7c"
SESSION = "Live_Stale"
GEN_SESSION = "Live_Stale_Gen"
TOP = "Live_Stale_Thy"
HELPER = "Live_Stale_Helper"
EXTRA = "Live_Stale_Extra"
ML_FILE = "live_stale.ML"
HEAP_TIMEOUT = 900.0
MEMORY_WAIT_S = 90.0

ROOT_V1 = f"session {SESSION} = HOL +\n  directories sub\n  theories {TOP}\n"
ROOT_V2 = (
    f"session {SESSION} = HOL +\n  options [timeout = 600]\n  directories sub\n  theories {TOP}\n"
)
TOP_TEXT = (
    f'theory {TOP} imports "sub/{HELPER}" begin\nML_file "{ML_FILE}"\n'
    f'lemma live_stale_top: "True" by simp\nend\n'
)
HELPER_V1 = f'theory {HELPER} imports Main begin\nlemma live_stale_helper: "True" by simp\nend\n'
HELPER_V2 = f'theory {HELPER} imports {EXTRA} begin\nlemma live_stale_helper: "True" by simp\nend\n'
EXTRA_TEXT = f'theory {EXTRA} imports Main begin\nlemma live_stale_extra: "True" by simp\nend\n'


def _ml(n: int, sleep_s: int = 0) -> str:
    pause = f"val _ = Time.sleep (Time.fromSeconds {sleep_s});\n" if sleep_s else ""
    return f"{pause}val live_stale_n = {n};\n"


def _ml_is(n: int) -> str:
    return f"ML \\<open>@{{assert}} (live_stale_n = {n})\\<close>"


# ---------------------------------------------------------------- Isabelle's side


def _user_heaps() -> str:
    out = subprocess.run(
        [isabelle_env.isabelle_executable(), "getenv", "-b", "ISABELLE_HEAPS"],
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
        env=isabelle_env.child_env(),
    ).stdout.strip()
    assert out, "no ISABELLE_HEAPS"
    return out


def _outputs(heaps: str, session: str) -> List[str]:
    """The session's image and build log files under the user heaps (a failed build leaves its
    plain log, ``log/<session>``)."""
    return sorted(
        glob.glob(os.path.join(heaps, "*", session))
        + glob.glob(os.path.join(heaps, "*", "log", session))
        + glob.glob(os.path.join(heaps, "*", "log", session + ".*"))
    )


def _image_mtime(heaps: str, session: str) -> Optional[float]:
    images = glob.glob(os.path.join(heaps, "*", session))
    return os.stat(images[0]).st_mtime if images else None


def _no_build_check(root_dir: str, session: str) -> Dict[str, Any]:
    """The pool's staleness check, as the pool runs it: its build tool with ``-n``."""
    started = time.monotonic()
    done = subprocess.run(
        [isabelle_env.isabelle_executable(), Heap.BUILD_TOOL, "-n", "-d", root_dir, session],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env=isabelle_env.child_env(),
    )
    return {
        "rc": done.returncode,
        "s": round(time.monotonic() - started, 2),
        "output": (done.stdout + done.stderr)[-400:],
    }


def _timed_checks(root_dir: str, session: str) -> Dict[str, Any]:
    runs = [_no_build_check(root_dir, session) for _ in range(3)]
    return {
        "rcs": [r["rc"] for r in runs],
        "times_s": [r["s"] for r in runs],
        "median_s": statistics.median(r["s"] for r in runs),
        "output": runs[-1]["output"],
    }


# ---------------------------------------------------------------- the server's side


class _Heaps:
    """The heap and session routes of one server, every answer recorded."""

    def __init__(self, api: Api, token: str, heaps: str) -> None:
        self.api, self.token, self.heaps = api, token, heaps
        self.record: List[Dict[str, Any]] = []

    def note(self, step: str, **facts: Any) -> Dict[str, Any]:
        row = {"step": step, **facts}
        self.record.append(row)
        print(f"\nRECORD {json.dumps(row)}")
        return row

    def row(self, step: str) -> Dict[str, Any]:
        rows = [r for r in self.record if r["step"] == step]
        assert rows, f"no {step} in the record"
        return rows[-1]

    def memory_wait(self) -> float:
        """Wait until the server's memory tier reads ``ok`` (at most MEMORY_WAIT_S); the wait."""
        started = time.monotonic()
        while time.monotonic() - started < MEMORY_WAIT_S:
            if self.api.http.get("/api/v1/memory").json().get("state") == "ok":
                break
            time.sleep(2.0)
        return round(time.monotonic() - started, 1)

    def build(self, project: Path, session_name: Optional[str] = None) -> Dict[str, Any]:
        body: Dict[str, Any] = {"task_group": GROUP, "project": str(project)}
        if session_name:
            body["session_name"] = session_name
        waited = self.memory_wait()
        started = time.monotonic()
        r = self.api.http.post("/api/v1/heaps/build", json=body, timeout=HEAP_TIMEOUT)
        out = r.json()
        return {
            "status": r.status_code,
            "heap_status": out.get("status"),
            "error": out.get("error"),
            "s": round(time.monotonic() - started, 1),
            "memory_wait_s": waited,
            "root_dir": out.get("root_dir"),
        }

    def manifest_status(self, project: Path) -> Optional[str]:
        r = self.api.http.get(f"/api/v1/heaps/{GROUP}/{project}")
        return r.json().get("status") if r.status_code == 200 else f"http {r.status_code}"

    def delete(self, project: Path) -> int:
        return self.api.http.delete(
            f"/api/v1/heaps/{GROUP}/{project}", headers={"X-Admin-Token": self.token}
        ).status_code

    def start(
        self,
        project: Path,
        session: str,
        route: str = "create",
        probe: Optional[Callable[[LiveSession], Any]] = None,
        keep: bool = False,
    ) -> Tuple[Dict[str, Any], Optional[LiveSession]]:
        """A session start on the project's heap: its answer, its time, whether the heap image
        changed meanwhile (a build during the start), and what ``probe`` reads in the session.
        The session is closed unless ``keep``."""
        path = "/api/v1/sessions" + ("/acquire" if route == "acquire" else "")
        waited = self.memory_wait()
        before = _image_mtime(self.heaps, session)
        started = time.monotonic()
        r = self.api.http.post(
            path,
            json={"task_group": GROUP, "project": str(project), "label": "live-heap-staleness"},
            timeout=HEAP_TIMEOUT,
        )
        took = round(time.monotonic() - started, 1)
        body = r.json()
        facts: Dict[str, Any] = {
            "route": route,
            "status": r.status_code,
            "s": took,
            "memory_wait_s": waited,
            "image_rebuilt": _image_mtime(self.heaps, session) != before,
            "error": body.get("error"),
            "detail": str(body.get("detail", ""))[:600],
            "retry": body.get("retry"),
            "reused": body.get("reused"),
        }
        if r.status_code != 200:
            return facts, None
        live = LiveSession(self.api, body["session_id"], body.get("lease_id"))
        try:
            if probe is not None:
                facts["probe"] = probe(live)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            facts["probe"] = f"failed: {type(exc).__name__}: {exc}"
        if not keep:
            problem = live.close_session()
            assert problem is None, problem
            return facts, None
        return facts, live


def _sees(*commands: str) -> Callable[[LiveSession], bool]:
    """A probe: True when every command succeeds in a theory on the heap's top theory."""

    def probe(live: LiveSession) -> bool:
        live.enter(f"Live_Probe_{uuid.uuid4().hex[:6]}", [f"{SESSION}.{TOP}"])
        return all(live.command(c).get("success") is True for c in commands)

    return probe


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "user_root_project"
    _write(project / "ROOT", ROOT_V1)
    _write(project / f"{TOP}.thy", TOP_TEXT)
    _write(project / "sub" / f"{HELPER}.thy", HELPER_V1)
    _write(project / ML_FILE, _ml(1))
    return project


def _stale(row: Dict[str, Any]) -> bool:
    return (
        row["status"] == 422
        and row["error"] == "heap_not_ready"
        and "stale" in row["detail"]
        and not row["image_rebuilt"]
    )


@pytest.fixture
def heaps_api(second_server: Callable[..., Api], tmp_path: Path) -> Iterator[_Heaps]:
    """A second server with a heap pool of its own; its heaps deleted afterwards."""
    heaps = _user_heaps()
    for session in (SESSION, GEN_SESSION):
        assert not _outputs(heaps, session), f"{session} outputs exist already"
    token = f"ips7c{uuid.uuid4().hex}"
    api = second_server(
        ISABELLE_HEAP_POOL_DIR=str(tmp_path / "heap_state"),
        ISABELLE_HEAP_POOL_ALLOWED_ROOTS=str(tmp_path),
        ISABELLE_ADMIN_TOKEN=token,
        ISABELLE_ALLOW_ML_COMMANDS="true",
        ISABELLE_POOL_SIZE="2",
        ISABELLE_GATEWAY_UNCOMMIT_DELAY_S="5",
    )
    h = _Heaps(api, token, heaps)
    yield h
    deleted = [h.delete(p) for p in (tmp_path / "user_root_project", tmp_path / "gen_root_project")]
    for session in (SESSION, GEN_SESSION):
        for path in _outputs(heaps, session):
            os.remove(path)
    print(f"\nRECORD_ALL {json.dumps(h.record)}\ndeleted: {deleted}")
    for session in (SESSION, GEN_SESSION):
        assert not _outputs(heaps, session)


def _change_then_rebuild(
    h: _Heaps,
    project: Path,
    name: str,
    edit: Callable[[], None],
    sees: Optional[Callable[[LiveSession], bool]],
) -> None:
    edit()
    h.note(
        f"start_after_{name}",
        **h.start(project, SESSION, probe=sees)[0],
        manifest=h.manifest_status(project),
    )
    h.note(f"rebuild_{name}", **h.build(project))
    h.note(f"start_after_rebuild_{name}", **h.start(project, SESSION, probe=sees)[0])


def _assert_stale_then_current(h: _Heaps, name: str) -> None:
    after = h.row(f"start_after_{name}")
    assert _stale(after) and after["manifest"] == "stale", after
    assert h.row(f"rebuild_{name}")["heap_status"] == "ready", h.row(f"rebuild_{name}")
    again = h.row(f"start_after_rebuild_{name}")
    assert again["status"] == 200 and again.get("probe") in (None, True), again


# ---------------------------------------------------------------- the tests


def test_an_edited_user_root_marks_the_heap_stale_until_its_rebuild(
    heaps_api: _Heaps, tmp_path: Path
) -> None:
    h, project = heaps_api, _project(tmp_path)
    built = h.note("build", **h.build(project))
    root_dir = built["root_dir"] or str(project)
    h.note("check_current", **_timed_checks(root_dir, SESSION))
    h.note("start_current", **h.start(project, SESSION, probe=_sees(_ml_is(1)))[0])
    _write(project / "ROOT", ROOT_V2)
    h.note("check_stale_root", **_timed_checks(root_dir, SESSION))
    _change_then_rebuild(h, project, "root", lambda: None, None)

    assert h.row("build")["heap_status"] == "ready"
    assert h.row("check_current")["rcs"] == [0, 0, 0]
    start = h.row("start_current")
    assert start["status"] == 200 and start["probe"] is True and not start["image_rebuilt"], start
    assert all(rc != 0 for rc in h.row("check_stale_root")["rcs"])
    _assert_stale_then_current(h, "root")


def test_a_theory_added_in_a_subfolder_marks_the_heap_stale_until_its_rebuild(
    heaps_api: _Heaps, tmp_path: Path
) -> None:
    h, project = heaps_api, _project(tmp_path)
    h.note("build", **h.build(project))

    def add_subfolder_theory() -> None:
        _write(project / "sub" / f"{EXTRA}.thy", EXTRA_TEXT)
        _write(project / "sub" / f"{HELPER}.thy", HELPER_V2)

    _change_then_rebuild(
        h, project, "subfolder", add_subfolder_theory, _sees("thm live_stale_extra")
    )
    _write(
        project / "sub" / "Live_Stale_Unused.thy",
        "theory Live_Stale_Unused imports Main begin\nend\n",
    )
    h.note(
        "start_after_unused_subfolder_theory",
        **h.start(project, SESSION)[0],
        manifest=h.manifest_status(project),
    )

    assert h.row("build")["heap_status"] == "ready"
    _assert_stale_then_current(h, "subfolder")
    unused = h.row("start_after_unused_subfolder_theory")
    assert unused["status"] == 200 and unused["manifest"] == "ready", unused


def test_an_edited_ml_file_marks_the_heap_stale_until_its_rebuild(
    heaps_api: _Heaps, tmp_path: Path
) -> None:
    h, project = heaps_api, _project(tmp_path)
    h.note("build", **h.build(project))
    # An idle session started on this image, released to the pool before the change.
    old_facts, old = h.start(project, SESSION, route="acquire", keep=True)
    h.note("acquire_before_ml", **old_facts)
    assert old is not None, old_facts
    r = h.api.http.post(f"/api/v1/sessions/{old.sid}/release", headers={"X-Lease-Id": old.lease})
    h.note("release_before_ml", status=r.status_code)
    try:
        _write(project / ML_FILE, _ml(2))
        h.note(
            "start_after_ml",
            **h.start(project, SESSION, probe=_sees(_ml_is(2)))[0],
            manifest=h.manifest_status(project),
        )
        acquired, again = h.start(
            project, SESSION, route="acquire", probe=_sees(_ml_is(2)), keep=True
        )
        h.note("acquire_after_ml", **acquired)
        if again is not None:
            again.close_session()
        h.note("rebuild_ml", **h.build(project))
        acquired, again = h.start(
            project, SESSION, route="acquire", probe=_sees(_ml_is(2)), keep=True
        )
        h.note("acquire_after_rebuild_ml", **acquired)  # a new session on the rebuilt image
        if again is not None:
            again.close_session()
        h.note("start_after_rebuild_ml", **h.start(project, SESSION, probe=_sees(_ml_is(2)))[0])
    finally:  # released, it has no lease: an admin close (a 404 when an acquire closed it)
        r = h.api.http.delete(f"/api/v1/sessions/{old.sid}", headers={"X-Admin-Token": h.token})
        h.note("close_old_session", status=r.status_code)

    assert h.row("build")["heap_status"] == "ready"
    _assert_stale_then_current(h, "ml")
    assert _stale(h.row("acquire_after_ml")), h.row("acquire_after_ml")
    rebuilt = h.row("acquire_after_rebuild_ml")  # the old image's idle session is not reused
    assert (
        rebuilt["status"] == 200 and rebuilt["reused"] is not True and rebuilt.get("probe") is True
    ), rebuilt


def test_a_check_while_a_build_of_the_same_heap_runs_never_reads_ready(
    heaps_api: _Heaps, tmp_path: Path
) -> None:
    h, project = heaps_api, _project(tmp_path)
    built = h.note("build", **h.build(project))
    root_dir = built["root_dir"] or str(project)
    _write(project / ML_FILE, _ml(3, sleep_s=20))  # the next build sleeps 20 s in the ML file
    before = poly_pids()
    result: Dict[str, Any] = {}

    def build_in_background() -> None:
        with httpx.Client(base_url=h.api.base, timeout=HEAP_TIMEOUT) as client:
            started = time.monotonic()
            r = client.post(
                "/api/v1/heaps/build", json={"task_group": GROUP, "project": str(project)}
            )
            result.update(
                status=r.status_code,
                heap_status=r.json().get("status"),
                s=round(time.monotonic() - started, 1),
            )

    h.memory_wait()
    worker = threading.Thread(target=build_in_background, daemon=True)
    worker.start()
    deadline = time.monotonic() + 180
    while not poly_pids() - before and time.monotonic() < deadline and worker.is_alive():
        time.sleep(0.5)
    time.sleep(2.0)  # the build's prover is in the ML file's sleep
    during: Dict[str, Any] = {
        "build_prover_seen": bool(poly_pids() - before),
        "manifest": h.manifest_status(project),
    }
    during["no_build_check"] = _no_build_check(root_dir, SESSION)
    during["start"] = h.start(project, SESSION)[0]
    during["build_still_running"] = worker.is_alive()
    h.note("during_build", **during)
    worker.join(HEAP_TIMEOUT)
    h.note("concurrent_build", **result)
    h.note("check_after_concurrent_build", **_no_build_check(root_dir, SESSION))
    h.note("start_after_concurrent_build", **h.start(project, SESSION, probe=_sees(_ml_is(3)))[0])

    assert during["build_prover_seen"] and during["build_still_running"], during
    assert during["manifest"] == "building", during
    assert during["start"]["status"] == 422 and during["start"]["error"] == "heap_not_ready"
    assert "building" in during["start"]["detail"] and during["start"]["retry"] == "after_seconds"
    assert h.row("concurrent_build")["heap_status"] == "ready"
    assert h.row("check_after_concurrent_build")["rc"] == 0
    after = h.row("start_after_concurrent_build")
    assert after["status"] == 200 and after["probe"] is True, after


def test_a_new_top_level_theory_of_a_project_without_a_root_still_reads_stale(
    heaps_api: _Heaps, tmp_path: Path
) -> None:
    h, project = heaps_api, tmp_path / "gen_root_project"
    _write(
        project / "Live_Gen_A.thy",
        'theory Live_Gen_A imports Main begin\nlemma live_gen_a: "True" by simp\nend\n',
    )
    _write(
        project / "Live_Gen_B.thy",
        'theory Live_Gen_B imports Live_Gen_A begin\nlemma live_gen_b: "True" by simp\nend\n',
    )
    h.note("gen_build", **h.build(project, session_name=GEN_SESSION))
    h.note("gen_start_current", **h.start(project, GEN_SESSION)[0])
    _write(project / "Live_Gen_C.thy", "theory Live_Gen_C imports Main begin\nend\n")
    h.note(
        "gen_start_after_new_top_level_theory",
        **h.start(project, GEN_SESSION)[0],
        manifest=h.manifest_status(project),
    )

    assert h.row("gen_build")["heap_status"] == "ready"
    assert h.row("gen_start_current")["status"] == 200
    after = h.row("gen_start_after_new_top_level_theory")
    assert _stale(after) and after["manifest"] == "stale", after
