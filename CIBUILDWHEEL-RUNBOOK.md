# Multi-platform wheels for algovoi-keystone-compose (runbook)

Goal: `pip install algovoi-keystone-compose` works on **Linux (x86_64 + aarch64),
macOS (Intel + Apple Silicon), and Windows**, across CPython 3.10-3.13, with the
source staying protected (only compiled `.so`/`.pyd` wheels are published).

macOS and Windows wheels cannot be built from the Linux estate (no Mac/Windows
hosts), so the build runs in **GitHub Actions** via `cibuildwheel`. Everything is
prepared and the config is validated (a cp312 Linux wheel built + smoke-tested
locally). What remains are gated GitHub/PyPI actions for you to run.

## What's in place
- `python/pyproject.toml` -> `[tool.cibuildwheel]`: builds cp310-313, skips
  pypy/musllinux, and smoke-tests each wheel (imports the compiled verifier and
  runs `verify_chain`). Validated locally.
- `.github/workflows/wheels.yml`: matrix over ubuntu / macos-13 / macos-14 /
  windows, QEMU for Linux aarch64, and a `publish` job that uploads to PyPI on a
  GitHub Release (`skip-existing: true`, so it only fills in the missing platform
  wheels for a version already on PyPI).

## Wire-up (your steps, gated)
1. Create a **PRIVATE** GitHub repo (e.g. `chopmob-cloud/algovoi-keystone-compose-build`).
   Private matters: the `.pyx` source lives here; only compiled wheels get published.
2. Push this tree (the `python/` package + `.github/workflows/wheels.yml`).
3. Enable **PyPI Trusted Publishing** for the `algovoi-keystone-compose` project,
   pointing at this repo + the `pypi` environment (no token secret needed). Or set a
   `PYPI_API_TOKEN` secret and switch the publish step to use it.
4. Dry run: **Actions -> build-and-publish-wheels -> Run workflow** (workflow_dispatch)
   builds all platforms and uploads them as artifacts only (no PyPI push). Check the
   matrix is green and every expected wheel is present.
5. Publish: cut a **GitHub Release**. That rebuilds the matrix and uploads to PyPI.
   Because `skip-existing` is on, the Linux x86_64 wheels already on PyPI are left
   alone and the macOS / Windows / Linux-aarch64 wheels are added to `0.3.0`.

## Verify
After the Release job succeeds, on a Mac or Windows box:

    pip install algovoi-keystone-compose
    python -c "from algovoi_keystone import verify_chain; print('ok')"

(Previously this failed with "No matching distribution" off-Linux.)

## Notes
- No external C deps: the `.pyx` sources compile with each platform's stock
  toolchain + Cython, so no per-OS system packages are needed.
- Future releases: the same workflow rebuilds the whole matrix on every Release.
- musllinux (Alpine) is skipped for now; add `*-musllinux_*` back to the build set
  if you need Alpine wheels.
