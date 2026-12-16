# Public test workflow

`.github/workflows/tests.yml` runs the test files across two pools of machines, as `policy.json`
says: Linux (`ubuntu-latest`) runs every eligible test file; macOS (`xcode-27`, Apple
Silicon, with the Xcode build the compared Mac uses) runs the files Linux cannot judge (those not passing on Linux main, and those that
need a part only macOS can build), in parallel. One pytest process per file, one summary.
It holds no secrets and asks for read access only.

`.github/workflows/tests.yml` runs the eligible test files across the
number of Linux machines `policy.json` gives, one pytest process per file, and writes one
summary. It holds no secrets and asks for read access only.

- `plan_shards.py` routes the files to pools and splits each pool's files into shards (longest first by `timings-<pool>.json`).
- `install.py` installs a pool's system packages (apt or brew) and the requirements `policy.json` names.
- `run_shard.py` runs one shard and records each file's exit code, time and failing tests.
- `report.py` merges every shard's results per pool into the run summary and `coverage.json` (files no pool could judge).

The eligible test files are every tracked test file except those whose source matches one of
`policy.json`'s `excluded_sources` (each with its reason): no hand-kept list, so a new test file
runs from the commit that adds it.

A file that failed on main on Linux and on macOS too is not run on macOS again (it is
*carried*): a branch's failure there could not be judged on either pool, so the run would
only spend a Mac. Its macOS record is kept from run to run, and after the pool's
`recheck_after_runs` runs without it, it runs once more, so a file that comes to pass on
macOS is noticed.

A machine must finish inside its job's time limit (`job_minutes`, which the workflow reads
from the plan). The planner weighs each file by its recorded time, and a machine by how many
files it truly runs at once, measured by each run of main (`records/throughput.json`; on
macOS fewer than its workers: about 1.2 in the first full-list run, against 2.6 on Linux).
When even the
pool's most machines could not finish in time, the files that must run there still run, then
those never checked there, then those checked longest ago; the rest are *deferred*, listed in
the report as not judged this run, and later runs of main take them in turn.
