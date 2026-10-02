"""実験の submission.zip を Kaggle に提出する。人間の指示があるときだけ実行する。

この競技は code competition で、ノートブックの出力の /kaggle/working/submission.zip が提出物になる。
zip を base64 で埋め込んだ CPU 用の private ノートを push し、完了したらその版を提出する。
"""

import argparse
import base64
import hashlib
import json
import re
import subprocess
import sys
import time

from src.bundle import bundle_sha256
from src.paths import AGENT_DIR, BUNDLE_FILE, COMPETITION, EXPERIMENTS_DIR, PROJECT_ROOT

KERNEL_SLUG = "g4da-submit"
BUILD_DIR = PROJECT_ROOT / "kaggle" / "submit" / "build"
# ノートのソースに埋め込める大きさの目安。LoRA を同梱すると超えるため、そのときは private データセット経由にする（未実装）
MAX_EMBED_BYTES = 20 * 1024 * 1024
POLL_SECONDS = 20
KERNEL_TIMEOUT_SECONDS = 30 * 60

SCRIPT = '''"""{exp_id} の submission.zip を書き出す（scripts/submit.py が生成）。"""
import base64
import hashlib
from pathlib import Path

DATA = "{data}"
SHA256 = "{sha256}"

raw = base64.b64decode(DATA)
assert hashlib.sha256(raw).hexdigest() == SHA256, "埋め込んだ zip が壊れている"
out = Path("/kaggle/working/submission.zip")
out.write_bytes(raw)
print(out, len(raw), SHA256)
'''


def kaggle(*args, check=True):
    return subprocess.run(["kaggle", *args], capture_output=True, text=True, check=check)


def username():
    out = kaggle("config", "view").stdout
    m = re.search(r"username:\s*(\S+)", out)
    if not m or m.group(1) == "None":
        sys.exit("Kaggle のユーザー名が分からない。kaggle config view を確かめる")
    return m.group(1)


def build_kernel(exp_id, zip_bytes, user):
    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(zip_bytes).hexdigest()
    script = SCRIPT.format(exp_id=exp_id, data=base64.b64encode(zip_bytes).decode(), sha256=sha)
    (BUILD_DIR / "submit.py").write_text(script)
    metadata = {
        "id": f"{user}/{KERNEL_SLUG}",
        "title": KERNEL_SLUG,
        "code_file": "submit.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": False,
        "enable_tpu": False,
        # code competition の提出ノートはインターネットを切っておく必要がある
        "enable_internet": False,
        "competition_sources": [COMPETITION],
        "dataset_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }
    (BUILD_DIR / "kernel-metadata.json").write_text(json.dumps(metadata, indent=2) + "\n")
    return sha


def wait_kernel(ref):
    started = time.monotonic()
    while time.monotonic() - started < KERNEL_TIMEOUT_SECONDS:
        status = kaggle("kernels", "status", ref).stdout.lower()
        if "complete" in status:
            return
        if "error" in status or "cancel" in status:
            sys.exit(f"ノートの実行が失敗した: {status.strip()}")
        time.sleep(POLL_SECONDS)
    sys.exit("ノートの実行が終わらない")


def main():
    parser = argparse.ArgumentParser(description="実験の submission.zip を Kaggle に提出する")
    parser.add_argument("--exp", required=True)
    parser.add_argument("--dry-run", action="store_true", help="提出用ノートを作るだけで、push も提出もしない")
    parser.add_argument("--yes", action="store_true", help="確認を省く")
    args = parser.parse_args()

    exp_dir = EXPERIMENTS_DIR / args.exp
    zip_path = exp_dir / BUNDLE_FILE
    # 提出の直前に作り直すと、検査を通っていない中身が混ざりうるため、make bundle の結果だけを使う
    if not zip_path.exists():
        sys.exit(f"{zip_path} がない。make bundle EXP={args.exp} で作る")
    zip_bytes = zip_path.read_bytes()
    if len(zip_bytes) > MAX_EMBED_BYTES:
        sys.exit(f"zip が {len(zip_bytes) / 2**20:.1f} MiB あり、ノートに埋め込めない（データセット経由は未実装）")

    user = username()
    zip_sha = build_kernel(args.exp, zip_bytes, user)
    message = f"{args.exp} {bundle_sha256(exp_dir / AGENT_DIR)[:8]}"
    print(f"提出用ノートを {BUILD_DIR} に作った（zip sha256 {zip_sha}）。メッセージ: {message}")
    if args.dry_run:
        return
    if not args.yes and input(f"{COMPETITION} に {args.exp} を提出する（1 日 1 回）。よければ yes: ").strip() != "yes":
        sys.exit("提出を取りやめた")

    out = kaggle("kernels", "push", "-p", str(BUILD_DIR)).stdout
    print(out.strip())
    m = re.search(r"version (\d+)", out, re.IGNORECASE)
    if not m:
        sys.exit("push したノートの版が分からない")
    ref = f"{user}/{KERNEL_SLUG}"
    wait_kernel(ref)
    result = kaggle(
        "competitions", "submit", COMPETITION, "-k", ref, "-v", m.group(1), "-f", BUNDLE_FILE, "-m", message
    )
    print(result.stdout.strip())


if __name__ == "__main__":
    main()
