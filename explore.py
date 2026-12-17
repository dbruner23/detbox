"""Runs inside the detbox container: starts simulated machines, searches for failures and reports them."""

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

WORK = Path("/work")
NORMAL_EXITS = {0, 137, 143}  # Finished, killed, or asked to stop.
STEP_LIMIT = 180  # Most real seconds one step may take.
KEEP = 40  # Most saved snapshots. Each is about the size of the memory in use.
DEEPEST = 30
BOOT_SEED = "b00000000"


class MachineError(Exception):
    """The simulated machine itself failed, which says nothing about the software being tested."""


# --- Machines ---

class Machine:
    """One QEMU process. Nothing in it depends on the real clock, real randomness or the processor's real timing."""

    def __init__(self, out: Path, seed: str, snapshot: Path | None = None):
        settings = json.loads((out / "machine.json").read_text())
        self.folder = Path(tempfile.mkdtemp(dir=WORK))
        self.output = self.folder / "serial"
        control = self.folder / "qmp"
        command = [
            "qemu-system-x86_64", "-M", "pc,hpet=off", "-nodefaults", "-no-user-config", "-display", "none",
            "-m", str(settings["memory"]), "-smp", "1", "-cpu", "Nehalem",  # No random number instructions.
            # Time is the number of instructions run: 2 ns each. Waiting is free, because time jumps ahead.
            "-accel", "tcg,thread=single,tb-size=256", "-icount", "shift=1,sleep=off,align=off",
            "-rtc", "base=2026-01-01T00:00:00,clock=vm", "-seed", "1",
            "-kernel", "/machine/vmlinuz", "-initrd", str(WORK / "initrd"),
            "-append", "console=ttyS0 quiet loglevel=1 nokaslr rdinit=/init random.trust_cpu=off tsc=reliable "
                       "panic=-1 nowatchdog mitigations=off",
            "-fw_cfg", f"name=opt/detbox/seed,string={seed}",
            "-device", "pvpanic", "-action", "panic=pause", "-no-reboot",
            "-serial", f"file:{self.output}", "-qmp", f"unix:{control},server=on,wait=off",
        ]
        if snapshot:
            command += ["-incoming", f"file:{snapshot}"]
        self.errors = open(self.folder / "errors", "w")
        self.process = subprocess.Popen(command, stdout=self.errors, stderr=self.errors)
        self.deadline = time.monotonic() + STEP_LIMIT
        self.socket = socket.socket(socket.AF_UNIX)
        try:
            while self.socket.connect_ex(str(control)):
                self.check_alive()
            self.file = self.socket.makefile("rw")
            self.file.readline()
            self.ask("qmp_capabilities")
            if snapshot:
                self.wait_for_copy()
                self.ask("cont")
        except BaseException:
            self.close()
            raise

    def check_alive(self):
        if self.process.poll() is not None:
            text = (self.folder / "errors").read_text()[-500:] + self.raw()[-1500:]
            raise MachineError(f"the machine stopped: {text}")
        if time.monotonic() > self.deadline:
            raise MachineError(f"no result after {STEP_LIMIT} real seconds: {self.raw()[-500:]}")
        time.sleep(0.005)

    def ask(self, name, **arguments):
        try:
            self.file.write(json.dumps({"execute": name, "arguments": arguments}) + "\n")
            self.file.flush()
            while line := self.file.readline():
                answer = json.loads(line)
                if "return" in answer:
                    return answer["return"]
                if "error" in answer:
                    raise MachineError(f"{name}: {answer['error']['desc']}")
        except OSError:
            pass  # The machine went away. The next lines say why.
        self.process.wait(10)
        self.check_alive()

    def wait_for_copy(self):
        while (status := self.ask("query-migrate").get("status")) != "completed":
            if status == "failed":
                raise MachineError(f"snapshot: {self.ask('query-migrate')}")
            self.check_alive()

    def run(self) -> str:
        """Run until the machine pauses itself, and return what it reported."""
        while self.ask("query-status")["status"] != "guest-panicked":
            self.check_alive()
        return self.raw()

    def raw(self) -> str:
        return self.output.read_text(errors="replace") if self.output.exists() else ""

    def save(self, path: Path):
        self.ask("migrate-set-parameters", **{"max-bandwidth": 2**35})
        self.ask("migrate", uri=f"file:{path}")
        self.wait_for_copy()

    def close(self):
        self.process.kill()
        self.process.wait()
        self.socket.close()
        self.errors.close()
        shutil.rmtree(self.folder, ignore_errors=True)


