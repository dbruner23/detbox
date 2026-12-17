"""Runs as the first process inside the simulated machine.

It starts the containers, then works in steps. At the start of each step it reads a seed from outside, and every
choice in that step (which commands to start, which faults to cause) comes from that seed. At the end of a step it
pauses the whole machine, so that it can be saved and branched.
"""

import ctypes
import fcntl
import json
import os
import random
import signal
import subprocess
import time
import tty

CONFIG = json.load(open("/detbox.json"))
TESTS = "opt/antithesis/test/v1"  # Antithesis's public layout, so the same tests run in both.
OUTPUT = "/run/antithesis"
TICK = 0.01
MAX_PARALLEL = 6
QUIET_LIMIT = 300  # Most seconds an eventually_ or finally_ command may take.
DRIVERS = ("parallel_driver", "serial_driver", "singleton_driver")
NEWNS, NEWUTS, NEWPID = os.CLONE_NEWNS, os.CLONE_NEWUTS, os.CLONE_NEWPID
libc = ctypes.CDLL(None, use_errno=True)

serial = os.open("/dev/ttyS0", os.O_WRONLY | os.O_NOCTTY)
tty.setraw(serial)
services: dict[str, dict] = {}
commands: list[dict] = []
seen = {"commands": 0, "driver": False, "singleton": False, "killed": False, "first": False, "ready": False}
partition: dict = {}
template = None


# --- Talking to the outside ---

def emit(kind, **fields):
    data = json.dumps({"t": round(time.monotonic(), 3), "k": kind, **fields}).encode() + b"\n"
    while data:
        data = data[os.write(serial, data):]


def pause():
    """Stop the whole machine at this exact instruction, by telling it that a "panic" happened."""
    fcntl.ioctl(serial, 0x5409, 1)  # TCSBRK: wait until all output has been sent.
    port = os.open("/dev/port", os.O_WRONLY)
    os.lseek(port, 0x505, 0)
    os.write(port, b"\1")
    os.close(port)


def read_seed():
    """Read the seed, and mix it into the kernel so that programs' own random numbers depend on it too."""
    seed = open("/sys/firmware/qemu_fw_cfg/by_name/opt/detbox/seed/raw").read()
    pool = os.open("/dev/urandom", os.O_RDWR)
    os.write(pool, seed.encode())
    fcntl.ioctl(pool, 0x5207)  # RNDRESEEDCRNG
    os.close(pool)
    return seed


def sh(*args, stdin=None):
    done = subprocess.run(args, input=stdin, text=True, capture_output=True)
    if done.returncode:
        raise RuntimeError(f"{' '.join(args)}: {done.stderr.strip()}")


# --- Containers ---

def mount(source, target, kind, flags=0, data=""):
    os.makedirs(target, exist_ok=True)
    if libc.mount(source.encode(), target.encode(), kind.encode(), flags, data.encode()):
        raise OSError(ctypes.get_errno(), f"mount {target}")


def user_ids(root, user):
    """Turn "name", "id" or "id:group" into numbers and a home folder."""
    name, _, group = (user or "0").partition(":")
    uid, gid, home = (int(name), 0, "/") if name.isdigit() else (None, None, "/")
    for line in open(f"{root}/etc/passwd") if os.path.exists(f"{root}/etc/passwd") else ():
        parts = line.strip().split(":")
        if len(parts) > 5 and name in (parts[0], parts[2]):
            uid, gid, home = int(parts[2]), int(parts[3]), parts[5]
    for line in open(f"{root}/etc/group") if group and not group.isdigit() else ():
        if line.startswith(f"{group}:"):
            group = line.split(":")[2]
    if uid is None:
        raise RuntimeError(f"no user called {name}")
    return uid, int(group) if group else gid, home


