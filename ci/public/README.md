# Public test workflow

`.github/workflows/tests.yml` runs the test files named in `test_files.txt` across the
number of Linux machines `policy.json` gives, one pytest process per file, and writes one
summary. It holds no secrets and asks for read access only.

- `plan_shards.py` splits the files (longest first when an earlier run's timings are given).
- `install.py` installs the system packages and requirements `policy.json` names.
- `run_shard.py` runs one shard and records each file's exit code, time and failing tests.
- `report.py` merges every shard's results into the run summary.

`test_files.txt` is the list of test files that do not open, quit or drive desktop apps.
