"""Live: a session starts through Isabelle's own session start, called directly
(``Server_Commands.Session_Start.command``; Scala ``prover/prover_sessions.scala``): no
``isabelle server`` is started for it, so ``$ISABELLE_HOME_USER/servers.db`` gains no row and
the gateway JVM listens on no server port. Light: the main server, one session.
"""

from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path
from typing import List, Set, Tuple

import psutil

from server.app.core import isabelle_env

from .support import Api


def _servers_db() -> Path:
    home_user = subprocess.run(
        [isabelle_env.isabelle_executable(), "getenv", "-b", "ISABELLE_HOME_USER"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()
    return Path(home_user) / "servers.db"


def _rows(db: Path) -> Set[Tuple[str, int]]:
    """The (name, port) rows of Isabelle's server table (Pure/Tools/server.scala)."""
    if not db.exists():
        return set()
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
        tables = [r[0] for r in con.execute("select name from sqlite_master where type='table'")]
        return {(str(r[0]), int(r[1])) for t in tables for r in con.execute(f"select * from {t}")}


def _gateway_jvms() -> List[psutil.Process]:
    return [
        p
        for p in psutil.process_iter(["name", "cmdline"])
        if p.info["name"] == "java"
        and any("repl_backend_gateway.scala" in a for a in (p.info["cmdline"] or []))
    ]


def _listening(jvms: List[psutil.Process]) -> Set[int]:
    return {
        c.laddr.port
        for jvm in jvms
        for c in jvm.net_connections(kind="inet")
        if c.status == psutil.CONN_LISTEN
    }


def test_a_session_start_registers_no_isabelle_server(api: Api) -> None:
    db = _servers_db()
    jvms = _gateway_jvms()
    assert len(jvms) == 1, [p.pid for p in jvms]  # the main server's gateway alone
    before = _rows(db)
    with api.session(["Main"]) as s:
        s.enter("Start_Probe")
        assert s.command('lemma "True" by simp')["success"]
        rows = _rows(db)
        ports = _listening(jvms)
    assert rows == before, f"a session start added servers.db rows: {sorted(rows - before)}"
    assert not ports & {port for _, port in rows}, (sorted(ports), sorted(rows))