def read_events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
            event["k"]
        except (ValueError, TypeError, KeyError):
            if not line.strip():
                continue
            event = {"t": events[-1]["t"] if events else 0, "k": "machine", "m": line}
        if event["k"] == "broken":
            raise MachineError(event["m"])
        events.append(event)
    return events


def run_step(out: Path, seed: str, start: Path | None, save: Path | None) -> str:
    """Start from a snapshot (or from power-on), run one step, and save the result."""
    machine = Machine(out, seed, start)
    try:
        text = machine.run()
        if save:
            machine.save(save)
        return text
    finally:
        machine.close()


# --- Judging what happened ---

def assertion(event: dict) -> dict | None:
    report = event["d"].get("antithesis_assert") if event["k"] == "sdk" and isinstance(event["d"], dict) else None
    return report if isinstance(report, dict) else None


def judge(events: list[dict]) -> tuple[list[tuple[str, str]], dict[str, dict]]:
    """Return the failures in these events, and how often each assertion was true and false."""
    failures, properties = [], {}
    for event in events:
        kind, report = event["k"], assertion(event)
        if report:
            name = report.get("message") or report.get("id") or "unnamed"
            entry = properties.setdefault(
                name, {"type": report.get("display_type") or report.get("assert_type"), "must_hit": False,
                       "true": 0, "false": 0})
            entry["must_hit"] |= bool(report.get("must_hit"))
            if report.get("hit"):
                entry["true" if report.get("condition") else "false"] += 1
                if not report.get("condition") and report.get("assert_type") in ("always", "reachability"):
                    failures.append((name, json.dumps(report.get("details") or {})))
        elif kind == "ended" and event["code"] not in NORMAL_EXITS:
            failures.append((f"{event['s']} should not crash", f"exit code {event['code']}"))
        elif kind == "exit" and event["code"] not in NORMAL_EXITS and not event["killed"]:
            failures.append((f"{event['c']} should succeed", f"exit code {event['code']}"))
        elif kind == "stuck":
            failures.append((f"{event['c']} should finish", f"still running after {event['limit']} seconds"))
    return failures, properties


def features(events: list[dict]) -> set[str]:
    """What is notable about this step. Steps that show something new are explored further."""
    found = set()
    for event in events:
        kind, report = event["k"], assertion(event)
        if report:
            if report.get("hit"):
                found.add(f"assert {report.get('message')} {report.get('condition')}")
        elif kind == "sdk":
            found.add(f"event {sorted(event['d']) if isinstance(event['d'], dict) else ''}")
        elif kind == "log":
            found.add(f"log {event['s']} " + re.sub(r"0x[0-9a-f]+|[0-9a-f]{8,}|\d+", "#", event["m"])[:120])
        elif kind in ("exit", "ended"):
            found.add(f"{kind} {event.get('c', event['s'])} {event['code']}")
    return found


def describe(event: dict) -> str | None:
    """One readable line for an event, or nothing if it is not worth showing."""
    kind, who, report = event["k"], event.get("s", ""), assertion(event)
    if "n" in event:
        who += f"#{event['n']}"
    if report:
        if not report.get("hit"):
            return None
        bad = not report.get("condition") and report.get("assert_type") != "sometimes"
        text = (f"{'FAILED' if bad else 'checked'}: {report.get('message')} = {report.get('condition')} "
                f"{json.dumps(report.get('details') or {})}")
    elif kind == "sdk":
        text = f"event: {json.dumps(event['d'])}"
    elif kind == "log":
        text = event["m"]
    elif kind == "fault":
        text = f"!! {event['m']}"
    elif kind == "heal":
        text = f"ok {event['m']}"
    elif kind == "machine":
        text = f"kernel: {event['m']}"
    elif kind == "start":
        text = f"started {event['c']}"
    elif kind == "exit":
        text = f"finished {event['c']}, " + ("stopped" if event["killed"] else f"exit code {event['code']}")
    elif kind == "ended":
        text = f"CONTAINER ENDED, exit code {event['code']}"
    elif kind == "stuck":
        text = f"STUCK: {event['c']} still running after {event['limit']} seconds"
    elif kind == "step":
        text = f"---- step {event['seed']} ----"
    else:
        return None
    return f"{event['t']:9.3f}  {who:<12} {text}"