def launch(service, argv, log, enter):
    """Start a process in a container. A small waiter process stays behind to report how it ended."""
    read_end, write_end = os.pipe()
    waiter = os.fork()
    if waiter:
        os.close(write_end)
        child = os.read(read_end, 16)
        os.close(read_end)
        return waiter, int(child or 0)
    try:
        os.setsid()
        out = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
        os.chmod(log, 0o666)
        os.dup2(os.open("/dev/null", os.O_RDONLY), 0)
        os.dup2(out, 1)
        os.dup2(out, 2)
        open(f"/sys/fs/cgroup/{service['name']}/cgroup.procs", "w").write(str(os.getpid()))
        enter()
        child = os.fork()
        if child:
            os.write(write_end, str(child).encode())
            os.close(write_end)
            status = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            os._exit(status if status >= 0 else 128 - status)
        os.close(write_end)
        os.setsid()
        if not service.get("entered"):
            mount("proc", "/proc", "proc")
        uid, gid, home = user_ids("", service["user"])
        env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": home,
               "HOSTNAME": service["hostname"], **service["env"], "ANTITHESIS_OUTPUT_DIR": OUTPUT}
        os.makedirs(service["cwd"], exist_ok=True)
        os.chdir(service["cwd"])
        os.setgroups([gid])
        os.setgid(gid)
        os.setuid(uid)
        signal.pthread_sigmask(signal.SIG_SETMASK, [])
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        os.execvpe(argv[0], argv, env)
    except BaseException as error:
        os.write(2, f"detbox could not start {argv}: {error!r}\n".encode())
        os._exit(127)


def start_service(service):
    root = service["root"]

    def enter():
        os.setns(os.open(f"/run/netns/{service['name']}", os.O_RDONLY), os.CLONE_NEWNET)
        # As Docker does, let any user ping and listen on low ports.
        open("/proc/sys/net/ipv4/ping_group_range", "w").write("0 2147483647")
        open("/proc/sys/net/ipv4/ip_unprivileged_port_start", "w").write("0")
        os.unshare(NEWNS | NEWUTS | NEWPID)
        libc.mount(b"none", b"/", None, 0x44000, None)  # Keep this container's mounts private.
        libc.sethostname(service["hostname"].encode(), len(service["hostname"]))
        mount("/dev", f"{root}/dev", "none", 0x5000)
        mount("shm", f"{root}/dev/shm", "tmpfs")
        mount("sys", f"{root}/sys", "sysfs")
        mount(f"/run/sdk/{service['name']}", f"{root}{OUTPUT}", "none", 0x1000)
        os.makedirs(f"{root}/proc", exist_ok=True)
        os.chroot(root)
        os.chdir("/")

    service["waiter"], service["pid"] = launch(service, service["argv"], service["log"], enter)
    service["state"] = "up"


def prepare_service(index, config):
    name = config["name"]
    root = f"/run/box/{name}/root"
    service = services[name] = {
        **config, "root": root, "log": f"/run/log/{name}", "link": f"ve{index}", "ip": f"10.10.0.{index + 2}",
        "until": None, "slow_until": None, "tests": {}}
    for part in ("upper", "work", "root"):
        os.makedirs(f"/run/box/{name}/{part}")
    image = f"/images/{config['image']}"
    mount("overlay", root, "overlay", 0,
          f"lowerdir={image},upperdir=/run/box/{name}/upper,workdir=/run/box/{name}/work")
    os.makedirs(f"/run/sdk/{name}")
    os.chmod(f"/run/sdk/{name}", 0o777)
    os.mkdir(f"/sys/fs/cgroup/{name}")
    sh("ip", "netns", "add", name)
    sh("ip", "link", "add", service["link"], "type", "veth", "peer", "name", "eth0", "netns", name)
    sh("ip", "link", "set", service["link"], "master", "br0", "up")
    sh("ip", "-n", name, "addr", "add", f"{service['ip']}/24", "dev", "eth0")
    sh("ip", "-n", name, "link", "set", "eth0", "up")
    sh("ip", "-n", name, "link", "set", "lo", "up")
    for folder, _, files in os.walk(f"{root}/{TESTS}"):
        for file in sorted(files):
            kind = next((k for k in ("first", *DRIVERS, "anytime", "eventually", "finally")
                         if file.startswith(k + "_")), None)
            if kind and os.access(f"{folder}/{file}", os.X_OK):
                inside = f"/{TESTS}/{os.path.relpath(folder, f'{root}/{TESTS}')}/{file}"
                service["tests"].setdefault(os.path.basename(folder), []).append((kind, inside))


