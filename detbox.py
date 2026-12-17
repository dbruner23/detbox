"""Find rare bugs in a docker-compose system by running it in a fully repeatable simulated machine."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNNER = "detbox:1"
FAULTS = ("network", "pause", "kill", "clock")


class Problem(Exception):
    """Something the user needs to fix."""


def docker(*args, capture=False) -> str:
    done = subprocess.run(["docker", *map(str, args)], stdout=subprocess.PIPE if capture else None, text=True,
                          encoding="utf-8")
    if done.returncode:
        raise Problem(f"docker {args[0]} failed.")
    return done.stdout or ""


def read_services(config: dict, images: dict[str, dict]) -> list[dict]:
    """Turn a resolved compose file and its images' settings into what each container should run."""
    services = []
    for name, service in config["services"].items():
        for unsupported in ("configs", "secrets", "network_mode"):
            if service.get(unsupported):
                raise Problem(f"{name}: '{unsupported}' is not supported. Put what it needs in the image.")
        if any(v.get("type") == "bind" for v in service.get("volumes") or []):
            raise Problem(f"{name}: folders from your computer cannot be mounted. Copy the files into the image.")
        image = images[name]
        entrypoint, command = service.get("entrypoint"), service.get("command")
        if entrypoint is None:  # As Docker does: a new entrypoint also drops the image's command.
            entrypoint = image.get("Entrypoint") or []
            command = (image.get("Cmd") or []) if command is None else command
        argv = [*entrypoint, *(command or [])]
        if not argv:
            raise Problem(f"{name}: the image has no command to run.")
        env = dict(pair.split("=", 1) for pair in image.get("Env") or [])
        env |= {key: str(value) for key, value in (service.get("environment") or {}).items() if value is not None}
        services.append({
            "name": name, "hostname": service.get("hostname") or name, "argv": argv, "env": env,
            "cwd": service.get("working_dir") or image.get("WorkingDir") or "/",
            "user": service.get("user") or image.get("User") or "",
        })
    volumes = [v["source"] for s in config["services"].values() for v in s.get("volumes") or [] if v.get("source")]
    if len(volumes) != len(set(volumes)):
        raise Problem("Volumes shared between containers are not supported.")
    return services


def memory_needed(files: int, wanted: int | None) -> int:
    """Linux lets the files fill at most half the memory, and silently drops the rest."""
    least = 2 * (files + 150)
    if wanted and wanted < least:
        raise Problem(f"The images hold {files} MB of files, so --memory must be at least {least}.")
    return wanted or max(1024, least + 512)


def inside(out: Path, *args) -> int:
    """Run the explorer in its container, which has no network access."""
    return subprocess.run(["docker", "run", "--rm", "--init", "--network", "none", "-v", f"{out}:/out", RUNNER, "/out",
                           *map(str, args)]).returncode


def command_run(args) -> int:
    faults = [f for f in args.faults.split(",") if f and f != "none"]
    if unknown := set(faults) - set(FAULTS):
        raise Problem(f"Unknown faults: {', '.join(sorted(unknown))}. Choose from {', '.join(FAULTS)} or none.")
    if not args.compose.is_file():
        raise Problem(f"{args.compose} does not exist.")
    compose = ["compose", "-f", args.compose]
    docker("build", "-q", "-t", RUNNER, ROOT, capture=True)
    docker(*compose, "build", "-q")
    config = json.loads(docker(*compose, "config", "--format", "json", capture=True))
    names = {name: s.get("image") or f"{config['name']}-{name}" for name, s in config["services"].items()}
    for image in set(names.values()):
        if subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode:
            docker("pull", "-q", image)
    details = {name: json.loads(docker("image", "inspect", image, capture=True))[0] for name, image in names.items()}
    if wrong := [n for n, d in details.items() if (d["Os"], d["Architecture"]) != ("linux", "amd64")]:
        raise Problem(f"Only linux/amd64 images work: {', '.join(wrong)}.")
    services = read_services(config, {name: d["Config"] for name, d in details.items()})

    out = ROOT / "runs" / datetime.now().strftime("%Y-%m-%d-%H%M%S")
    (out / "images").mkdir(parents=True)
    packed: dict[str, str] = {}
    for service in services:
        # Compose gives identical builds different ids, so compare their layers.
        image = str(details[service["name"]]["RootFS"]["Layers"])
        if image not in packed:
            packed[image] = str(len(packed))
            container = docker("create", details[service["name"]]["Id"], "none", capture=True).strip()
            try:
                docker("export", "-o", out / "images" / f"{packed[image]}.tar", container)
            finally:
                docker("rm", container, capture=True)
        service["image"] = packed[image]
    files = sum(p.stat().st_size for p in (out / "images").iterdir()) // 2**20
    memory = memory_needed(files, args.memory)
    (out / "machine.json").write_text(json.dumps(
        {"services": services, "faults": faults, "memory": memory, "setup_seconds": 300}, indent=2), encoding="utf-8")
    code = inside(out, "run", "--seconds", args.seconds, "--seed", args.seed, "--workers", args.workers)
    if code in (0, 1):
        print(f"Saved in {out}")
    if code == 1:
        print(f"To see failure 1 again: python detbox.py replay runs/{out.name} 1")
    return code


def command_replay(args) -> int:
    out = args.run.resolve()
    if not (out / "report.json").exists():
        raise Problem(f"{args.run} has no report.")
    return inside(out, "replay", "--number", args.number, "--odds", args.odds, "--workers", args.workers)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, metavar="command")
    run = commands.add_parser("run", help="look for bugs")
    run.set_defaults(function=command_run)
    run.add_argument("compose", type=Path, help="the docker-compose.yaml file to test")
    run.add_argument("--seconds", type=int, default=300, help="how long to look (default 300)")
    run.add_argument("--faults", default="network,pause,kill", help=f"any of {','.join(FAULTS)}, or none")
    run.add_argument("--memory", type=int, help="the machine's memory in MB (default: enough for the images)")
    run.add_argument("--seed", type=int, default=0, help="change this to look in different places")
    replay = commands.add_parser("replay", help="show a failure again, step by step")
    replay.set_defaults(function=command_replay)
    replay.add_argument("run", type=Path, help="a folder in runs/")
    replay.add_argument("number", type=int, help="which failure")
    replay.add_argument("--odds", type=int, default=0, help="also try this many different futures from each step")
    workers = max(1, (os.cpu_count() or 2) // 2)
    for command in (run, replay):
        command.add_argument("--workers", type=int, default=workers, help=f"machines at a time (default {workers})")
    args = parser.parse_args(argv)
    if shutil.which("docker") is None:
        print("Docker is not installed.", file=sys.stderr)
        return 2
    try:
        return args.function(args)
    except Problem as problem:
        print(problem, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
