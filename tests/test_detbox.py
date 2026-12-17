"""Quick tests of the parts that do not need a simulated machine."""

import json

import pytest

import detbox
import explore


def claim(kind="always", condition=True, hit=True, must_hit=True, message="m", display=None, **details):
    return {"t": 1, "k": "sdk", "s": "app", "d": {"antithesis_assert": {
        "assert_type": kind, "display_type": display or kind.title(), "condition": condition, "hit": hit,
        "must_hit": must_hit, "message": message, "id": message, "details": details}}}


def ended(code, kind="ended", **more):
    return {"t": 1, "k": kind, "s": "app", "code": code, **more}


# --- Judging ---

@pytest.mark.parametrize("event, fails", [
    (claim(condition=True), False),
    (claim(condition=False), True),
    (claim(condition=False, hit=False), False),  # Only says that the assertion exists.
    (claim("sometimes", False), False),
    (claim("reachability", True), False),
    (claim("reachability", False), True),  # Something unreachable was reached.
    (ended(0), False), (ended(137), False), (ended(143), False), (ended(1), True), (ended(139), True),
    (ended(0, "exit", c="x", n=1, killed=False), False),
    (ended(4, "exit", c="x", n=1, killed=False), True),
    (ended(137, "exit", c="x", n=1, killed=True), False),
    ({"t": 1, "k": "stuck", "s": "app", "c": "x", "n": 1, "limit": 300}, True),
    ({"t": 1, "k": "sdk", "s": "app", "d": "not an object"}, False),
    ({"t": 1, "k": "sdk", "s": "app", "d": {"my_event": {}}}, False),
])
def test_what_counts_as_a_failure(event, fails):
    assert bool(explore.judge([event])[0]) == fails


def test_assertions_are_counted_by_message():
    events = [claim(hit=False), claim(), claim(), claim(condition=False, why="bad"), claim(message="other")]
    failures, counts = explore.judge(events)
    assert failures == [("m", '{"why": "bad"}')]
    assert (counts["m"]["true"], counts["m"]["false"], counts["other"]["true"]) == (2, 1, 1)
    total = {}
    explore.merge(total, counts)
    explore.merge(total, counts)
    assert (total["m"]["true"], total["m"]["false"], counts["m"]["true"]) == (4, 2, 2)


def test_expected_assertions_that_never_happened_are_listed():
    events = [claim("sometimes", False, message="tried, never true", display="Sometimes"),
              claim("sometimes", True, message="seen", display="Sometimes"),
              claim("sometimes", False, hit=False, message="never tried", display="Sometimes"),
              claim(hit=False, message="never checked", display="Always"),
              claim(message="checked", display="Always"),
              claim("reachability", False, hit=False, must_hit=False, message="forbidden", display="Unreachable")]
    assert explore.unmet(explore.judge(events)[1]) == ["never checked", "never tried", "tried, never true"]


# --- Reading the machine's output ---

def test_kernel_messages_are_kept_and_agent_errors_are_not_blamed_on_the_software():
    events = explore.read_events('{"t": 2, "k": "log", "s": "a", "m": "hi"}\n\nOops: kernel trouble\n17\n')
    assert [(e["k"], e["t"]) for e in events] == [("log", 2), ("machine", 2), ("machine", 2)]
    with pytest.raises(explore.MachineError, match="agent bug"):
        explore.read_events('{"t": 2, "k": "broken", "m": "agent bug"}')


def test_numbers_do_not_make_a_message_new():
    def log(text):
        return explore.features([{"t": 1, "k": "log", "s": "a", "m": text}])
    assert log("took 12 ms, id 0xff") == log("took 950 ms, id 0x1b")
    assert log("took 12 ms") != log("failed after 12 ms")


def test_every_kind_of_event_can_be_shown():
    events = [claim(), claim("reachability", False), claim(hit=False), ended(3), ended(0, "exit", c="x", n=2, killed=True),
              *({"t": 1, "k": k, "s": "a", "c": "c", "n": 1, "m": "text", "limit": 3, "seed": "t1", "tests": [], "ok": True,
                 "d": {"e": 1}} for k in ("log", "fault", "heal", "machine", "start", "stuck", "step", "boot", "ready",
                                          "done", "sdk"))]
    text = explore.timeline(["\n".join(map(json.dumps, events))])
    assert "FAILED: m = False" in text and "CONTAINER ENDED, exit code 3" in text and "app#2" in text
    assert len(text.splitlines()) == 12


# --- Reading compose files ---

IMAGE = {"Entrypoint": ["/start"], "Cmd": ["serve"], "Env": ["A=1", "B=x=y"], "WorkingDir": "/w", "User": "web"}


def read(service, image=IMAGE):
    return detbox.read_services({"services": {"app": service}}, {"app": image})[0]


def test_image_settings_are_used_unless_the_compose_file_changes_them():
    assert read({}) == {"name": "app", "hostname": "app", "argv": ["/start", "serve"], "env": {"A": "1", "B": "x=y"},
                        "cwd": "/w", "user": "web"}
    changed = read({"command": ["other"], "environment": {"A": 2, "C": None}, "user": "0", "hostname": "h"})
    assert changed["argv"] == ["/start", "other"] and changed["env"] == {"A": "2", "B": "x=y"}
    assert (changed["user"], changed["hostname"]) == ("0", "h")
    assert read({"entrypoint": ["/new"]})["argv"] == ["/new"]  # As Docker does, this drops the image's command.


@pytest.mark.parametrize("service, message", [
    ({"volumes": [{"type": "bind", "source": "/x", "target": "/y"}]}, "cannot be mounted"),
    ({"secrets": ["s"]}, "not supported"),
    ({"entrypoint": []}, "no command"),
])
def test_what_cannot_work_is_refused(service, message):
    with pytest.raises(detbox.Problem, match=message):
        read(service)


def test_shared_volumes_are_refused_but_private_ones_are_fine():
    volume = {"volumes": [{"type": "volume", "source": "data", "target": "/data"}]}
    read(volume)
    with pytest.raises(detbox.Problem, match="shared"):
        detbox.read_services({"services": {"a": volume, "b": volume}}, {"a": IMAGE, "b": IMAGE})


def test_memory_always_fits_the_files():
    assert detbox.memory_needed(50, None) == 1024
    assert detbox.memory_needed(900, None) >= 2 * 900
    assert detbox.memory_needed(50, 600) == 600
    with pytest.raises(detbox.Problem, match="at least 2100"):
        detbox.memory_needed(900, 1024)


def test_bad_arguments_stop_before_docker(tmp_path, capsys):
    assert detbox.main(["run", str(tmp_path / "missing.yaml")]) == 2
    assert detbox.main(["run", "x.yaml", "--faults", "fire"]) == 2
    assert detbox.main(["replay", str(tmp_path), "1"]) == 2
    errors = capsys.readouterr().err
    assert "does not exist" in errors and "Unknown faults: fire" in errors and "has no report" in errors
