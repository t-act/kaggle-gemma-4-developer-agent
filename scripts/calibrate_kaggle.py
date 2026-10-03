"""提出候補を Kaggle ノートブックの 4xL4 で逐次に評価し、採点機に近い条件で 1 タスクあたりの時間を測る。

リポジトリは private なので、手元の main を git bundle にしてノートのソースに埋め込む（Kaggle に GitHub のトークンを置かない）。
競技データ・wheelhouse・モデルはノートに付けた入力から読むため、Kaggle のトークンも送らない。

  push:  ノートを作って走らせる
  fetch: 終わったノートの出力（results.json と records/）を手元に取り込む
"""

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from src.paths import DATA_DATASET, EXPERIMENTS_DIR, PROJECT_ROOT
from src.stack import KAGGLE_MODEL_HANDLE

KERNEL_SLUG = "g4da-calibrate"
BUILD_DIR = PROJECT_ROOT / "kaggle" / "calibrate" / "build"
WHEELHOUSE_DATASET = "metric/gemma-4-developer-agent-wheelhouse"
ACCELERATOR = "NvidiaL4"
POLL_SECONDS = 60

SCRIPT = r'''"""{exp_id} を {evalset} で逐次に評価する（scripts/calibrate_kaggle.py が生成）。"""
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


# 採点機と同じ 4xL4 でなければ測る意味がないので、セットアップの前に止める
gpus = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True).stdout.split("\n")
gpus = [g for g in gpus if g.strip()]
print("GPU:", gpus, flush=True)
if len(gpus) != 4 or not all("L4" in g for g in gpus):
    sys.exit(f"4xL4 ではない: {{gpus}}")

Path("/tmp/repo.bundle").write_bytes(base64.b64decode(BUNDLE))
subprocess.run(["git", "clone", "-q", "-b", "main", "/tmp/repo.bundle", str(REPO)], check=True)

# 付けた入力を、setup_gpu.sh と fetch_data.py が期待する場所へリンクする（コピーすると数 GB を書くため）
inputs = Path("/kaggle/input")
data_root = next(p for p in inputs.rglob("snapshots") if p.is_dir()).parent
sh(f"mkdir -p data && cp -as {{data_root}}/. data/ && touch data/.g4da-dataset")
wheels = sorted({{p.parent for p in inputs.rglob("vllm-*.whl")}})
sh(f"mkdir -p vendor/wheelhouse && ln -sf {{wheels[0]}}/*.whl vendor/wheelhouse/")
sh("find data vendor -name '._*' -delete")
os.environ["PATH"] = f"{{Path.home()}}/.local/bin:" + os.environ["PATH"]
sh("bash scripts/setup_gpu.sh")
sh("uv run --no-sync python scripts/fetch_data.py --evalset {evalset}")
sh("uv run --no-sync python scripts/fetch_model.py")
code = subprocess.run(
    "uv run --no-sync python scripts/eval.py --exp {exp_id} --evalset {evalset} --platform kaggle --concurrency 1",
    shell=True, cwd=REPO,
).returncode
OUT.mkdir(parents=True, exist_ok=True)
exp = REPO / "experiments" / "{exp_id}"
subprocess.run(f"tar czf {{OUT}}/{exp_id}.tgz -C {{exp}} results.json records runs", shell=True, check=False)
print("eval exit code", code)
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
    status = subprocess.run(
        [
            "git",
            "status",
            "--porcelain",
            "--",
            "src",
            "scripts",
            "pyproject.toml",
            "uv.lock",
            f"experiments/{args.exp}/agent",
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=PROJECT_ROOT,
    ).stdout
    if status.strip():
        sys.exit("未コミットの変更がある。コミットしてから push する（ノートには main の HEAD を送る）")
    with tempfile.TemporaryDirectory() as td:
        bundle = Path(td) / "repo.bundle"
        subprocess.run(
            ["git", "bundle", "create", str(bundle), "main"], check=True, capture_output=True, cwd=PROJECT_ROOT
        )
        data = base64.b64encode(bundle.read_bytes()).decode()
    user = username()
    if BUILD_DIR.exists():
        shutil.rmtree(BUILD_DIR)
    BUILD_DIR.mkdir(parents=True)
    (BUILD_DIR / "calibrate.py").write_text(SCRIPT.format(exp_id=args.exp, evalset=args.evalset, bundle=data))
    meta = {
        "id": f"{user}/{KERNEL_SLUG}",
        "title": KERNEL_SLUG,
        "code_file": "calibrate.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": True,
        "enable_internet": True,
        "dataset_sources": [DATA_DATASET, WHEELHOUSE_DATASET],
        "model_sources": [KAGGLE_MODEL_HANDLE],
        "competition_sources": [],
        "kernel_sources": [],
    }
    (BUILD_DIR / "kernel-metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    res = kaggle("kernels", "push", "-p", str(BUILD_DIR), "--accelerator", args.accelerator, check=False)
    print((res.stdout + res.stderr).strip())
    if res.returncode != 0:
        sys.exit(1)


def status(_args):
    print(kaggle("kernels", "status", f"{username()}/{KERNEL_SLUG}", check=False).stdout.strip())


def fetch(args):
    ref = f"{username()}/{KERNEL_SLUG}"
    with tempfile.TemporaryDirectory() as td:
        res = kaggle("kernels", "output", ref, "-p", td, check=False)
        print((res.stdout + res.stderr).strip()[-2000:])
        archive = next(Path(td).rglob(f"{args.exp}.tgz"), None)
        if archive is None:
            sys.exit("出力に結果の tgz がない。ノートのログを確かめる")
        exp_dir = EXPERIMENTS_DIR / args.exp
        with tarfile.open(archive) as tar:
            tar.extractall(exp_dir, filter="data")
    print(f"{exp_dir} に取り込んだ")


def wait(_args):
    ref = f"{username()}/{KERNEL_SLUG}"
    while True:
        out = kaggle("kernels", "status", ref, check=False).stdout.lower()
        print(time.strftime("%H:%M"), out.strip(), flush=True)
        if any(s in out for s in ("complete", "error", "cancel")):
            return
        time.sleep(POLL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("push")
    p.add_argument("--exp", required=True)
    p.add_argument("--evalset", default="dev30_v1")
    p.add_argument("--accelerator", default=ACCELERATOR)
    p.set_defaults(func=push)
    for name, func in (("status", status), ("wait", wait)):
        sub.add_parser(name).set_defaults(func=func)
    f = sub.add_parser("fetch")
    f.add_argument("--exp", required=True)
    f.set_defaults(func=fetch)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