def timeline(texts: list[str]) -> str:
    lines = [describe(event) for text in texts for event in read_events(text)]
    return "\n".join(line for line in lines if line) + "\n"


# --- Exploring ---

class Node:
    """A saved moment. Its path of seeds from power-on is all that is needed to get back to it."""

    def __init__(self, path: list[str], texts: list[str], snapshot: Path, novelty: int):
        self.path, self.texts, self.snapshot, self.novelty = path, texts, snapshot, novelty
        self.tried = self.users = 0

    def weight(self) -> float:
        return (1 + self.novelty) / (1 + self.tried) ** 1.5


class Search:
    def __init__(self, out: Path, root: Node, kinds: set[str], rng: random.Random):
        self.out, self.kinds, self.rng = out, kinds, rng
        self.nodes, self.known = [root], set()
        self.lock = threading.Lock()
        self.properties: dict[str, dict] = {}
        self.bugs: dict[str, dict] = {}
        self.errors: list[str] = []
        self.steps = self.saved = 0
        self.virtual = 0.0

    def choose(self) -> tuple[Node, str, Path]:
        """Pick a moment to branch from, and what to do next."""
        with self.lock:
            node = self.rng.choices(self.nodes, [n.weight() for n in self.nodes])[0]
            node.tried += 1
            node.users += 1
            self.saved += 1
            draw, mode = self.rng.random(), "t"
            if len(node.path) > 1:  # Let some commands start before the final checks.
                if draw < 0.15 and "eventually" in self.kinds:
                    mode = "e"
                elif draw > 0.93 and "finally" in self.kinds:
                    mode = "f"
            return node, f"{mode}{self.rng.getrandbits(32):08x}", WORK / f"{self.saved}.snap"

    def record(self, node: Node, seed: str, text: str, snapshot: Path):
        events = read_events(text)
        failures, properties = judge(events)
        found = features(events)
        path, texts = [*node.path, seed], [*node.texts, text]
        with self.lock:
            self.steps += 1
            self.virtual += events[-1]["t"] - events[0]["t"]
            new = found - self.known
            self.known |= found
            merge(self.properties, properties)
            for name, detail in dict(reversed(failures)).items():  # The first of each, once per step.
                if name not in self.bugs:
                    self.bugs[name] = {"count": 0, "path": None}
                    print(f"  found: {name} {detail}", flush=True)
                bug = self.bugs[name]
                bug["count"] += 1
                if bug["path"] is None or len(path) < len(bug["path"]):
                    bug.update(path=path, detail=detail, texts=texts)
            # After a failure the rest is not interesting, and after a final check the machine is not normal.
            if seed[0] == "t" and not failures and len(path) < DEEPEST and (new or self.rng.random() < 0.5):
                self.nodes.append(Node(path, texts, snapshot, len(new)))
            else:
                snapshot.unlink(missing_ok=True)
            while len(self.nodes) > KEEP and (idle := [n for n in self.nodes[1:] if not n.users]):
                worst = min(idle, key=Node.weight)
                self.nodes.remove(worst)
                worst.snapshot.unlink()

    def work(self, deadline: float):
        while time.monotonic() < deadline:
            node, seed, snapshot = self.choose()
            try:
                text = run_step(self.out, seed, node.snapshot, snapshot if seed[0] == "t" else None)
                self.record(node, seed, text, snapshot)
            except MachineError as error:
                snapshot.unlink(missing_ok=True)
                with self.lock:
                    self.errors.append(f"{'-'.join([*node.path, seed])}: {error}"[:3000])
            finally:
                with self.lock:
                    node.users -= 1


def merge(total: dict[str, dict], more: dict[str, dict]) -> None:
    for name, entry in more.items():
        known = total.setdefault(name, {**entry, "true": 0, "false": 0})
        known["must_hit"] |= entry["must_hit"]
        for side in ("true", "false"):
            known[side] += entry[side]


