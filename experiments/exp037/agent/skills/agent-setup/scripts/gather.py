"""issue の語から、直す場所と期待する振る舞いの手がかりを集めて短く出す。

引数は issue のタイトルとコード上の名前（関数、クラス、メソッド、オプション、エラーの文言）。
出すもの: 候補のファイル（語が多く当たる順）、名前の定義の本体、その名前を使う既存のテスト、隣の関数の要約。
前段の setup が最後の答えとしてこの出力をそのまま返し、solver の指示文に差し込まれる（output_key）。
写すのに生成の時間がかかるため、出力は MAX_CHARS に収める。標準ライブラリだけで書く。
"""

import os
import re
import subprocess
import sys
from pathlib import Path

MAX_CHARS = 3200
# cv19 で上限を 1〜6 件で比べ、正解の関数に触れるコミットが入るタスクは 4 件で頭打ちになった（3, 5, 6, 7, 7, 7）
MAX_COMMITS = 4
MAX_FILES = 5
MAX_DEFS = 2
DEF_LINES = 25
MAX_TEST_HITS = 4
TEST_PARTS = {"tests", "test", "testing"}
NON_SOURCE_PARTS = {"docs", "docs_src", "doc", "examples", "example", "benchmarks", "scripts"}
# 英語の機能語と、PR のタイトルによく出る動詞。どのリポジトリでも手がかりにならない
STOP = set(
    "a an the and or of to in on for with without from by is are be not no when if into onto as at it its this that"
    " fix fixed fixes fixing add added adds support allow make use bug issue error errors problem handle handling"
    " should does do can cannot correct correctly properly wrong instead".split()
)


def find_repo():
    """skill のスクリプトは ADK が一時ディレクトリに chdir してから走らせるため、/workspace を決め打ちにせず探す。

    探し方は robust-edit（Apache 2.0、Kaggle の議論 747923）の setup.py に倣う。subprocess のサンドボックスでは
    リポジトリが一時ディレクトリにあり、ADK の包みの関数が元の cwd を _orig_cwd に持っている。
    """
    candidates = [Path("/workspace")]
    frame = sys._getframe()
    while frame is not None:
        if "_orig_cwd" in frame.f_locals:
            candidates.append(Path(frame.f_locals["_orig_cwd"]))
            break
        frame = frame.f_back
    try:
        candidates.append(Path(os.readlink(f"/proc/{os.getppid()}/cwd")))
    except OSError:
        pass
    if os.environ.get("HOME"):
        candidates.append(Path(os.environ["HOME"]))
    candidates.append(Path.cwd())
    return next((c for c in candidates if (c / ".git").is_dir()), None)


def git(repo, *args):
    r = subprocess.run(["git", "-c", "safe.directory=*", *args], cwd=repo, capture_output=True, text=True)
    return r.stdout


def is_test(path):
    parts = Path(path).parts
    name = parts[-1]
    return any(p in TEST_PARTS for p in parts[:-1]) or name.startswith("test_") or name.endswith("_test.py")


def is_source(path):
    """docs や examples の見本のコードは、直す場所の候補にしない。"""
    return not is_test(path) and not any(p in NON_SOURCE_PARTS for p in Path(path).parts[:-1])


def terms(text):
    """コード上の名前を優先し、タイトルの語からも snake_case と CamelCase の組み合わせを作る。"""
    names = []
    for tok in re.findall(r"[A-Za-z_][\w.]*\w|[A-Za-z_]", text):
        for part in tok.split("."):
            if len(part) >= 3 and part.lower() not in STOP:
                names.append(part)
    words = [w for w in re.findall(r"[A-Za-z]+", text) if w.lower() not in STOP and len(w) >= 3]
    # タイトルが「split cells」のように名前を言い換えているとき、split_cells や SplitCells も探す
    for a, b in zip(words, words[1:]):
        names.append(f"{a.lower()}_{b.lower()}")
        names.append(a.capitalize() + b.capitalize())
    seen, out = set(), []
    for n in names:
        if n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out[:20]


def code_like(name):
    return "_" in name or any(c.isupper() for c in name[1:])


