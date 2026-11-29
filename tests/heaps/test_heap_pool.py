"""Unit tests for the heap pool (Stage 3) — no Isabelle backend needed.

The `isabelle` subprocesses (the build, and the staleness check: the same tool with ``-n``) are
faked by monkeypatching ``asyncio.create_subprocess_exec``; state dirs are tmp_path.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from pydantic import ValidationError

from server.app.api.v1.schemas.heap_models import HeapBuildRequest
from server.app.api.v1.schemas.session_models import SessionAcquireRequest, SessionCreateRequest
from server.app.bigstep import build_verify
from server.app.bigstep.build_verify import BUILD_MARK_KEY
from server.app.core.config import Heap
from server.app.errors import Retry, State
from server.app.heaps.heap_errors import (
    HeapBuildFailed,
    HeapBuildInProgress,
    HeapCheckFailed,
    HeapCrossGroup,
    HeapNotFound,
    HeapNotReady,
)
from server.app.heaps.heap_pool import HeapPool
from tests.bigstep.test_bigstep_answers import _heap_client, _heap_post


class _FakeProc:
    pid = 2**22 + 7  # no such process: a kill of its group finds nothing

    def __init__(self, returncode=0, out=b"Build OK\n", delay=0.0):
        self.returncode = returncode
        self._out = out
        self._delay = delay

    async def communicate(self):
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._out, b""


def _fake_exec(monkeypatch, returncode=0, delay=0.0, check=None):
    """Every build answers ``returncode`` after ``delay`` (``check["build_delay"]`` when set);
    the ``-n`` check answers ``check["rc"]`` with ``check["out"]`` after ``check["delay"]``, or
    raises ``check["raise"]`` (read at each call, so a test can change them; exit 0 by default).
    Returns every call: its argv and keyword arguments."""
    check = check if check is not None else {}
    calls = []

    async def fake(*args, **kwargs):
        argv = [str(a) for a in args]
        calls.append({"argv": argv, "kwargs": kwargs})
        if "-n" in argv:
            if check.get("raise") is not None:
                raise check["raise"]
            return _FakeProc(
                returncode=check.get("rc", 0),
                out=check.get("out", b""),
                delay=check.get("delay", 0.0),
            )
        return _FakeProc(returncode=returncode, delay=check.get("build_delay", delay))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake)
    return calls


def _resolve(pool, *args, **kwargs):
    return asyncio.run(pool.resolve_for_session(*args, **kwargs))


def _project(tmp_path, name="proj"):
    proj = tmp_path / name
    proj.mkdir()
    (proj / "Bar.thy").write_text(
        "theory Bar imports Main begin\nlemma bar_lemma: True by simp\nend\n"
    )
    (proj / "Baz.thy").write_text(
        "theory Baz imports Bar begin\nlemma baz_lemma: True by (simp add: bar_lemma)\nend\n"
    )
    return proj


def _pool(tmp_path, monkeypatch, **fake_kwargs):
    _fake_exec(monkeypatch, **fake_kwargs)
    return HeapPool(state_dir=str(tmp_path / "heap_state"), allowed_roots=[str(tmp_path)])


# ------------------------------------------- list_available_heaps (admin)


def _fake_homes(tmp_path):
    """A user home with a HOL-Analysis image and a distribution home with HOL."""
    user_heaps = tmp_path / "user" / "heaps" / "polyml_x86_64"
    user_heaps.mkdir(parents=True)
    (user_heaps / "HOL-Analysis").write_bytes(b"\x00" * 1024)
    (user_heaps / "log").mkdir()  # log dir must be skipped
    dist_heaps = tmp_path / "dist" / "heaps" / "polyml_x86_64"
    dist_heaps.mkdir(parents=True)
    (dist_heaps / "HOL").write_bytes(b"\x00" * (2 * 1024 * 1024))
    return tmp_path / "user", tmp_path / "dist"


def test_isabelle_binary_follows_isabelle_home(tmp_path, monkeypatch):
    """Native installs put Isabelle anywhere; the heap pool must resolve the
    launcher from ISABELLE_HOME exactly like the gateway does, with the
    container path as the fallback (2026-10-05, native-install README)."""
    from server.app.core.config import Isabelle

    monkeypatch.setattr(Isabelle, "HOME", "/srv/Isabelle2026")
    assert HeapPool(state_dir=str(tmp_path)).isabelle == "/srv/Isabelle2026/bin/isabelle"
    monkeypatch.setattr(Isabelle, "HOME", None)
    assert HeapPool(state_dir=str(tmp_path)).isabelle == "/opt/isabelle/bin/isabelle"
    assert HeapPool(state_dir=str(tmp_path), isabelle="/x/isabelle").isabelle == "/x/isabelle"


def test_the_heap_settings_read_their_pool_names_only(monkeypatch):
    """ISABELLE_HEAP_* became ISABELLE_HEAP_POOL_* so nothing shadows Isabelle's own
    ISABELLE_HEAPS family; the old names are no longer read."""
    from server.app.core.config import HeapSettings

    for name in ("GC_IMAGES", "BUILD_TIMEOUT_S", "ALLOWED_ROOTS"):
        monkeypatch.delenv(f"ISABELLE_HEAP_POOL_{name}", raising=False)
    monkeypatch.setenv("ISABELLE_HEAP_GC_IMAGES", "false")
    monkeypatch.setenv("ISABELLE_HEAP_BUILD_TIMEOUT_S", "12")
    monkeypatch.setenv("ISABELLE_HEAP_ALLOWED_ROOTS", "/x")
    heap = HeapSettings()
    assert (heap.GC_IMAGES, heap.BUILD_TIMEOUT_S) == (True, 3600.0)
    assert heap.ALLOWED_ROOTS != ["/x"]
    monkeypatch.setenv("ISABELLE_HEAP_POOL_GC_IMAGES", "false")
    assert HeapSettings().GC_IMAGES is False


def test_available_heaps_lists_base_images(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    user, dist = _fake_homes(tmp_path)
    pool._home_user, pool._home = user, dist
    found = pool.list_available_heaps()
    by_session = {h["session"]: h for h in found}
    assert set(by_session) == {"HOL-Analysis", "HOL"}
    assert by_session["HOL-Analysis"]["origin"] == "user"
    assert by_session["HOL"]["origin"] == "distribution"
    assert by_session["HOL"]["size_mb"] > 0
    assert all(h["platform"] == "polyml_x86_64" for h in found)


def test_available_heaps_tags_pool_images(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    user, dist = _fake_homes(tmp_path)
    (user / "heaps" / "polyml_x86_64" / "Hp1").write_bytes(b"\x00" * 512)
    pool._home_user, pool._home = user, dist
    by_session = {h["session"]: h for h in pool.list_available_heaps()}
    assert by_session["Hp1"]["origin"] == "pool"
    assert by_session["HOL-Analysis"]["origin"] == "user"


def test_available_heaps_missing_homes(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    pool._home_user, pool._home = False, False  # getenv failed
    assert pool.list_available_heaps() == []


# ------------------------------------------------- delete_heap_image (admin)


def test_delete_heap_image_removes_file_and_logs(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    user, dist = _fake_homes(tmp_path)
    logdir = user / "heaps" / "polyml_x86_64" / "log"
    (logdir / "HOL-Analysis.gz").write_bytes(b"log")
    pool._home_user, pool._home = user, dist
    out = pool.delete_heap_image("HOL-Analysis")
    assert out["deleted"] == "HOL-Analysis"
    assert out["platform"] == "polyml_x86_64"
    assert out["freed_mb"] >= 0
    assert not (user / "heaps" / "polyml_x86_64" / "HOL-Analysis").exists()
    assert not (logdir / "HOL-Analysis.gz").exists()
    # distribution image untouched
    assert (dist / "heaps" / "polyml_x86_64" / "HOL").exists()


def test_delete_heap_image_never_touches_distribution(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    user, dist = _fake_homes(tmp_path)
    pool._home_user, pool._home = user, dist
    # HOL exists only in the distribution home: not deletable through this path
    with pytest.raises(HeapNotFound):
        pool.delete_heap_image("HOL")
    assert (dist / "heaps" / "polyml_x86_64" / "HOL").exists()


def test_delete_heap_image_missing_raises(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    user, dist = _fake_homes(tmp_path)
    pool._home_user, pool._home = user, dist
    with pytest.raises(HeapNotFound):
        pool.delete_heap_image("NoSuchSession")


def test_build_ready_and_manifest_roundtrip(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    entry = asyncio.run(pool.build("alpha", str(proj), session_name="Hp1", built_by="alpha"))
    assert entry["status"] == "ready"
    assert entry["session_name"] == "Hp1"
    assert entry["built_at"] is not None
    # scratch ROOT generated (no user ROOT in the project)
    assert "_roots" in entry["root_dir"]
    assert "session Hp1 = HOL +" in entry["root_text"]
    assert 'directories "' in entry["root_text"]

    # registry rebuilt from the persisted manifest
    pool2 = HeapPool(state_dir=str(tmp_path / "heap_state"))
    loaded = pool2.get("alpha", str(proj))
    assert loaded is not None
    assert loaded["status"] == "ready"
    assert loaded["fingerprint"] == entry["fingerprint"]
    files = {f["path"].replace("\\", "/").split("/")[-1]: f for f in loaded["theory_files"]}
    assert set(files) == {"Bar.thy", "Baz.thy"}
    assert all(len(f["sha256"]) == 64 and f["mtime"] > 0 for f in files.values())


def test_user_root_preferred(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    (proj / "ROOT").write_text("session MyProj = HOL +\n  theories\n    Bar\n    Baz\n")
    entry = asyncio.run(pool.build("alpha", str(proj)))
    assert entry["root_dir"] == str(proj)  # user ROOT wins
    assert entry["session_name"] == "MyProj"  # parsed from ROOT


def test_staleness_gate(tmp_path, monkeypatch):
    """An edited theory: Isabelle's check (exit 1) marks the heap stale, persisted."""
    check = {"rc": 0}
    _fake_exec(monkeypatch, check=check)
    pool = HeapPool(state_dir=str(tmp_path / "heap_state"), allowed_roots=[str(tmp_path)])
    proj = _project(tmp_path)
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    entry = _resolve(pool, "alpha", heap_session="Hp1")
    assert entry["status"] == "ready"

    (proj / "Bar.thy").write_text(
        "theory Bar imports Main begin\n"
        "lemma bar_lemma: True by simp\nlemma b2: True by simp\nend\n"
    )
    check["rc"] = 1  # Isabelle: not current
    with pytest.raises(HeapNotReady) as exc_info:
        _resolve(pool, "alpha", heap_session="Hp1")
    assert "stale" in str(exc_info.value)
    assert exc_info.value.status_code == 422
    assert pool.get("alpha", str(proj))["status"] == "stale"
    reloaded = HeapPool(state_dir=str(tmp_path / "heap_state"))
    assert reloaded.get("alpha", str(proj))["status"] == "stale"


