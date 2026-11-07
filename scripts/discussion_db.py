"""保存した議論を、読む用の平文と、問い合わせ用の SQLite にする。

text: data/discussions/<id>.json（fetch_discussions.py が保存）から HTML を外し、data/discussions/text/<id>.md に書く。
      要約するサブエージェントには、この平文だけを読ませる（HTML のまま読ませるとトークンが増える）。
build: data/discussions/digest/<id>.json（サブエージェントが書いた要約）と index.json を 1 行 1 topic にまとめ、
      data/discussions/digest.jsonl を作り直す。jq や grep で問い合わせる。
batches: 要約がまだない topic の id を、本文の長さで均した組に分けて出す。
"""

import argparse
import html
import json
import re

from src.paths import DATA_DIR

DIR = DATA_DIR / "discussions"
TEXT_DIR = DIR / "text"
DIGEST_DIR = DIR / "digest"
DB_PATH = DIR / "digest.jsonl"
TAG = re.compile(r"<[^>]+>")


def plain(content):
    text = re.sub(r"</(p|li|h\d|pre|tr)>|<br\s*/?>", "\n", content or "")
    return html.unescape(TAG.sub("", text)).strip()


def index():
    return json.loads((DIR / "index.json").read_text(encoding="utf-8"))


def cmd_text():
    TEXT_DIR.mkdir(exist_ok=True)
    n = 0
    for t in index():
        src = DIR / f"{t['id']}.json"
        if not src.exists():
            continue
        msgs = json.loads(src.read_text(encoding="utf-8"))
        parts = [f"# {t['title']}", f"id={t['id']} date={t['postDate'][:10]} votes={t['votes']} comments={t['commentCount']}", ""]
        for i, m in enumerate(msgs):
            head = "本文" if i == 0 else f"コメント {i}"
            parts.append(f"## {head}（{m.get('postDate', '')[:10]}、votes {m.get('votes', 0)}）\n{plain(m.get('content'))}\n")
        (TEXT_DIR / f"{t['id']}.md").write_text("\n".join(parts), encoding="utf-8")
        n += 1
    print(f"平文 {n} 件")


def cmd_batches(max_chars):
    done = {p.stem for p in DIGEST_DIR.glob("*.json")} if DIGEST_DIR.exists() else set()
    todo = [(p.stem, p.stat().st_size) for p in sorted(TEXT_DIR.glob("*.md")) if p.stem not in done]
    batches, cur, size = [], [], 0
    for tid, s in sorted(todo, key=lambda x: -x[1]):
        if cur and size + s > max_chars:
            batches.append(cur)
            cur, size = [], 0
        cur.append(tid)
        size += s
    if cur:
        batches.append(cur)
    print(json.dumps(batches))


def cmd_build():
    bad, lines = [], []
    for t in index():
        row = {"id": t["id"], "title": t["title"], "date": t["postDate"][:10], "votes": t["votes"], "comments": t["commentCount"]}
        src = DIR / f"{t['id']}.json"
        if src.exists():
            row["messages"] = [{"date": m.get("postDate", "")[:10], "votes": m.get("votes", 0), "text": plain(m.get("content"))}
                               for m in json.loads(src.read_text(encoding="utf-8"))]
        p = DIGEST_DIR / f"{t['id']}.json"
        if p.exists():
            try:
                row.update(json.loads(p.read_text(encoding="utf-8")))
            except json.JSONDecodeError as e:
                bad.append(f"{t['id']}: {e}")
        lines.append(json.dumps(row, ensure_ascii=False))
    DB_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    n = sum(1 for t in index() if (DIGEST_DIR / f"{t['id']}.json").exists())
    print(f"topics {len(lines)} 件、要約 {n} 件 → {DB_PATH}")
    for b in bad:
        print("  読めない要約", b)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["text", "batches", "build"])
    ap.add_argument("--max-chars", type=int, default=120_000)
    a = ap.parse_args()
    {"text": cmd_text, "build": cmd_build}.get(a.cmd, lambda: cmd_batches(a.max_chars))()


if __name__ == "__main__":
    main()
