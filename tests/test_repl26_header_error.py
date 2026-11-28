"""REPL-26: a report that ends with no commands carries the header's error, and the route
answers success=false with it (not probe_failed: there is no probe_error)."""

from tests.test_memory_api import LEASE, SID, _Manager, _session, api  # noqa: F401  (fixture)


def test_a_command_less_report_with_an_error_fails_with_that_error(api):  # noqa: F811
    s = _session()
    s.canned_chunk = {"report": {"timed_out": False, "success": False, "commands": [],
                                 "error": "Bad theory name \"Wrong_Name\" for file …"},
                      "execution_time": 0.1}
    body = api(_Manager(s)).post(f"/api/v1/sessions/{SID}/verify_chunk",
                                 json={"chunk": "theory Wrong_Name imports Main begin"},
                                 headers=LEASE).json()
    assert body["success"] is False and "Wrong_Name" in body["error"]
    assert body["error_kind"] != "probe_failed"