def candidate_files(repo, names):
    score = {}
    for n in names:
        hits = git(repo, "grep", "-c", "-w", "-I", "-e", n, "--", "*.py")
        weight = 3 if code_like(n) else 1
        for line in hits.splitlines():
            path, _, count = line.rpartition(":")
            if not path or not is_source(path):
                continue
            s = score.setdefault(path, [0, 0])
            s[0] += weight
            s[1] += int(count)
    ranked = sorted(score.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
    return [p for p, _ in ranked[:MAX_FILES]]


def definitions(repo, names):
    out = []
    # get や split のような一般の語は、どのリポジトリでも無関係な定義に当たるため探さない
    for n in [n for n in names if code_like(n)]:
        if len(out) >= MAX_DEFS:
            break
        # git grep -E は POSIX の正規表現で、\s や \b が使えない
        pat = rf"^[[:space:]]*(async[[:space:]]+)?(def|class)[[:space:]]+{re.escape(n)}([^A-Za-z0-9_]|$)"
        hits = git(repo, "grep", "-n", "-E", pat, "--", "*.py")
        for line in hits.splitlines():
            path, lineno, _ = line.split(":", 2)
            if not is_source(path):
                continue
            out.append((n, path, int(lineno)))
            break
    return out


def body(repo, path, lineno):
    lines = (repo / path).read_text(errors="replace").splitlines()
    start = lineno - 1
    indent = len(lines[start]) - len(lines[start].lstrip())
    end = start + 1
    while end < len(lines) and end - start < DEF_LINES:
        line = lines[end]
        if line.strip() and len(line) - len(line.lstrip()) <= indent and not line.lstrip().startswith(("@", ")")):
            break
        end += 1
    return "\n".join(f"{i + 1}: {lines[i]}" for i in range(start, end)), lines, indent


def neighbors(lines, lineno, indent):
    """同じ字下げの隣の関数の 1 行目と、docstring の 1 行目。直し方の流儀を合わせる手がかり。"""
    found = []
    pat = re.compile(rf"^\s{{{indent}}}(async\s+)?def\s+\w+")
    for direction in (-1, 1):
        i = lineno - 1 + direction
        while 0 <= i < len(lines) and len([f for f in found if f[2] == direction]) < 1:
            if pat.match(lines[i]):
                doc = ""
                for j in range(i + 1, min(i + 6, len(lines))):
                    s = lines[j].strip()
                    if s.startswith(('"""', "'''")):
                        doc = s.strip("\"' ")
                        break
                found.append((i + 1, lines[i].strip(), direction, doc))
            i += direction
    return found


def tests_using(repo, names):
    out = []
    for n in names:
        if not code_like(n):
            continue
        hits = git(repo, "grep", "-n", "-w", "-I", "-e", n, "--", "*.py")
        for line in hits.splitlines():
            path = line.split(":", 1)[0]
            if is_test(path):
                out.append(line[:160])
            if len(out) >= MAX_TEST_HITS:
                return out
    return out


def past_commits(repo, names, title, defs):
    """前に同じコードや同じ話題を直したコミット。タイトルだけの issue でも、似た修正の差分から症状と直し方の流儀が分かる。

    スナップショットには修正の直前までの履歴が丸ごと残っている（先の時点のコミットはない）。どのリポジトリでも同じ手順で引く。
    """
    # 日付は選ぶ材料にならないので出さない。ソースの .py を変えていないコミット（ドキュメントや翻訳）は直し方の参考にならないので除く
    fmt = ["--no-merges", "--format=%h %s", "-n", str(4 * MAX_COMMITS)]
    seen = set()

    def touches_source(h):
        files = git(repo, "show", "--name-only", "--format=", h).split()
        return any(f.endswith(".py") and is_source(f) for f in files)

    def collect(lines, why, out):
        for line in lines.splitlines():
            h = line.split(" ", 1)[0]
            if h and h not in seen and len(out) < MAX_COMMITS and touches_source(h):
                seen.add(h)
                out.append(f"{line}  ({why})")

    # 定義が見つかった名前を足したり消したりしたコミット（-S は文字列の出入りで探す）
    by_name = []
    for n, path, _ in defs:
        collect(git(repo, "log", *fmt, "-S", n, "--", path), f"changed {n}", by_name)
    # タイトルの語がすべて件名や本文に入るコミット。語が多すぎて当たらなければ、隣り合う 2 語で探す
    # 1 語だけで探すと、どのリポジトリでも関係のないコミットが多く当たるため、2 語以上そろうときだけ探す
    words = [w for w in re.findall(r"[A-Za-z_]{3,}", title) if w.lower() not in STOP]
    tries = [words] + [list(p) for p in zip(words, words[1:])] if len(words) >= 2 else []
    by_title = []
    for ws in tries:
        args = [a for w in ws for a in ("--grep", w)]
        collect(git(repo, "log", *fmt, "-i", "--all-match", *args), "title words: " + " ".join(ws), by_title)
    # 名前で当たるものだけで枠が埋まると、タイトルで当たる前の修正（例: fix split cells）が押し出されるため、交互に並べる
    merged = [c for pair in zip(by_title, by_name) for c in pair]
    longer = by_title if len(by_title) > len(by_name) else by_name
    merged += longer[min(len(by_title), len(by_name)):]
    return merged[:MAX_COMMITS]


def main(argv):
    repo = find_repo()
    if repo is None:
        print("issue-context: could not find the repository.")
        return
    names = terms(" ".join(argv))
    if not names:
        print("issue-context: no usable words in the arguments.")
        return
    parts = ["Candidate files (most issue words first): " + (", ".join(candidate_files(repo, names)) or "none")]
    # 定義の本体は長く、上限で切れやすい。期待する振る舞いの手がかりになるテストを先に出す
    tests = tests_using(repo, names)
    parts.append("Existing tests that use these names:\n" + ("\n".join(tests) if tests else "none"))
    defs = definitions(repo, names)
    # 定義の本体は長く上限で切れやすいので、履歴を先に出す
    commits = past_commits(repo, names, argv[0] if argv else "", defs)
    parts.append(
        "Past commits on these names or the title's topic (read the most relevant one with `git show <hash>`):\n"
        + ("\n".join(commits) if commits else "none")
    )
    for n, path, lineno in defs:
        text, lines, indent = body(repo, path, lineno)
        parts.append(f"Definition of {n} ({path}:{lineno}):\n{text}")
        near = neighbors(lines, lineno, indent)
        if near:
            parts.append("Neighbors: " + "; ".join(f"{p}:{ln} {sig}" + (f" -- {doc}" if doc else "")
                                                    for ln, sig, _, doc in near for p in [path]))
    out = "\n\n".join(parts)
    if len(out) > MAX_CHARS:
        out = out[:MAX_CHARS] + "\n...(cut)"
    print(out)


if __name__ == "__main__":
    main(sys.argv[1:])