def follow(out: Path, path: list[str], keep: list[Path] | None = None) -> list[str]:
    """Run a path again from power-on, and return what each step reported. `keep` collects the moments between."""
    texts, start = [], None
    for number, seed in enumerate(path):
        save = WORK / f"follow-{threading.get_ident()}-{number}.snap" if number < len(path) - 1 else None
        texts.append(run_step(out, seed, start, save))
        if start and keep is None:
            start.unlink()
        elif start:
            keep.append(start)
        start = save
    return texts


def fingerprint(texts: list[str]) -> str:
    return hashlib.sha256("\0".join(texts).encode()).hexdigest()


# --- Reports ---

def unmet(properties: dict[str, dict]) -> list[str]:
    """Assertions that had to happen and never did."""
    return sorted(n for n, p in properties.items() if p["must_hit"]
                  and not (p["true"] or (p["type"] == "Always" and p["false"])))


def write_report(out: Path, search: Search, wall: float) -> str:
    lines = ["# detbox report", "",
             f"Ran {search.steps} steps: {search.virtual / 60:.0f} simulated minutes in {wall / 60:.1f} real minutes.",
             ""]
    saved = []
    ranked = sorted(search.bugs.items(), key=lambda item: (len(item[1]["path"]), item[0]))
    if ranked:
        lines += ["## Failures", "", "| # | What failed | Steps it happened in | Repeats exactly | Detail |",
                  "|--:|---|--:|---|---|"]
    for number, (name, bug) in enumerate(ranked, 1):
        (out / f"failure-{number}.txt").write_text(timeline(bug["texts"]))
        detail = bug["detail"].replace("|", "\\|")[:200]
        lines.append(f"| {number} | {name} | {bug['count']} | {'yes' if bug['repeats'] else 'NO'} | {detail} |")
        saved.append({"name": name, "path": bug["path"], "fingerprint": fingerprint(bug["texts"])})
    if ranked:
        lines += ["", "Each failure-<number>.txt shows everything that happened, in order."]
    else:
        lines.append("No failures found. That does not prove there are none.")
    if search.properties:
        lines += ["", "## Assertions", "", "| Assertion | Type | True | False |", "|---|---|--:|--:|"]
        lines += [f"| {n} | {p['type']} | {p['true']} | {p['false']} |" for n, p in sorted(search.properties.items())]
    if never := unmet(search.properties):
        lines += ["", "These were expected but never happened, so the test may be missing something:", "",
                  *(f"- {name}" for name in never)]
    if search.errors:
        (out / "machine-errors.txt").write_text("\n\n".join(search.errors))
        lines += ["", f"{len(search.errors)} more steps could not be judged, because the machine itself failed. "
                      "See machine-errors.txt."]
    (out / "report.json").write_text(json.dumps({"bugs": saved, "steps": search.steps}, indent=2))
    text = "\n".join(lines) + "\n"
    (out / "report.md").write_text(text)
    return text


# --- Commands ---

def build(out: Path):
    """Pack the containers' files and settings into an image that the machine loads into memory."""
    root = Path("/build")
    for tar in sorted((out / "images").glob("*.tar")):
        folder = root / "images" / tar.stem
        folder.mkdir(parents=True)
        subprocess.run(["tar", "-xf", tar, "-C", folder, "--numeric-owner", "--exclude=dev/*"], check=True)
        tar.unlink()
    (out / "images").rmdir()
    shutil.copy(out / "machine.json", root / "detbox.json")
    with open(out / "target.img", "wb") as target:
        subprocess.run("find . | LC_ALL=C sort | cpio --reproducible -o -H newc 2>/dev/null | zstd -q -3 -T0",
                       shell=True, cwd=root, stdout=target, check=True)


def load(out: Path):
    """Copy the machine's files to fast storage inside this container."""
    WORK.mkdir(exist_ok=True)
    with open(WORK / "initrd", "wb") as target:
        target.write(Path("/machine/base.img").read_bytes())
        target.write((out / "target.img").read_bytes())


