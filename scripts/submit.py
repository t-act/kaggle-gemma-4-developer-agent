"""実験の submission.zip を Kaggle に提出する。人間の指示があるときだけ実行する。

既定は submission.zip の直接アップロード（kaggle competitions submit -f）。採点側の推論スクリプトが、
アップロードされた zip を展開して実行する（データの説明）。--via-kernel を付けると、zip を埋め込んだ CPU 用の
private ノートを push し、その出力を提出する予備の経路を使う。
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
    parser.add_argument("--dry-run", action="store_true", help="提出の準備だけで、push も提出もしない")
    parser.add_argument("--via-kernel", action="store_true", help="zip を埋め込んだノートの出力として提出する")
    parser.add_argument("--yes", action="store_true", help="確認を省く")
    args = parser.parse_args()

    exp_dir = EXPERIMENTS_DIR / args.exp
    zip_path = exp_dir / BUNDLE_FILE
    # 提出の直前に作り直すと、検査を通っていない中身が混ざりうるため、make bundle の結果だけを使う
    if not zip_path.exists():
        sys.exit(f"{zip_path} がない。make bundle EXP={args.exp} で作る")
    zip_bytes = zip_path.read_bytes()
    message = f"{args.exp} {bundle_sha256(exp_dir / AGENT_DIR)[:8]}"
    print(f"{zip_path}（{len(zip_bytes) / 1024:.1f} KiB）を提出する。メッセージ: {message}")
    if args.via_kernel:
        if len(zip_bytes) > MAX_EMBED_BYTES:
            sys.exit(f"zip が {len(zip_bytes) / 2**20:.1f} MiB あり、ノートに埋め込めない")
        user = username()
        print(f"提出用ノートを {BUILD_DIR} に作った（zip sha256 {build_kernel(args.exp, zip_bytes, user)}）")
    if args.dry_run:
        return
    if not args.yes and input(f"{COMPETITION} に {args.exp} を提出する（1 日 1 回）。よければ yes: ").strip() != "yes":
        sys.exit("提出を取りやめた")
    if not args.via_kernel:
        result = kaggle("competitions", "submit", COMPETITION, "-f", str(zip_path), "-m", message, check=False)
        print((result.stdout + result.stderr).strip())
        if result.returncode != 0 or "403" in result.stdout + result.stderr:
            sys.exit("提出が拒否された。アカウントの本人確認か、トークンの権限を確かめる")
        return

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