def test_build_lock_per_key(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch, delay=0.3)
    proj = _project(tmp_path)

    async def run_two():
        first = asyncio.create_task(pool.build("alpha", str(proj), session_name="Hp1"))
        await asyncio.sleep(0.05)  # let the first build take the lock
        with pytest.raises(HeapBuildInProgress) as exc_info:
            await pool.build("alpha", str(proj), session_name="Hp1")
        assert exc_info.value.status_code == 409
        return await first

    entry = asyncio.run(run_two())
    assert entry["status"] == "ready"


def test_group_isolation(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))

    entry = _resolve(pool, "alpha", heap_session="Hp1")
    assert entry["session_name"] == "Hp1"

    with pytest.raises(HeapCrossGroup) as exc_info:
        _resolve(pool, "beta", heap_session="Hp1")
    assert exc_info.value.status_code == 403

    with pytest.raises(HeapNotFound) as exc_info:
        _resolve(pool, "beta", heap_session="Nope")
    assert exc_info.value.status_code == 404


def test_failed_build_recorded(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch, returncode=1)
    proj = _project(tmp_path)
    with pytest.raises(HeapBuildFailed):
        asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    entry = pool.get("alpha", str(proj))
    assert entry["status"] == "failed"
    with pytest.raises(HeapNotReady):
        _resolve(pool, "alpha", heap_session="Hp1")