def write_hosts():
    lines = ["127.0.0.1 localhost"]
    lines += [f"{s['ip']} {' '.join(dict.fromkeys([s['name'], s['hostname']]))}" for s in services.values()]
    for service in services.values():
        os.makedirs(f"{service['root']}/etc", exist_ok=True)
        for file, text in (("hosts", "\n".join(lines) + "\n"), ("hostname", service["hostname"] + "\n"),
                           ("resolv.conf", "")):
            path = f"{service['root']}/etc/{file}"
            if os.path.islink(path):
                os.unlink(path)
            open(path, "w").write(text)


# --- Test commands ---

def start_command(service, kind, path):
    number = seen["commands"] = seen["commands"] + 1
    target = service["pid"]

    def enter():
        root = os.open(f"/proc/{target}/root", os.O_RDONLY)
        spaces = [os.open(f"/proc/{target}/ns/{n}", os.O_RDONLY) for n in ("net", "uts", "pid", "mnt")]
        for space in spaces:
            os.setns(space, 0)
        os.fchdir(root)
        os.chroot(".")

    command = {"id": number, "name": os.path.basename(path), "kind": kind, "service": service["name"],
               "log": f"/run/log/{service['name']}#{number}"}
    emit("start", s=service["name"], c=command["name"], n=number)
    command["waiter"], command["pid"] = launch({**service, "entered": True}, [path], command["log"], enter)
    commands.append(command)
    return command


def choose_command(rng):
    """Start one more command, if the layout's rules allow it."""
    running = {c["kind"] for c in commands}
    options = []
    for service in services.values():
        for kind, path in service["tests"].get(template, []) if service["state"] == "up" else []:
            allowed = {
                "anytime": True,
                "parallel_driver": not seen["singleton"] and not running & {"serial_driver", "singleton_driver"}
                and sum(c["kind"] == kind for c in commands) < MAX_PARALLEL,
                "serial_driver": not seen["singleton"] and not running & set(DRIVERS),
                "singleton_driver": not seen["driver"],
            }.get(kind, False)
            if allowed:
                options.append((service, kind, path))
    if options:
        service, kind, path = rng.choice(options)
        seen["singleton"] |= kind == "singleton_driver"
        seen["driver"] |= kind in DRIVERS
        start_command(service, kind, path)


def kill_command(command):
    try:
        os.killpg(command["pid"], signal.SIGKILL)
    except ProcessLookupError:
        pass
    command["killed"] = seen["killed"] = True


# --- Faults ---

def set_network():
    """Apply the current partition: no traffic from `away` to `near`, and the reverse unless it is one-way."""
    rules = ["flush ruleset", "table bridge detbox {", "chain forward { type filter hook forward priority 0;"]
    if partition:
        near, away = ("{" + ",".join(f'"{services[n]["link"]}"' for n in partition[side]) + "}"
                      for side in ("near", "away"))
        rules.append(f"iifname {away} oifname {near} drop;")
        if not partition["one_way"]:
            rules.append(f"iifname {near} oifname {away} drop;")
    sh("nft", "-f", "-", stdin="\n".join([*rules, "}", "}", ""]))


def set_speed(service, slow):
    delay = ["200ms", "180ms", "loss", "5%"] if slow else ["300us", "200us"]
    sh("tc", "qdisc", "replace", "dev", service["link"], "root", "netem", "delay", *delay, "limit", "10000")


def freeze(service, on):
    open(f"/sys/fs/cgroup/{service['name']}/cgroup.freeze", "w").write("1" if on else "0")


