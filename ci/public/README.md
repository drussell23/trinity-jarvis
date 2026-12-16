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