def test_interrupted_build_comes_back_failed(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    # simulate a crash mid-build: rewrite the manifest as "building"
    path = pool._manifest_path("alpha", str(proj))
    data = json.loads(path.read_text())
    data["status"] = "building"
    path.write_text(json.dumps(data))
    pool2 = HeapPool(state_dir=str(tmp_path / "heap_state"))
    assert pool2.get("alpha", str(proj))["status"] == "failed"


def test_delete_heap_and_group(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    assert pool.delete("alpha", str(proj)) is True
    assert pool.get("alpha", str(proj)) is None
    assert pool.delete("alpha", str(proj)) is False

    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    assert pool.groups()[0]["task_group"] == "alpha"
    assert pool.delete_group("alpha") == 1
    assert pool.groups() == []


def test_schema_defaults_and_validation():
    req = SessionCreateRequest()
    assert req.task_group is None and req.heap_session is None and req.project is None
    acq = SessionAcquireRequest()
    assert acq.task_group is None and acq.heap_session is None
    # a project under the first allowed root (this checkout by default; /app in the container)
    import os

    from server.app.core.config import Heap

    project = os.path.join(Heap.ALLOWED_ROOTS[0], "x")
    with pytest.raises(ValidationError):
        HeapBuildRequest(project=project)  # task_group is required
    ok = HeapBuildRequest(task_group="alpha", project=project)
    assert ok.session_name is None


def test_rebuild_without_session_name_keeps_existing_name(tmp_path, monkeypatch):
    """Regression: rebuilding without session_name must not re-derive the name
    from the project dir (that renamed the heap and orphaned sessions)."""
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    entry = asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    assert entry["session_name"] == "Hp1"
    # change a source so the rebuild isn't a no-op fingerprint-wise
    (proj / "Bar.thy").write_text(
        "theory Bar imports Main begin\nlemma bar_lemma2: True by simp\nend\n"
    )
    entry2 = asyncio.run(pool.build("alpha", str(proj)))
    assert entry2["session_name"] == "Hp1"
    assert entry2["status"] == "ready"


def _fake_home(tmp_path, session_names):
    """Fake ISABELLE_HOME_USER with heap images + logs for the given sessions.
    Poly/ML heap images are single FILES at heaps/<platform>/<session>."""
    home = tmp_path / "home_user"
    for name in session_names:
        img = home / "heaps" / "polyml-test_platform" / name
        img.parent.mkdir(parents=True, exist_ok=True)
        img.write_text("heap")
        log = home / "heaps" / "polyml-test_platform" / "log"
        log.mkdir(parents=True, exist_ok=True)
        (log / f"{name}.db").write_text("log")
    return home


def test_delete_gcs_heap_image(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    home = _fake_home(tmp_path, ["Hp1"])
    monkeypatch.setattr(pool, "_home_user", home)
    assert pool.delete("alpha", str(proj))
    assert not (home / "heaps" / "polyml-test_platform" / "Hp1").exists()
    assert not (home / "heaps" / "polyml-test_platform" / "log" / "Hp1.db").exists()


def test_delete_keeps_image_while_other_entry_references_it(tmp_path, monkeypatch):
    pool = _pool(tmp_path, monkeypatch)
    proj = _project(tmp_path)
    proj2 = _project(tmp_path, "proj2")
    asyncio.run(pool.build("alpha", str(proj), session_name="Hp1"))
    asyncio.run(pool.build("beta", str(proj2), session_name="Hp1"))  # same name, other group
    home = _fake_home(tmp_path, ["Hp1"])
    monkeypatch.setattr(pool, "_home_user", home)
    pool.delete("alpha", str(proj))
    # beta still references the session name — image must survive
    assert (home / "heaps" / "polyml-test_platform" / "Hp1").exists()
    pool.delete("beta", str(proj2))
    # last reference gone — GC'd
    assert not (home / "heaps" / "polyml-test_platform" / "Hp1").exists()


# ------------------------------------------------- staleness: Isabelle's build -n


def _built(tmp_path, monkeypatch, check, *, user_root=False):
    """A ready heap of ``_project`` (with a ROOT of its own when ``user_root``)."""
    calls = _fake_exec(monkeypatch, check=check)
    pool = HeapPool(
        state_dir=str(tmp_path / "heap_state"), isabelle="isabelle", allowed_roots=[str(tmp_path)]
    )
    proj = _project(tmp_path)
    if user_root:
        (proj / "ROOT").write_text("session MyProj = HOL +\n  theories\n    Bar\n    Baz\n")
    entry = asyncio.run(pool.build("alpha", str(proj), session_name=None if user_root else "Hp1"))
    assert entry["status"] == "ready"
    return pool, proj, entry, calls


def _checks(calls):
    return [c for c in calls if "-n" in c["argv"]]


def test_a_current_heap_is_isabelles_answer_with_fixed_arguments(tmp_path, monkeypatch):
    pool, proj, entry, calls = _built(tmp_path, monkeypatch, {"rc": 0})
    assert _resolve(pool, "alpha", project=str(proj)) is entry
    checks = _checks(calls)
    assert [c["argv"] for c in checks] == [
        ["isabelle", Heap.BUILD_TOOL, "-n", "-d", entry["root_dir"], "Hp1"]
    ]
    assert checks[0]["kwargs"]["start_new_session"] is True  # its own group: killed whole
    assert BUILD_MARK_KEY in checks[0]["kwargs"]["env"]
    assert entry["status"] == "ready"


@pytest.mark.parametrize(
    "rc, out, words",
    [
        (1, b"", "Isabelle's build -n finds session Hp1 not current"),
        (
            2,
            b'*** Undefined session(s): "Hp1"\n',
            'Isabelle cannot check session Hp1 against its build: *** Undefined session(s): "Hp1"',
        ),
    ],
    ids=["not_current", "isabelle_error"],
)
def test_isabelles_no_marks_the_heap_stale_with_its_reason(tmp_path, monkeypatch, rc, out, words):
    pool, proj, entry, calls = _built(tmp_path, monkeypatch, {"rc": rc, "out": out})
    with pytest.raises(HeapNotReady) as exc_info:
        _resolve(pool, "alpha", project=str(proj))
    exc = exc_info.value
    assert exc.status_code == 422 and exc.state is State.UNCHANGED
    assert exc.retry is Retry.CHANGE_INPUT
    assert f"heap Hp1 is stale: {words}" in str(exc) and "rebuild with POST" in str(exc), str(exc)
    assert entry["status"] == "stale"
    assert (
        HeapPool(state_dir=str(tmp_path / "heap_state")).get("alpha", str(proj))["status"]
        == "stale"
    )  # persisted

    with pytest.raises(HeapNotReady) as again:  # marked: answered as before, no second check
        _resolve(pool, "alpha", project=str(proj))
    assert "is stale (sources changed since build)" in str(again.value)
    assert len(_checks(calls)) == 1


@pytest.mark.parametrize(
    "how, words",
    [
        ("timeout", "did not finish within 0.05 s"),
        ("cannot_start", "could not start (no such file: isabelle)"),
        ("killed", "ended without an answer (exit -9)"),
    ],
)
def test_a_check_with_no_answer_leaves_the_heap_ready(tmp_path, monkeypatch, how, words):
    check = {}
    pool, proj, entry, _ = _built(tmp_path, monkeypatch, check)
    killed = []

    async def fake_kill(_proc, mark=None, _reap_timeout=30.0):
        killed.append(mark)

    monkeypatch.setattr(build_verify, "kill_build_tree", fake_kill)
    if how == "timeout":
        monkeypatch.setattr(type(Heap), "CHECK_TIMEOUT_S", 0.05, raising=False)
        check["delay"] = 1.0
    elif how == "cannot_start":
        check["raise"] = FileNotFoundError("no such file: isabelle")
    else:
        check["rc"] = -9
    with pytest.raises(HeapCheckFailed) as exc_info:
        _resolve(pool, "alpha", project=str(proj))
    exc = exc_info.value
    assert exc.status_code == 502 and exc.error_word == "heap_check_failed"
    assert exc.state is State.UNCHANGED and exc.retry is Retry.UNKNOWN
    assert words in str(exc) and "nothing was started" in str(exc), str(exc)
    assert "status is unchanged" in str(exc)
    assert entry["status"] == "ready" and pool.get("alpha", str(proj)) is entry
    assert len(killed) == (1 if how == "timeout" else 0) and all(killed)


def test_a_project_without_a_root_has_its_root_written_again_and_compared(tmp_path, monkeypatch):
    """The written ROOT names the top-level theories of the build; Isabelle reads that ROOT, so
    a theory added since is caught by the compare, before Isabelle is asked."""
    pool, proj, entry, calls = _built(tmp_path, monkeypatch, {"rc": 0})
    assert _resolve(pool, "alpha", project=str(proj)) is entry  # the same ROOT: Isabelle asked
    assert len(_checks(calls)) == 1
    (proj / "Qux.thy").write_text("theory Qux imports Main begin\nend\n")
    with pytest.raises(HeapNotReady) as exc_info:
        _resolve(pool, "alpha", project=str(proj))
    assert "its top-level theory files changed" in str(exc_info.value), str(exc_info.value)
    assert len(_checks(calls)) == 1
    assert entry["status"] == "stale"


def test_a_root_of_its_own_added_later_marks_the_heap_stale(tmp_path, monkeypatch):
    pool, proj, _, calls = _built(tmp_path, monkeypatch, {"rc": 0})
    (proj / "ROOT").write_text("session Hp1 = HOL +\n  theories\n    Bar\n")
    with pytest.raises(HeapNotReady) as exc_info:
        _resolve(pool, "alpha", project=str(proj))
    assert "its project has a ROOT of its own now" in str(exc_info.value), str(exc_info.value)
    assert not _checks(calls)


def test_a_project_with_its_own_root_is_left_to_isabelle(tmp_path, monkeypatch):
    """No ROOT is written for it: a top-level theory its ROOT does not name is no change of the
    session, and Isabelle's answer decides."""
    pool, proj, entry, calls = _built(tmp_path, monkeypatch, {"rc": 0}, user_root=True)
    (proj / "Qux.thy").write_text("theory Qux imports Main begin\nend\n")
    assert _resolve(pool, "alpha", project=str(proj)) is entry
    assert [c["argv"][-3:] for c in _checks(calls)] == [["-d", str(proj), "MyProj"]]


def test_a_build_that_starts_during_the_check_is_never_read_as_ready(tmp_path, monkeypatch):
    check = {"rc": 1, "delay": 0.3}  # the check of the image being replaced: not current
    pool, proj, entry, _ = _built(tmp_path, monkeypatch, check)
    check["build_delay"] = 0.6

    async def race():
        resolving = asyncio.create_task(pool.resolve_for_session("alpha", project=str(proj)))
        await asyncio.sleep(0.05)
        building = asyncio.create_task(pool.build("alpha", str(proj)))
        with pytest.raises(HeapNotReady) as exc_info:
            await resolving
        return exc_info.value, await building

    exc, rebuilt = asyncio.run(race())
    assert "is still building" in str(exc) and exc.retry is Retry.AFTER_SECONDS, str(exc)
    assert rebuilt["status"] == "ready" and pool.get("alpha", str(proj)) is rebuilt
    assert entry["status"] == "ready"  # the replaced record was never marked


def test_a_build_that_ends_during_the_check_asks_for_a_retry(tmp_path, monkeypatch):
    check = {"rc": 1, "delay": 0.3}
    pool, proj, _, _ = _built(tmp_path, monkeypatch, check)
    check["build_delay"] = 0.05

    async def race():
        resolving = asyncio.create_task(pool.resolve_for_session("alpha", project=str(proj)))
        await asyncio.sleep(0.05)
        rebuilt = await pool.build("alpha", str(proj))
        with pytest.raises(HeapNotReady) as exc_info:
            await resolving
        return exc_info.value, rebuilt

    exc, rebuilt = asyncio.run(race())
    assert "was rebuilt while its check ran" in str(exc) and "nothing was started" in str(exc)
    assert exc.retry is Retry.AFTER_SECONDS
    assert rebuilt["status"] == "ready" and pool.get("alpha", str(proj)) is rebuilt


def test_a_heap_deleted_during_its_check_is_not_written_again(tmp_path, monkeypatch):
    check = {"rc": 1, "delay": 0.2}
    pool, proj, _, _ = _built(tmp_path, monkeypatch, check)

    async def race():
        resolving = asyncio.create_task(pool.resolve_for_session("alpha", project=str(proj)))
        await asyncio.sleep(0.05)
        assert pool.delete("alpha", str(proj))
        with pytest.raises(HeapNotFound) as exc_info:
            await resolving
        return exc_info.value

    assert "was deleted while its check ran" in str(asyncio.run(race()))
    assert pool.get("alpha", str(proj)) is None
    assert not pool._manifest_path("alpha", str(proj)).exists()


def test_checks_run_one_at_a_time(tmp_path, monkeypatch):
    """Each check is a JVM: two session starts on the same heap check one after the other."""
    pool, proj, _, calls = _built(tmp_path, monkeypatch, {"rc": 0, "delay": 0.2})

    async def two():
        started = asyncio.get_running_loop().time()
        await asyncio.gather(
            pool.resolve_for_session("alpha", project=str(proj)),
            pool.resolve_for_session("alpha", project=str(proj)),
        )
        return asyncio.get_running_loop().time() - started

    assert asyncio.run(two()) >= 0.38
    assert len(_checks(calls)) == 2


def test_a_stale_heap_answers_the_session_routes_before_any_start(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient  # noqa: PLC0415

    from server.app.api.v1.deps import get_heap_pool, get_session_manager  # noqa: PLC0415
    from server.app.main import app  # noqa: PLC0415

    monkeypatch.setattr(Heap, "ALLOWED_ROOTS", [str(tmp_path)])
    pool, proj, _, _ = _built(tmp_path, monkeypatch, {"rc": 1})
    started = []

    class _Manager:
        async def create_leased_session(self, *_a, **_k):
            started.append("create")

        async def acquire_session(self, *_a, **_k):
            started.append("acquire")

    app.dependency_overrides[get_session_manager] = _Manager
    app.dependency_overrides[get_heap_pool] = lambda: pool
    try:
        client = TestClient(app, raise_server_exceptions=False)
        body = {"task_group": "alpha", "project": str(proj)}
        answers = [
            client.post("/api/v1/sessions", json=body),
            client.post("/api/v1/sessions/acquire", json=body),
        ]
    finally:
        app.dependency_overrides.clear()
    for r in answers:
        out = r.json()
        assert r.status_code == 422 and out["error"] == "heap_not_ready", out
        assert out["state"] == "unchanged" and out["retry"] == "change_input", out
        assert "is stale" in out["detail"], out
    assert started == []


# The owner's decisions on isolation round 2's open items (2026-11-20), server side.
#
# R3 (item 3): "it is up to the caller whether to retry, so no automatic retry should be allowed".
# The memory answers (503 ``memory_pressure``, 503 ``pool_full``, 503 ``bigstep_time_cut``) say
# ``retry: unknown`` (a new word: the server cannot tell whether a retry helps; the caller decides
# from the facts) with no ``retry_after_s`` and no ``Retry-After``; the server's own memory re-reads
# before a refusal are gone.
#
# R2 (item 2 (b)): a big-step build that timed out was cut short (503 ``bigstep_time_cut``) only
# when its waits took more than max(1 s, 5 % of the timeout).


def test_r4_the_first_heap_check_runs_on_the_admission_threads():
    import threading  # noqa: PLC0415

    threads: list[str] = []
    client, started, app = _heap_client(
        lambda kind: threads.append(threading.current_thread().name)
    )
    try:
        _heap_post(client)
    finally:
        app.dependency_overrides.clear()
    assert threads and threads[0].startswith("ips-build-admit"), threads
    assert started == ["build"]


def test_r4_a_first_heap_check_that_does_not_finish_in_time_is_refused(monkeypatch):
    import time  # noqa: PLC0415

    from server.app.core.config import Heap  # noqa: PLC0415

    monkeypatch.setattr(type(Heap), "ADMISSION_WAIT_S", 0.2, raising=False)
    client, started, app = _heap_client(lambda kind: time.sleep(1.0))
    try:
        t0 = time.monotonic()
        r = _heap_post(client)
        took = time.monotonic() - t0
    finally:
        app.dependency_overrides.clear()
    body = r.json()
    assert r.status_code == 409 and body["error"] == "heap_busy", body
    assert body["state"] == "unchanged" and body["retry"] == "unknown", body
    assert "memory" in body["detail"] and "nothing was built" in body["detail"], body
    assert took < 0.8, took
    assert started == []