def cause_fault(rng):
    now = time.monotonic()
    lasts = 10 ** rng.uniform(-1.5, 0.7)  # 0.03 to 5 seconds, short ones as likely as long ones.
    # A container that runs the tests is never stopped, only cut off.
    targets = [s for s in services.values() if s["state"] == "up" and not s["tests"]]
    kind = rng.choice([k for k in CONFIG["faults"] if k != "network"] + ["partition", "slow"]
                      * ("network" in CONFIG["faults"]) or [None])
    if kind == "partition" and not partition and len(services) > 1:
        names = list(services)
        rng.shuffle(names)
        cut = rng.randrange(1, len(names))
        partition.update(near=names[:cut], away=names[cut:], one_way=rng.random() < 0.3, until=now + lasts)
        set_network()
        emit("fault", m=f"network cut: {'+'.join(partition['near'])} {'cannot hear' if partition['one_way'] else '|'} "
                        f"{'+'.join(partition['away'])} for {lasts:.2f}s")
    elif kind == "slow":
        service = rng.choice(list(services.values()))
        service["slow_until"] = now + lasts
        set_speed(service, True)
        emit("fault", m=f"slow network to {service['name']} for {lasts:.2f}s")
    elif kind == "pause" and targets:
        service = rng.choice(targets)
        freeze(service, True)
        service.update(state="paused", until=now + lasts)
        emit("fault", m=f"{service['name']} paused for {lasts:.2f}s")
    elif kind == "kill" and targets:
        service = rng.choice(targets)
        service.update(state="down", until=now + lasts)
        os.kill(service["pid"], signal.SIGKILL)
        emit("fault", m=f"{service['name']} killed, restarts in {lasts:.2f}s")
    elif kind == "clock":
        jump = rng.choice([-1, 1]) * 10 ** rng.uniform(-1, 3.5)
        time.clock_settime(time.CLOCK_REALTIME, time.time() + jump)
        emit("fault", m=f"clock moved by {jump:+.2f}s")


def end_faults(now=None):
    """End the faults that are due, or all of them."""
    if now is None:
        now = time.monotonic()
        for target in (partition, *services.values()):
            for key in ("until", "slow_until"):
                if target.get(key):
                    target[key] = now
    if partition and now >= partition["until"]:
        partition.clear()
        set_network()
        emit("heal", m="network cut ended")
    for service in services.values():
        if service["slow_until"] and now >= service["slow_until"]:
            service["slow_until"] = None
            set_speed(service, False)
            emit("heal", m=f"network to {service['name']} back to normal")
        if service["until"] and now >= service["until"]:
            if service["state"] == "paused":
                freeze(service, False)
                service["state"] = "up"
                emit("heal", m=f"{service['name']} resumed")
            elif service["waiter"] is None:  # Wait until the old process is really gone.
                start_service(service)
                emit("heal", m=f"{service['name']} restarted")
            else:
                continue
            service["until"] = None


# --- The main loop ---

offsets: dict[str, int] = {}


def read_lines(path, whole=False):
    """Return the complete lines added to a file since last time."""
    try:
        if os.path.getsize(path) == offsets.get(path, 0):
            return []
        with open(path, "rb") as file:
            file.seek(offsets.get(path, 0))
            data = file.read()
    except FileNotFoundError:
        return []
    end = len(data) if whole else data.rfind(b"\n") + 1
    offsets[path] = offsets.get(path, 0) + end
    return [line for line in data[:end].decode(errors="replace").split("\n") if line.strip()]


