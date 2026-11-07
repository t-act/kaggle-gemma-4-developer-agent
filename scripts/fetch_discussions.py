"""競技の Discussion（topic）を全件、コメントつきで data/discussions/ に保存する。

Kaggle CLI の公式コマンドだけを使う。topic の一覧は index.json に書き、コメント数が前回と同じで保存済みの topic は取り直さない。
--force で全件を取り直す。topic 単位の失敗は握りつぶさず、最後の要約に出す。
"""

import argparse
import json
import re
import subprocess
import time

from src.paths import COMPETITION, DATA_DIR

DISCUSSIONS_DIR = DATA_DIR / "discussions"
INDEX_PATH = DISCUSSIONS_DIR / "index.json"
SLEEP_SECONDS = 1
NEXT_TOKEN = re.compile(r"^Next Page Token = (\S+)\s*$", re.MULTILINE)


def run_cli(args):
    # check=False にして失敗を戻り値で扱う。stderr は失敗の理由として使う
    return subprocess.run(["uv", "run", "kaggle", *args], capture_output=True, text=True, check=False)


def json_part(text):
    """kaggle の版が古いと、stdout の先頭に警告の行が付く。JSON の始まりから返す。"""
    starts = [i for i in (text.find("["), text.find("{")) if i >= 0]
    return text[min(starts):] if starts else text


def first_line(text):
    return (text.strip().splitlines() or ["(no stderr)"])[0]


def list_topics():
    """全ページの topic を読む。ページの末尾には `Next Page Token = <token>` が出るので、それを次の --page-token に使う。"""
    topics = []
    token = None
    while True:
        args = ["competitions", "topics", "list", COMPETITION, "--format", "json"]
        if token:
            args += ["--page-token", token]
        res = run_cli(args)
        if res.returncode != 0:
            raise SystemExit(f"topic の一覧に失敗した: {first_line(res.stderr)}")
        match = NEXT_TOKEN.search(res.stdout)
        body = json_part(NEXT_TOKEN.sub("", res.stdout))
        topics += json.loads(body)
        if not match:
            return topics
        token = match.group(1)


def load_index():
    try:
        return {t["id"]: t for t in json.loads(INDEX_PATH.read_text(encoding="utf-8"))}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="保存済みの topic も取り直す")
    args = parser.parse_args()

    DISCUSSIONS_DIR.mkdir(parents=True, exist_ok=True)
    old_index = load_index()
    topics = list_topics()
    index = [
        {
            "id": t["id"],
            "title": t["title"],
            "authorName": t["authorName"],
            "commentCount": t["commentCount"],
            "votes": t["votes"],
            "postDate": t["postDate"],
        }
        for t in topics
    ]

    fetched, skipped, failed = 0, 0, []
    for topic in index:
        topic_id = topic["id"]
        path = DISCUSSIONS_DIR / f"{topic_id}.json"
        old = old_index.get(topic_id)
        if not args.force and path.exists() and old and old["commentCount"] == topic["commentCount"]:
            skipped += 1
            continue
        if fetched + len(failed) > 0:
            time.sleep(SLEEP_SECONDS)
        res = run_cli(["competitions", "topic-messages", COMPETITION, str(topic_id), "-n", "-1", "--format", "json"])
        if res.returncode != 0:
            failed.append((topic_id, first_line(res.stderr)))
            continue
        body = json_part(res.stdout)
        try:
            json.loads(body)
        except json.JSONDecodeError:
            failed.append((topic_id, "stdout が JSON ではない"))
            continue
        path.write_text(body, encoding="utf-8")
        fetched += 1

    # 取得に失敗した topic は前回のコメント数のまま残し、次の回に取り直させる
    failed_ids = {topic_id for topic_id, _ in failed}
    for topic in index:
        if topic["id"] in failed_ids:
            topic["commentCount"] = old_index.get(topic["id"], {}).get("commentCount", -1)
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"topic 一覧: {len(index)} 件")
    print(f"取得: {fetched} 件 / スキップ: {skipped} 件 / 失敗: {len(failed)} 件")
    for topic_id, reason in failed:
        print(f"  失敗 id={topic_id}: {reason}")


if __name__ == "__main__":
    main()
