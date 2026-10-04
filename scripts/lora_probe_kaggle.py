"""LoRA の配線を Kaggle ノートブックの 4xL4（採点機と同じ機材）で確かめる。

Colab の G4（GPU 1 枚）では確かめたが、KV キャッシュが縮む報告（D744331）は 4xL4 のテンソル並列での話なので、同じ機材で見直す。
学習中のアダプタと同じ形（rank 16、7 種のモジュール）の乱したアダプタを使うので、学習の終わりを待たずに回せる。
--adapter-dataset に学習済みのアダプタを上げた Kaggle データセットを渡すと、そのアダプタで確かめる。

  push:  ノートを作って走らせる
  wait:  終わるまで待つ
  fetch: 出力（lora_probe.json と vLLM のログ）を data/ に取り込む
"""

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from src.paths import DATA_DATASET, PROJECT_ROOT
from src.stack import KAGGLE_MODEL_HANDLE, SCORER_GPU_MEMORY_UTILIZATION

KERNEL_SLUG = "g4da-lora-probe"
BUILD_DIR = PROJECT_ROOT / "kaggle" / "lora_probe" / "build"
WHEELHOUSE_DATASET = "metric/gemma-4-developer-agent-wheelhouse"
ACCELERATOR = "NvidiaL4"
POLL_SECONDS = 60

SCRIPT = r'''"""LoRA の配線を 4xL4 で確かめる（scripts/lora_probe_kaggle.py が生成）。"""
import base64
import os
import subprocess
import sys
from pathlib import Path

BUNDLE = "{bundle}"
REPO = Path("/tmp/repo")
OUT = Path("/kaggle/working/out")


def sh(cmd):
    print("+", cmd, flush=True)
    subprocess.run(cmd, shell=True, check=True, cwd=REPO if REPO.exists() else None)


# 採点機と同じ 4xL4 でなければ確かめる意味がないので、セットアップの前に止める
gpus = [g for g in subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True).stdout.split("\n") if g.strip()]
print("GPU:", gpus, flush=True)
if len(gpus) != 4 or not all("L4" in g for g in gpus):
    sys.exit(f"4xL4 ではない: {{gpus}}")

Path("/tmp/repo.bundle").write_bytes(base64.b64decode(BUNDLE))
subprocess.run(["git", "clone", "-q", "-b", "main", "/tmp/repo.bundle", str(REPO)], check=True)
inputs = Path("/kaggle/input")
wheels = sorted({{p.parent for p in inputs.rglob("vllm-*.whl")}})
sh(f"mkdir -p vendor/wheelhouse && ln -sf {{wheels[0]}}/*.whl vendor/wheelhouse/")
os.environ["PATH"] = f"{{Path.home()}}/.local/bin:" + os.environ["PATH"]
sh("bash scripts/setup_gpu.sh")
sh("uv run --no-sync python scripts/fetch_model.py")
flags = "{flags}"
adapter = next((p.parent for p in inputs.rglob("adapter_config.json")), None) if "{use_adapter}" == "1" else None
if adapter is not None:
    flags += f" --adapter-dir {{adapter}}"
code = subprocess.run(f"uv run --no-sync python scripts/lora_probe.py {{flags}}", shell=True, cwd=REPO).returncode
OUT.mkdir(parents=True, exist_ok=True)
for name in ("lora_probe.json", "lora_probe_vllm.log"):
    src = REPO / "data" / name
    if src.exists():
        (OUT / name).write_bytes(src.read_bytes())
print("probe exit code", code)
sys.exit(code)
'''


def kaggle(*args, check=True):
    return subprocess.run(["uv", "run", "kaggle", *args], capture_output=True, text=True, check=check, cwd=PROJECT_ROOT)


def username():
    m = re.search(r"username:\s*(\S+)", kaggle("config", "view").stdout)
    if not m or m.group(1) == "None":
        sys.exit("Kaggle のユーザー名が分からない。kaggle config view を確かめる")
    return m.group(1)


def push(args):
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", "src", "scripts", "pyproject.toml", "uv.lock"],
        capture_output=True,
        text=True,
        check=True,
        cwd=PROJECT_ROOT,
    ).stdout
    if dirty.strip():
        sys.exit("未コミットの変更がある。コミットしてから push する（ノートには main の HEAD を送る）")
    with tempfile.TemporaryDirectory() as td:
        bundle = Path(td) / "repo.bundle"
        subprocess.run(
            ["git", "bundle", "create", str(bundle), "main"], check=True, capture_output=True, cwd=PROJECT_ROOT
        )
        data = base64.b64encode(bundle.read_bytes()).decode()
    flags = f"--rank {args.rank} --modules {args.modules} --gpu-mem {SCORER_GPU_MEMORY_UTILIZATION}"
    user = username()
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True)
    (BUILD_DIR / "lora_probe.py").write_text(
        SCRIPT.format(bundle=data, flags=flags, use_adapter="1" if args.adapter_dataset else "0")
    )
    # calibrate と同じく、競技データの写しを付けて 4xL4 を選べるようにする。中身は使わない
    datasets = [DATA_DATASET, WHEELHOUSE_DATASET] + ([args.adapter_dataset] if args.adapter_dataset else [])
    meta = {
        "id": f"{user}/{KERNEL_SLUG}",
        "title": KERNEL_SLUG,
        "code_file": "lora_probe.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": True,
        "enable_internet": True,
        "dataset_sources": datasets,
        "model_sources": [KAGGLE_MODEL_HANDLE],
        "competition_sources": [],
        "kernel_sources": [],
    }
    (BUILD_DIR / "kernel-metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    res = kaggle("kernels", "push", "-p", str(BUILD_DIR), "--accelerator", ACCELERATOR, check=False)
    print((res.stdout + res.stderr).strip())
    if res.returncode != 0:
        sys.exit(1)


def wait(_args):
    ref = f"{username()}/{KERNEL_SLUG}"
    while True:
        out = kaggle("kernels", "status", ref, check=False).stdout.lower()
        print(time.strftime("%H:%M"), out.strip(), flush=True)
        if any(s in out for s in ("complete", "error", "cancel")):
            return
        time.sleep(POLL_SECONDS)


def fetch(_args):
    ref = f"{username()}/{KERNEL_SLUG}"
    with tempfile.TemporaryDirectory() as td:
        res = kaggle("kernels", "output", ref, "-p", td, check=False)
        print((res.stdout + res.stderr).strip()[-2000:])
        got = list(Path(td).rglob("lora_probe*"))
        if not got:
            sys.exit("出力に lora_probe.json がない。ノートのログを確かめる")
        for f in got:
            shutil.copy(f, PROJECT_ROOT / "data" / f"kaggle_{f.name}")
            print("取り込んだ:", PROJECT_ROOT / "data" / f"kaggle_{f.name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push")
    p.add_argument("--rank", type=int, default=16)
    p.add_argument("--modules", default="all")
    p.add_argument("--adapter-dataset", help="学習済みのアダプタを上げた Kaggle データセット（owner/slug）")
    p.set_defaults(func=push)
    sub.add_parser("wait").set_defaults(func=wait)
    sub.add_parser("fetch").set_defaults(func=fetch)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
