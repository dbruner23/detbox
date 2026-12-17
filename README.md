# detbox

A small local version of [Antithesis](https://antithesis.com): it finds rare bugs in a system of containers by
running the whole system inside a simulated computer that behaves exactly the same way every time.

Give it a `docker-compose.yaml`. It starts your containers, runs your test commands, and causes faults: network cuts,
slow networks, paused and killed containers, and clock jumps. When something goes wrong, you get the exact history
that led there, and you can run it again, identically, as often as you like.

## How it works

1. **A repeatable computer.** Your containers run on Linux inside [QEMU](https://www.qemu.org), which simulates the
   processor. Time is counted in instructions, not taken from the real clock, and every source of randomness is fixed.
   The same inputs therefore produce the same result, including which thread runs when and how races turn out.
2. **Steps and seeds.** A run is a series of steps. Each step gets a seed, which decides everything in it: which test
   commands start, and which faults happen when. The seeds from power-on are all you need to repeat a history.
3. **Branching.** After each step the whole computer is saved. Branches continue from saved moments with new seeds,
   so the search does not restart from scratch, and moments that showed something new are explored more.
4. **Checks.** A failure is an `always` assertion that was false, an `unreachable` one that was reached, a container
   that crashed, or a test command that failed.

## Use it

You need Docker and Python 3.12 or later. Nothing else is installed on your computer.

```powershell
python detbox.py run examples/register/docker-compose.yaml   # 5 minutes by default
python detbox.py replay runs/<date and time> 1 --odds 20        # see failure 1 again
```

The first run builds the `detbox:1` image, which takes a few minutes. Each run writes `runs/<date and time>/`:

- `report.md`: failures and how often each assertion held
- `failure-<number>.txt`: everything that happened before that failure, in order

`--odds 20` also tries 20 different futures from each saved moment on the way to the failure, and shows when the
failure became likely. Options: `--seconds`, `--workers`, `--memory`, `--seed`, and
`--faults` (any of `network,pause,kill,clock`, or `none`; the default leaves out `clock`).

## Writing tests

Tests use Antithesis's published interfaces, so they also work there.

- **Test commands** go in a container image at `/opt/antithesis/test/v1/<name>/`, as executable files whose names
  start with `first_`, `parallel_driver_`, `serial_driver_`, `singleton_driver_`, `anytime_`, `eventually_` or
  `finally_`. They follow the
  [Antithesis rules](https://antithesis.com/docs/product/writing_tests/test_templates/test_composer_reference/).
  For example, faults stop before `eventually_` commands, which check that the system recovers.
- **Assertions** are lines of JSON appended to `$ANTITHESIS_OUTPUT_DIR/sdk.jsonl`, in the
  [fallback format](https://antithesis.com/docs/reference/sdk/fallback/schema/). Any language can write them:
  see [checks.py](examples/register/client/checks.py) and [report.sh](examples/postgres/report.sh).
- **Ready:** one container must write `{"antithesis_setup": {"status": "complete"}}` when the system is ready.
  That moment is saved, and every branch starts from it.

## Examples

| Example | The bug | Found in | Corrected version |
|---|---|---|---|
| [register](examples/register) | A value copied to 3 servers. Reads can go back in time after a write is cut short. | 2.5 minutes. Not found with faults off. | `REPAIR=1`: no failures |
| [postgres](examples/postgres) | The official PostgreSQL image, unchanged. Transfers read then write balances, so money appears. | 3.5 minutes | `LOCK="FOR UPDATE"`: no failures |

The register bug's odds show it well: no failure in 20 futures from the start, and 13 in 20 after one step.

## Compared with Antithesis

| | Antithesis | detbox |
|---|---|---|
| Repeatable | Yes, its own hypervisor | Yes, QEMU counting instructions. Checked at the start of every run. |
| Speed | Fast, on real hardware | About 50 times slower than real hardware. Idle time costs nothing. |
| Processors | Several | One. Races still happen when the kernel switches between threads. |
| Search guidance | Code coverage and more | New log lines and assertion results |
| Faults | Many, with tuning | Network cuts (both ways or one), slow networks, pause, kill, clock jumps |
| Systems | Compose or Kubernetes | Compose, x86-64 images. No folders from your computer and no shared volumes. All containers start together. |
| Not yet | | Thread pausing, `ANTITHESIS_STOP_FAULTS`, custom faults, the official SDKs' own output settings |

The search itself is not repeatable, because machines finish in a different order each time. Each failure it finds is.

## Tests

```powershell
uv run pytest                 # quick tests, under a second
uv run pytest -m slow         # real machines in Docker, about 20 minutes
```

The slow tests check that the planted bug is found and repeats exactly, that the corrected version has no failures,
that crashes and failing commands are reported, and that test commands follow the Antithesis rules over 60 histories.
