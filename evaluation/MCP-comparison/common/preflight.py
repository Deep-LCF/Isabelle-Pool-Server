"""The check of the arbiter server before a run's first attempt (owner, 2026-11-21, decision 9:
the reviewer's 9d; EVAL-D9-1).

Each probe is sent once, never again (decision 3: no automatic retry). The run refuses to start
(``PreflightRefused``, exit status 3, no run folder, no model call) when:

1. ``GET /`` gives no IPS answer with ``ml_mode``: no server at the URL, a wrong path, another
   service, or a server older than the caller contract (``main`` at c723e06 has no
   ``ml_mode``); or ``GET /api/v1/memory`` gives no ``admission`` facts: an IPS server older
   than the memory facts (round 4) is a wrong setup (owner, 2026-11-23, Q6 (ii) (a));
2. the contract probe fails: a known-bad theory (``lemma "False" by simp``) must answer
   unsolved by ``retry: change_input``, and a known-good one (``lemma "True" by simp``, imports
   Main) must answer solved. The probes use the run's own ``ARBITER_BUILD_TIMEOUT_S``, so a
   budget above the server's ``ISABELLE_REQUEST_TIMEOUT_CAP`` is refused here (its 422 names
   ``body.timeout``);
3. a header does not build: one probe for each distinct problem header (its imports, sent with
   the arbiter's ``field``) must answer solved. This catches a parent session the server lacks
   and imports from two sessions (EVAL-D9-1: such a problem otherwise scores "unsolved" in every
   system), and it builds a missing parent heap before any agent's clock runs (EVAL2-9).

On macOS (the owner's Mac) a header probe is sent only when every session it needs is in
``LIGHT_HOST_SESSIONS``; the others are skipped and said so (never HOL-Analysis on the Mac),
and the first arbiter call for such a problem builds its heap as before."""
from __future__ import annotations

import platform
from typing import Any

from . import arbiter, rundir
from .arbiter import ArbiterStop, PreflightRefused

BAD_NAME = "IPS_Preflight_Bad"
GOOD_NAME = "IPS_Preflight_Good"
HEADER_NAME = "IPS_Preflight_Header_{n}"
#: The sessions a header probe may build on macOS: their heaps exist on the owner's Mac.
LIGHT_HOST_SESSIONS = frozenset({"HOL", "HOL-Library"})


def light_host() -> bool:
    """True on macOS: header probes then build only ``LIGHT_HOST_SESSIONS``."""
    return platform.system() == "Darwin"


def probe_text(name: str, imports: list[str], statement: str) -> str:
    quoted = " ".join(f'"{imp}"' for imp in imports)
    return (f"theory {name}\n  imports {quoted}\nbegin\n\n"
            f"lemma {name.lower()}_probe: {statement}\n  by simp\n\nend\n")


def header_targets(problems: list[Any]) -> list[dict[str, Any]]:
    """One target per distinct header: its imports, the arbiter's field, the sessions it needs,
    and the problems that share it."""
    seen: dict[tuple[str, ...], dict[str, Any]] = {}
    for p in problems:
        key = tuple(p.imports)
        if key not in seen:
            field, deps = arbiter.build_target(list(p.imports))
            seen[key] = {"imports": list(p.imports), "field": field,
                         "sessions": sorted({field, *deps}), "problems": []}
        seen[key]["problems"].append(p.name)
    return list(seen.values())


async def _probe(gym_url: str, name: str, text: str, field: str) -> dict[str, Any]:
    """One probe: its verdict as the arbiter reads it. An answer that proves the setup wrong
    (``ArbiterStop``) and no answer at all refuse the run."""
    try:
        status, data = await arbiter.submit(gym_url, name, text, field)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        raise PreflightRefused(f"the probe {name} got no answer from {gym_url} "
                               f"({type(exc).__name__}: {exc}); is the server up?") from None
    try:
        verdict = arbiter.verdict_of(status, data)
    except ArbiterStop as stop:
        raise PreflightRefused(f"the probe {name}: {stop}") from None
    word = "solved" if verdict["solved"] else ("no verdict" if verdict["no_verdict"] else "unsolved")
    return {"name": name, "field": field, "http": status, "outcome": word,
            "retry": verdict.get("retry"), "error": verdict.get("error")}


