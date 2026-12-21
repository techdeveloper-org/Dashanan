# hnswlib backend install and fallback matrix

Dashanan's `DASHANAN_VECTOR_BACKEND` accepts `auto` (default), `flat`, `hnsw` and
`pure-python`. `auto` uses the flat NumPy index below 10,000 live vectors and switches to
HNSW above that threshold. HNSW itself prefers the compiled `hnswlib` package and falls back
to the built-in pure-Python `_PyHnswGraph` implementation when the compiled package cannot
be imported.

## Install options

```bash
python scripts/install_hnswlib.py            # vendored wheel -> pip source -> fallback message
python scripts/install_hnswlib.py --status   # JSON: backend, provider, version, compiled flag, API
python scripts/install_hnswlib.py --help     # no-op safe; script is idempotent
```

Environment variables:

- `HNSWLIB_WHEEL_DIR`: override the wheelhouse directory (default `vendor/wheels/`). Useful for
  an internal mirror or a wheel built on the target platform.
- `DASHANAN_VECTOR_BACKEND`: force `hnsw` (compiled or pure-Python HNSW), `flat`, or `auto`.

The installer matches wheel filenames against the running interpreter (`cpXY`/`pyX`/`py3`),
ABI (`cpXY`/`abi3`/`none`) and platform (`win_amd64`, `manylinux*`/`musllinux*`/`linux_*`,
`macosx_*`, or `any`) tags, normalizing `sysconfig.get_platform()` separators (`win-amd64`
-> `win_amd64`). If no compatible wheel is present it runs `pip install hnswlib>=0.8.0`
(source build).

## Platform matrix

| Platform | Vendored wheel | Source build prerequisites | Fallback |
|:--|:--|:--|:--|
| Windows x64, CPython 3.13 | `vendor/wheels/hnswlib-0.8.0-cp313-cp313-win_amd64.whl` | MSVC 2019/2022 Build Tools (C++) | pure-Python `_PyHnswGraph` |
| Windows x64, other CPython | not bundled | MSVC Build Tools | pure-Python `_PyHnswGraph` |
| Linux x86_64/aarch64 | not bundled; drop a `manylinux` wheel in `vendor/wheels/` | `build-essential` / `gcc`/`clang` + `python3-dev` | pure-Python `_PyHnswGraph` |
| macOS x86_64/arm64 | not bundled | Xcode Command Line Tools | pure-Python `_PyHnswGraph` |

Build a platform wheel once (needs a compiler) and commit/copy it to `vendor/wheels/` or point
`HNSWLIB_WHEEL_DIR` at it for fully offline installs on that platform:

```bash
python -m pip wheel "hnswlib>=0.8.0" --wheel-dir vendor/wheels
```

The pure-Python fallback implements HNSW graph insertion/search with parity tests (`recall >=
0.9` against brute force) and keeps every backend mode operational without a compiler. Flat
NumPy exact search remains the reference path for parity and below-threshold workloads.
