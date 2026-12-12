# jarvis_rust_core

A Python extension with one function, `hash_source_files`, used by the Oracle's change sweep (`backend/core/ouroboros/oracle.py`). Without it the sweep runs in Python and logs that it did.

Build and install it into the venv that runs the organism:

```bash
maturin build --release -i python
pip install --force-reinstall target/wheels/jarvis_rust_core-*.whl
```

Test with `PYO3_PYTHON=$(which python) cargo test` and `pytest tests/core/test_oracle_native_scan.py`.

The earlier 20,000-line crate is in git history, before `37fa474157`.