def command_run(args) -> int:
    out, started = args.out, time.monotonic()
    build(out)
    load(out)
    print("Starting the system...", flush=True)
    snapshot = WORK / "root.snap"
    text = run_step(out, BOOT_SEED, None, snapshot)
    events = read_events(text)
    facts = {e["k"]: e for e in events if e["k"] in ("boot", "ready")}
    if not facts["ready"]["ok"]:
        raise MachineError(timeline([text])[-4000:] + "\nThe system never reported that it was ready. A container must "
                           'write {"antithesis_setup": {"status": "complete"}} to $ANTITHESIS_OUTPUT_DIR/sdk.jsonl.')
    kinds = {kind for _, kind in facts["boot"]["tests"]}
    if not kinds & {"parallel_driver", "serial_driver", "singleton_driver", "anytime"}:
        raise MachineError("No test commands found in /opt/antithesis/test/v1/<name>/.")
    print(f"Ready after {time.monotonic() - started:.0f}s. Checking that runs repeat exactly...", flush=True)
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: follow(out, [BOOT_SEED, "t00000001", "t00000002"]), range(2))
    if fingerprint(first) != fingerprint(second):
        (out / "differs-1.txt").write_text(timeline(first))
        (out / "differs-2.txt").write_text(timeline(second))
        raise MachineError("Two runs with the same seeds differed, so failures could not be repeated. "
                           "Compare differs-1.txt and differs-2.txt.")

    search = Search(out, Node([BOOT_SEED], [text], snapshot, 1), kinds, random.Random(args.seed))
    merge(search.properties, judge(events)[1])
    print(f"Exploring for {args.seconds}s with {args.workers} machines at a time...", flush=True)
    start = time.monotonic()
    with ThreadPoolExecutor(args.workers) as pool:
        for job in [pool.submit(search.work, start + args.seconds) for _ in range(args.workers)]:
            job.result()
        wall = time.monotonic() - start
        for node in search.nodes:
            node.snapshot.unlink()
        for bug, texts in zip(search.bugs.values(),
                              pool.map(lambda bug: follow(out, bug["path"]), search.bugs.values())):
            bug["repeats"] = fingerprint(texts) == fingerprint(bug["texts"])
    print("\n" + write_report(out, search, wall))
    return 1 if search.bugs else 0


def fails(out: Path, start: Path, future: list[str], name: str) -> bool:
    """Try one possible future from a saved moment, and say whether the same failure happens."""
    with tempfile.TemporaryDirectory(dir=WORK) as folder:
        for number, seed in enumerate(future):
            save = Path(folder) / str(number)
            text = run_step(out, seed, start, save)
            if name in dict(judge(read_events(text))[0]):
                return True
            if number:
                start.unlink()
            start = save
    return False


def command_replay(args) -> int:
    """Run a failure again, and show when it became likely."""
    out = args.out
    bugs = json.loads((out / "report.json").read_text())["bugs"]
    if not 1 <= args.number <= len(bugs):
        raise MachineError(f"There is no failure {args.number}. This run has {len(bugs)}.")
    bug = bugs[args.number - 1]
    load(out)
    moments: list[Path] = []
    texts = follow(out, bug["path"], moments)
    print(timeline(texts))
    same = fingerprint(texts) == bug["fingerprint"]
    print(f"Repeated exactly: {'yes' if same else 'NO. The detbox image may have changed since this run.'}")
    if args.odds:
        print(f"\nHow likely was \"{bug['name']}\"? {args.odds} different futures from each moment:")
        rng, steps = random.Random(1), bug["path"][1:]
        with ThreadPoolExecutor(args.workers) as pool:
            for number, moment in enumerate(moments):
                futures = [[f"{seed[0]}{rng.getrandbits(32):08x}" for seed in steps[number:]] for _ in range(args.odds)]
                failed = sum(pool.map(lambda future: fails(out, moment, future, bug["name"]), futures))
                where = f"after step {number}" if number else "at the start"
                print(f"  {where:<14}{failed:>3} of {args.odds}  {'#' * round(30 * failed / args.odds)}", flush=True)
    return 0 if same else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("run")
    run.set_defaults(function=command_run)
    run.add_argument("--seconds", type=int, required=True)
    run.add_argument("--seed", type=int, required=True)
    replay = commands.add_parser("replay")
    replay.set_defaults(function=command_replay)
    replay.add_argument("--number", type=int, required=True)
    replay.add_argument("--odds", type=int, required=True)
    for command in (run, replay):
        command.add_argument("--workers", type=int, required=True)
    args = parser.parse_args()
    os.umask(0)
    try:
        return args.function(args)
    except MachineError as error:
        print(error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
