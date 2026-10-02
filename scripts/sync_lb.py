import csv
import io
import json
import subprocess

from src.paths import COMPETITION, EXPERIMENTS_DIR, RESULTS_FILE


def fetch_submissions():
    out = subprocess.run(
        ["kaggle", "competitions", "submissions", "-c", COMPETITION, "-v", "--page-size", "200"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    # CSV の前に案内文が出ることがあるため、description を含むヘッダ行から読む
    lines = out.splitlines()
    start = next((i for i, line in enumerate(lines) if "description" in line and "," in line), None)
    if start is None:
        return []
    return list(csv.DictReader(io.StringIO("\n".join(lines[start:]))))


def to_score(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def latest_scores(submissions):
    """説明文の先頭が実験 ID の採点済みの提出のうち、最新のものを実験ごとに返す。

    make submit は説明文を「<実験 ID> <agent/ の sha256 の先頭 8 文字>」にするため、先頭の語で突き合わせる。
    """
    latest = {}
    for s in sorted(submissions, key=lambda s: s.get("date", "")):
        if "COMPLETE" not in s.get("status", "").upper():
            continue
        words = (s.get("description") or "").split()
        if not words:
            continue
        latest[words[0]] = {
            "public": to_score(s.get("publicScore")),
            "private": to_score(s.get("privateScore")),
            "submitted_at": s.get("date") or None,
        }
    return latest


def main():
    scores = latest_scores(fetch_submissions())
    updated = 0
    for path in sorted(EXPERIMENTS_DIR.glob(f"*/{RESULTS_FILE}")):
        exp_id = path.parent.name
        if exp_id not in scores:
            continue
        results = json.loads(path.read_text())
        if results["lb"] == scores[exp_id]:
            continue
        print(f"{exp_id}: {results['lb']} -> {scores[exp_id]}")
        results["lb"] = scores[exp_id]
        path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n")
        updated += 1
    print(f"{updated} 件の lb を更新した（採点済みの提出 {len(scores)} 件）")


if __name__ == "__main__":
    main()