def collect():
    """Report new output and anything that ended."""
    for service in services.values():
        for line in read_lines(service["log"]):
            emit("log", s=service["name"], m=line[:2000])
        for line in read_lines(f"/run/sdk/{service['name']}/sdk.jsonl"):
            try:
                report = json.loads(line)
            except ValueError:
                emit("log", s=service["name"], m=f"unreadable test report: {line[:300]}")
                continue
            if isinstance(report, dict) and (report.get("antithesis_setup") or {}).get("status") == "complete":
                seen["ready"] = True
            emit("sdk", s=service["name"], d=report)
    for command in commands:
        for line in read_lines(command["log"]):
            emit("log", s=command["service"], n=command["id"], m=line[:2000])
    while True:
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            break
        if not pid:
            break
        code = os.waitstatus_to_exitcode(status)
        for service in services.values():
            if service.get("waiter") == pid:
                service["waiter"] = None
                if service["state"] != "down":
                    service["state"] = "ended"
                    emit("ended", s=service["name"], code=code)
        for command in [c for c in commands if c["waiter"] == pid]:
            commands.remove(command)
            for line in read_lines(command["log"], whole=True):
                emit("log", s=command["service"], n=command["id"], m=line[:2000])
            emit("exit", s=command["service"], c=command["name"], n=command["id"], code=code,
                 killed=command.get("killed", False))


def wait(seconds, until=lambda: False):
    """Let the machine run. Return False if time ran out before `until` became true."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        collect()
        end_faults(time.monotonic())
        if until():
            return True
        time.sleep(TICK)
    return False


def run_alone(rng, kind):
    """Run one command of this kind by itself, without faults."""
    options = [(s, path) for s in services.values() for k, path in s["tests"].get(template, []) if k == kind]
    if not options:
        return
    service, path = rng.choice(options)
    command = start_command(service, kind, path)
    if not wait(QUIET_LIMIT, lambda: command not in commands):
        kill_command(command)
        emit("stuck", s=service["name"], c=command["name"], n=command["id"], limit=QUIET_LIMIT)


def explore(rng):
    end = time.monotonic() + rng.uniform(1, 4)
    roughness = rng.choice([0, 0.1, 0.3, 0.6])  # Some bugs need calm between faults, others need chaos.
    while (now := time.monotonic()) < end:
        if CONFIG["faults"] and rng.random() < roughness:
            cause_fault(rng)
        elif not any(c["kind"] in DRIVERS for c in commands) or rng.random() < 0.5:
            choose_command(rng)
        wait(min(rng.expovariate(4), end - now))


def step(seed):
    global template
    rng = random.Random(seed)
    mode = seed[0]
    if not seen["first"]:
        seen["first"] = True
        template = rng.choice(sorted({t for s in services.values() for t in s["tests"]}))
        run_alone(rng, "first")
    if mode == "t":
        return explore(rng)
    if mode == "e":
        for command in commands:
            kill_command(command)
        end_faults()
        wait(30, lambda: not commands and all(s["until"] is None for s in services.values()))
        return run_alone(rng, "eventually")
    end_faults()  # mode "f": only valid if everything that started also finished.
    if wait(60, lambda: not commands) and not seen["killed"]:
        run_alone(rng, "finally")


def main():
    seed = read_seed()
    for folder in ("log", "sdk", "netns", "box"):
        os.makedirs(f"/run/{folder}", exist_ok=True)
    sh("ip", "link", "add", "br0", "type", "bridge")
    sh("ip", "link", "set", "br0", "up")
    for index, config in enumerate(CONFIG["services"]):
        prepare_service(index, config)
        set_speed(services[config["name"]], False)
    set_network()
    write_hosts()
    for service in services.values():
        start_service(service)
    tests = sorted({(t, kind) for s in services.values() for t, found in s["tests"].items() for kind, _ in found})
    emit("boot", tests=tests)
    emit("ready", ok=wait(CONFIG["setup_seconds"], lambda: seen["ready"]))
    while True:
        pause()
        seed = read_seed()
        emit("step", seed=seed)
        step(seed)
        collect()
        emit("done", up=[s["name"] for s in services.values() if s["state"] == "up"], running=len(commands))


try:
    main()
except BaseException as error:
    import traceback
    emit("broken", m=traceback.format_exc())
    pause()
