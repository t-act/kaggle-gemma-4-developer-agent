"""評価セットに要る競技データを data/ に揃える。

足りないものがあれば、競技データ全体の zip（約 22GB）を 1 回の API 呼び出しで取得し、要るものだけを展開する。
ファイルごとに取得しないのは、wheels/ だけで 124 個あり、Kaggle API のレート制限（429）に当たるため。
"""

import argparse
import subprocess
import sys
import zipfile
from pathlib import Path

from src.evalsets import load_evalset
from src.paths import COMPETITION, DATA_DIR

# 評価セットに依らず要るもの。ディレクトリは末尾の / で表す
COMMON_MEMBERS = ["tasks.jsonl", "HARNESS_README.md", "sandbox/", "docker/", "wheels/", "sample_submission/"]


def wanted(name, members):
    return any(name == m or (m.endswith("/") and name.startswith(m)) for m in members)


def extract(zip_path, members, dest):
    """members に当たり、dest にまだない通常ファイルだけを展開し、展開した数を返す。"""
    count = 0
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir() or not wanted(info.filename, members):
                continue
            if (Path(dest) / info.filename).exists():
                continue
            zf.extract(info, dest)
            count += 1
    return count


def missing(members, dest):
    return [m for m in members if not m.endswith("/") and not (Path(dest) / m).exists()] + [
        m for m in members if m.endswith("/") and not (Path(dest) / m).is_dir()
    ]


def download_zip(dest):
    subprocess.run(["kaggle", "competitions", "download", "-c", COMPETITION, "-p", str(dest)], check=True)
    return Path(dest) / f"{COMPETITION}.zip"


def main():
    parser = argparse.ArgumentParser(description="評価セットに要る競技データを data/ に展開する")
    parser.add_argument("--evalset", required=True, help="例: smoke3_v1")
    parser.add_argument("--zip", type=Path, help="取得済みの競技データの zip。既定は data/<competition>.zip")
    parser.add_argument(
        "--delete-zip", action="store_true", help="展開後に zip を消す（同じセッションで別の評価セットを使うなら残す）"
    )
    args = parser.parse_args()

    DATA_DIR.mkdir(exist_ok=True)
    zip_path = args.zip or DATA_DIR / f"{COMPETITION}.zip"
    # tasks.jsonl がないと評価セットのタスクの base_commit を引けないため、まず共通部分を揃える
    if missing(COMMON_MEMBERS, DATA_DIR) and not zip_path.exists():
        zip_path = download_zip(DATA_DIR)
    if zip_path.exists():
        extract(zip_path, COMMON_MEMBERS, DATA_DIR)

    from src.tasks import required_data_files

    members = required_data_files(load_evalset(args.evalset)["instance_ids"])
    todo = missing(members, DATA_DIR)
    if todo:
        if not zip_path.exists():
            zip_path = download_zip(DATA_DIR)
        n = extract(zip_path, members, DATA_DIR)
        print(f"{n} 個のファイルを展開した")
    still = missing(members, DATA_DIR)
    if still:
        sys.exit(f"展開しても足りない: {still[:5]}")
    print(f"{args.evalset} に要る競技データは揃っている（{len(members)} 個）")
    if args.delete_zip and zip_path.exists():
        zip_path.unlink()


if __name__ == "__main__":
    main()
