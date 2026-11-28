#!/usr/bin/env python3
"""Download the pinned local inference bundle for the initramfs Agent demo."""

import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


VERSION = "b12823"
RUNTIME = f"https://github.com/ggml-org/llama.cpp/releases/download/{VERSION}/llama-{VERSION}-bin-ubuntu-x64.tar.gz"
RUNTIME_SHA256 = "7f5a7c2ea9fe5b4ec3ef2af1ece4841f7dd9d82d07f8f96e6f0b4ac4ec46e16e"
MODEL = (
    "https://huggingface.co/ggml-org/Qwen3-1.7B-GGUF/resolve/"
    "daeb8e2d528a760970442092f6bf1e55c3b659eb/Qwen3-1.7B-Q4_K_M.gguf?download=true"
)
MODEL_SHA256 = "d2387ca2dbfee2ffabce7120d3770dadca0b293052bc2f0e138fdc940d9bc7b5"


def download(url, destination, digest):
    subprocess.run(
        ["curl", "--fail", "--show-error", "--silent", "--location", "--retry", "2",
         "--output", str(destination), url],
        check=True, timeout=1200,
    )
    with destination.open("rb") as downloaded:
        if hashlib.file_digest(downloaded, "sha256").hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {destination.name}")


def prepare(output):
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".agent-model-", dir=output.parent) as directory:
        scratch = Path(directory)
        bundle = scratch / "bundle"
        binary = bundle / "bin"
        binary.mkdir(parents=True)
        archive = scratch / "runtime.tar.gz"
        download(RUNTIME, archive, RUNTIME_SHA256)
        subprocess.run(["tar", "-xzf", str(archive), "-C", directory], check=True, timeout=90)
        release = scratch / f"llama-{VERSION}"
        shutil.copy2(release / "llama-server", binary)
        for library in release.glob("lib*.so*"):
            shutil.copy2(library, binary, follow_symlinks=False)
        print("Downloading Qwen3 1.7B Q4_K_M", flush=True)
        download(MODEL, bundle / "model.gguf", MODEL_SHA256)
        bundle.rename(output)
    print(f"Prepared the offline inference bundle at {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    try:
        prepare(parser.parse_args().output.resolve())
    except (OSError, ValueError, subprocess.SubprocessError) as failure:
        parser.exit(1, f"Could not prepare local inference: {failure}\n")