async def read_memory_facts(gym_url: str, timeout_s: float = 30.0) -> dict[str, Any]:
    """The arbiter server's ``GET /api/v1/memory``, once: it must carry ``admission`` (owner,
    2026-11-23, Q6 (ii) (a)); the facts kept for the manifest, or ``PreflightRefused``."""
    try:
        async with arbiter.PoolAsyncClient(base_url=gym_url, timeout=timeout_s) as client:
            body = await client.memory_status()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        raise PreflightRefused(
            f"GET /api/v1/memory on {gym_url} failed ({type(exc).__name__}: {str(exc)[:200]}): "
            f"the server gives no memory facts. Check arbiter.gym_url.") from None
    if not isinstance(body, dict) or not isinstance(body.get("admission"), dict):
        raise PreflightRefused(
            f"GET /api/v1/memory on {gym_url} has no admission facts: the server is older than "
            f"the memory facts (round 4), a wrong setup (owner, 2026-11-23, Q6 (ii) (a)). Point "
            f"arbiter.gym_url at a current server.")
    return {"state": body.get("state"), "enforced": body["admission"].get("enforced")}


def _no_verdict(probe: dict[str, Any]) -> PreflightRefused:
    return PreflightRefused(
        f"the probe {probe['name']} got no verdict (HTTP {probe['http']}, retry "
        f"{probe['retry']}: {str(probe['error'])[:300]}): the server is busy or short of memory "
        f"now; nothing was retried. Start the run again later.")


async def run_preflight(gym_url: str, problems: list[Any], *,
                        light: bool | None = None) -> dict[str, Any]:
    """The checks (module docstring), in order; the facts for the run's manifest, or
    ``PreflightRefused``."""
    light = light_host() if light is None else light
    server = await rundir.read_server_facts(gym_url)
    if not server["ok"]:
        raise PreflightRefused(
            f"GET / on the arbiter server {gym_url} failed ({server['error']}): no server there, "
            f"a wrong path, or another service. Check arbiter.gym_url.")
    if "ml_mode" not in server["root"]:
        raise PreflightRefused(
            f"GET / on {gym_url} has no ml_mode: the server predates the caller contract "
            f"(main at c723e06 is one), so its failures cannot be scored. Point arbiter.gym_url "
            f"at a server with the caller contract.")
    memory = await read_memory_facts(gym_url)
    probes: list[dict[str, Any]] = []
    bad = await _probe(gym_url, BAD_NAME, probe_text(BAD_NAME, ["Main"], '"False"'), "HOL")
    probes.append(bad)
    if bad["outcome"] == "no verdict":
        raise _no_verdict(bad)
    if bad["outcome"] != "unsolved" or bad["retry"] != "change_input":
        raise PreflightRefused(
            f"the contract probe {BAD_NAME} (lemma \"False\" by simp) was {bad['outcome']} "
            f"(retry {bad['retry']}): this server's verdicts cannot be trusted for scoring.")
    good = await _probe(gym_url, GOOD_NAME, probe_text(GOOD_NAME, ["Main"], '"True"'), "HOL")
    probes.append(good)
    if good["outcome"] == "no verdict":
        raise _no_verdict(good)
    if good["outcome"] != "solved":
        raise PreflightRefused(
            f"the contract probe {GOOD_NAME} (lemma \"True\" by simp) was {good['outcome']}: "
            f"{str(good['error'])[:300]}")
    skipped: list[dict[str, Any]] = []
    for n, target in enumerate(header_targets(problems)):
        heavy = sorted(set(target["sessions"]) - LIGHT_HOST_SESSIONS)
        if light and heavy:
            skipped.append({**target, "reason": f"macOS: no probe build of {', '.join(heavy)}"})
            print(f"preflight: header probe of {', '.join(target['problems'])} skipped "
                  f"(macOS: never builds {', '.join(heavy)}); its first arbiter call builds it")
            continue
        name = HEADER_NAME.format(n=n)
        probe = await _probe(gym_url, name, probe_text(name, target["imports"], '"True"'),
                             target["field"])
        probes.append({**probe, "imports": target["imports"], "problems": target["problems"]})
        if probe["outcome"] == "no verdict":
            raise _no_verdict(probe)
        if probe["outcome"] != "solved":
            raise PreflightRefused(
                f"the header of {', '.join(target['problems'])} (imports "
                f"{' '.join(target['imports'])}, field {target['field']}) does not build on the "
                f"arbiter server: {str(probe['error'])[:300]} (retry {probe['retry']}). A "
                f"missing parent session, imports from two sessions (the arbiter sends one), or "
                f"a parent heap that takes longer than ARBITER_BUILD_TIMEOUT_S to build "
                f"(prebuild it). Every attempt of these problems would score unsolved.")
    return {"server": server, "memory": memory, "probes": probes, "skipped": skipped,
            "light_host": light}
