# SPDX-License-Identifier: GPL-3.0-or-later
"""Rebuild the optional comic reader SIMD module without a WASI SDK."""

import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
TARGET = HERE.parents[1] / "cps" / "static" / "js" / "kthoom-halftone.wasm"


def wasm_linker():
    linker = os.getenv("WASM_LD") or shutil.which("wasm-ld")
    if linker:
        return linker
    # rustup also bundles a wasm-ld driver with the host toolchain.
    if shutil.which("rustc"):
        libdir = subprocess.check_output(["rustc", "--print", "target-libdir"], text=True)
        driver = Path(libdir.strip()).parent / "bin" / "gcc-ld" / "wasm-ld"
        if driver.is_file():
            return str(driver)
    raise SystemExit("Set WASM_LD to the path of wasm-ld.")


def build():
    linker = wasm_linker()
    with tempfile.TemporaryDirectory(dir=HERE) as tmp:
        obj = str(Path(tmp) / "kernel.o")
        module = Path(tmp) / TARGET.name
        subprocess.run([
            os.getenv("CLANG", "clang"), "--target=wasm32", "-std=c11",
            "-O3", "-msimd128", "-mbulk-memory", "-nostdlib", "-Wall", "-Wextra",
            "-Werror", "-c", str(HERE / "kernel.c"), "-o", obj,
        ], check=True)
        subprocess.run([
            linker, "--no-entry", "--strip-all", "--export-memory",
            "--export=screen", "--export=__heap_base", obj, "-o", str(module),
        ], check=True)
        return module.read_bytes()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Compare without changing the shipped file")
    args = parser.parse_args()
    binary = build()
    print(hashlib.sha256(binary).hexdigest(), TARGET.name)
    if args.check:
        if not TARGET.exists() or TARGET.read_bytes() != binary:
            raise SystemExit("Module differs. Check compiler versions and kernel source.")
    else:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_bytes(binary)
        if TARGET.read_bytes() != binary:
            raise SystemExit("Failed to verify the written module.")
