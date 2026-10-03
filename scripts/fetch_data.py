"""評価セットに要る競技データを data/ に揃える。

既定はファイルごとの取得で、評価セットの snapshots・graphs・embeddings と、採点に要る共通のファイルだけを取る
（dev30 で約 4GB）。全体の zip（約 22GB）を取ると、Colab では取得と展開だけで 10〜20 分かかるため。
Kaggle API のレート制限（429）に当たったときは待って取り直す。--mode zip で全体の zip からの展開に戻せる。
"""

import argparse
import subprocess
import sys
import time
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


# ファイルごとの取得で共通に要るもの。subprocess のサンドボックスは wheels/ から作業ディレクトリのパッケージを入れる
PER_FILE_COMMON = ["tasks.jsonl", "sandbox/setup.py"]
PER_FILE_COMMON_DIRS = ["wheels/"]
RETRY_WAITS = [10, 30, 60, 120]


def with_retry(fn, *args):
    for wait in [*RETRY_WAITS, None]:
        try:
            return fn(*args)
        except Exception as e:
            if wait is None or "429" not in str(e):
                raise
            print(f"レート制限のため {wait} 秒待つ", flush=True)
            time.sleep(wait)


def list_files(api):
    names, token = [], None
    while True:
        res = with_retry(lambda t: api.competition_list_files(COMPETITION, page_token=t, page_size=200), token)
        names += [f.name for f in res.files]
        token = res.next_page_token
        if not token:
            return names


def download_files(names, dest):
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    todo = [n for n in names if not (Path(dest) / n).exists()]
    for i, name in enumerate(todo, 1):
        target = (Path(dest) / name).parent
        target.mkdir(parents=True, exist_ok=True)
        with_retry(lambda n, t: api.competition_download_file(COMPETITION, n, path=str(t), quiet=True), name, target)
        print(f"[{i}/{len(todo)}] {name}", flush=True)
    return api


def fetch_per_file(evalset, dest):
    from src.tasks import required_data_files

    # private データセットから展開済みなら、一覧の取得も含めて API を呼ばない
    if (Path(dest) / "tasks.jsonl").exists():
        members = required_data_files(load_evalset(evalset)["instance_ids"])
        if not missing(members, dest) and (Path(dest) / "wheels").is_dir():
            return members
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    all_names = list_files(api)
    common = PER_FILE_COMMON + [n for n in all_names if any(n.startswith(d) for d in PER_FILE_COMMON_DIRS)]
    download_files(common, dest)
    from src.tasks import required_data_files

    members = required_data_files(load_evalset(evalset)["instance_ids"])
    download_files(members, dest)
    return members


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
    parser.add_argument(
        "--mode", choices=["files", "zip"], default="files", help="ファイルごとに取るか、全体の zip から展開するか"
    )
    args = parser.parse_args()

    DATA_DIR.mkdir(exist_ok=True)
    if args.mode == "files":
        try:
            members = fetch_per_file(args.evalset, DATA_DIR)
        # G4 を複数台で同時に回すと、ファイルごとの取得がレート制限を超えることがある。待っても通らなければ、
        # API 1 回で済む全体の zip に切り替える。止めると確保済みの G4 の時間が無駄になるため
        except Exception as e:
            if "429" not in str(e):
                raise
            print("レート制限が続くため、全体の zip に切り替える", flush=True)
        else:
            still = missing(members, DATA_DIR)
            if still:
                sys.exit(f"取得しても足りない: {still[:5]}")
            print(f"{args.evalset} に要る競技データは揃っている（{len(members)} 個）")
            return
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
