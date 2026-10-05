"""SWE-rebench の OpenHands の記録を、このエージェントのツールと応答の形に変換して、LoRA の学習データ（JSONL）にする。

入力: nebius/SWE-rebench-openhands-trajectories（CC-BY-4.0、Qwen3-Coder-480B で生成）の trajectories.parquet
出力: 1 行 1 記録の {"instance_id", "repo", "messages": [...], "tools": [...]}（OpenAI のチャット形式）

選ぶ記録: 解決した（resolved=1）、評価に使うリポジトリ以外、こちらのツールに直して呼び出しが --max-calls 回以内、
変換できない操作（insert・undo_edit）を含まない。1 タスクから短い順に --per-instance 件まで。

変換の規則:
- システムプロンプトと最初の依頼文は、採点側が実際に渡す形（評価の trace から取った型）に差し替える
- execute_bash → run_command、str_replace_editor の view（ファイル）→ read_file、view（ディレクトリ）→ run_command の find、
  str_replace → edit_file、create → write_file、finish → submit_patch。think の中身は直前の応答の本文に足し、task_tracker は捨てる
- ツールを呼ぶ応答の本文は思考（reasoning_content）として持たせる。採点時の Gemma は短い思考のあとにツールを呼び、本文は空のため。
  本文のままだと、Gemma のテンプレートはそれをツールの結果の後ろに描き、結果を見てから書いたことになる
- ツールの結果は採点側と同じ JSON（{"status": "ok", ...} / {"status": "error", ...}）に直し、長いものは切り詰める
- 最終パッチに入らないルート直下の作業用スクリプトは /tmp に置いたことにする（/workspace に置くとパッチに混ざるため）
"""

import argparse
import difflib
import json
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

EVAL_REPOS = ("fastapi/", "textualize/rich", "psf/requests", "encode/httpx")
UPLOADED = re.compile(r"<uploaded_files>\s*(/workspace/[^\s<]+)")
ISSUE = re.compile(r"<issue_description>\s*(.*?)\s*</issue_description>", re.DOTALL)
BASH_FOOTER = re.compile(
    r"\n?\[(The command completed with exit code (-?\d+)\.|Current working directory: [^\]]*|Python interpreter: [^\]]*|Command finished with exit code -?\d+)\]"
)
CAT_N_HEAD = re.compile(r"^Here's the result of running `cat -n` on (\S+?):\n", re.DOTALL)
CAT_N_LINE = re.compile(r"^\s*(\d+)\t(.*)$")
DIFF_FILE = re.compile(r"^\+\+\+ b/(\S+)", re.MULTILINE)
PHASE_HEADING = re.compile(r"^#+[ \t]*Phase \d+[^\n]*\n?", re.MULTILINE | re.IGNORECASE)
CMD_CHARS = 900
FILE_CHARS = 1600
TEXT_CHARS = 800


def clip(text, limit):
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    return text[:head] + f"\n... [{len(text) - limit} characters truncated] ...\n" + text[-(limit - head) :]


def ok(**kw):
    return json.dumps({"status": "ok", **kw}, ensure_ascii=False)


def err(error_type, message, details=None):
    data = {"status": "error", "error_type": error_type, "error_message": message}
    if details is not None:
        data["details"] = details
    return json.dumps(data, ensure_ascii=False)


def tool_declarations():
    """採点側のツールの宣言（ADK が関数の型と docstring から作るもの）。ctx は採点側が差し込むので除く。"""
    from google.adk.tools import FunctionTool
    from swegemma.tools import execution, workspace

    out = []
    for f in (
        execution.run_command,
        workspace.read_file,
        workspace.edit_file,
        workspace.write_file,
        execution.get_status,
        execution.submit_patch,
    ):
        d = FunctionTool(f)._get_declaration().model_dump(exclude_none=True)
        params = d["parameters"]
        params["properties"].pop("ctx", None)
        params["required"] = [r for r in params.get("required", []) if r != "ctx"]
        desc = re.sub(r"\n\s*ctx: Context instance\.", "", d["description"])

        def lower(schema):
            if isinstance(schema, dict):
                return {k: (v.lower() if k == "type" else lower(v)) for k, v in schema.items()}
            return schema

        out.append(
            {"type": "function", "function": {"name": d["name"], "description": desc, "parameters": lower(params)}}
        )
    return out


class Converter:
    def __init__(self, prefix, scratch):
        self.prefix = prefix.rstrip("/")
        self.scratch = scratch  # 作業用スクリプトのルート直下の名前 → /tmp のパス

    def rel(self, path):
        path = path.replace(self.prefix + "/", "").replace(self.prefix, ".")
        return self.scratch.get(path, path)

    def text(self, s):
        s = (s or "").replace(self.prefix, "/workspace")
        for name, tmp in self.scratch.items():
            s = re.sub(rf"(?<![\w/]){re.escape(name)}\b", tmp, s)
        return s

    def command(self, cmd):
        cmd = self.text(cmd)
        return re.sub(r"^cd /workspace\s*&&\s*", "", cmd.strip())

    def bash_result(self, cmd, content):
        m = re.search(r"exit code (-?\d+)", content)
        code = int(m.group(1)) if m else 0
        out = BASH_FOOTER.sub("", content).strip("\n")
        first, _, rest = out.partition("\n")
        if first.strip() and first.strip() in (cmd.strip(), self.text(cmd).strip()):
            out = rest
        out = clip(self.text(out), CMD_CHARS)
        if code == 0:
            return ok(stdout=out, stderr="", exit_code=0)
        if code == -1 or "timed out" in content.lower():
            return err("TimeoutExceeded", "Command timed out")
        return err("CommandError", out, {"stdout": out, "stderr": "", "exit_code": code})


def convert(row, user_template, system_prompt, max_calls):
    """1 件の記録を変換する。変換できない記録は (None, 理由) を返す。"""
    traj = row["trajectory"]
    user0 = next((m["content"] for m in traj if m["role"] == "user"), "")
    m_dir, m_issue = UPLOADED.search(user0), ISSUE.search(user0)
    if not (m_dir and m_issue):
        return None, "no_issue"
    patch_files = set(DIFF_FILE.findall(row["model_patch"] or ""))
    # 最終パッチに入らないルート直下の .py を作っていたら作業用とみなし、/tmp に置いたことにする
    scratch = {}
    for m in traj:
        for tc in m.get("tool_calls") or []:
            if tc["function"]["name"] != "str_replace_editor":
                continue
            a = json.loads(tc["function"]["arguments"] or "{}")
            if a.get("command") == "create":
                rel = a.get("path", "").replace(m_dir.group(1).rstrip("/") + "/", "")
                if "/" not in rel and rel.endswith(".py") and rel not in patch_files:
                    scratch[rel] = f"/tmp/{rel}"
    cv = Converter(m_dir.group(1), scratch)

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_template.format(repo=row["repo"], problem_statement=m_issue.group(1).strip())},
    ]
    results = {m["tool_call_id"]: m for m in traj if m["role"] == "tool"}
    calls = 0
    for m in traj:
        if m["role"] != "assistant":
            continue
        # OpenHands のプロンプトが求めた「## Phase N. ...」の見出しは、こちらのプロンプトにはない段取りなので消す
        text = PHASE_HEADING.sub("", cv.text(m["content"] or "")).strip()
        new_calls, new_results = [], []
        for tc in m.get("tool_calls") or []:
            name = tc["function"]["name"]
            try:
                a = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                return None, "bad_args"
            res = (results.get(tc["id"]) or {}).get("content") or ""
            if name == "think":
                text = (text + "\n\n" + cv.text(a.get("thought", ""))).strip()
                continue
            if name == "task_tracker":
                continue
            if name == "execute_bash":
                cmd = cv.command(a.get("command", ""))
                if not cmd:
                    continue
                call, out = ("run_command", {"command": cmd}), cv.bash_result(a.get("command", ""), res)
            elif name == "str_replace_editor":
                sub, path = a.get("command"), cv.rel(a.get("path", ""))
                if sub == "view":
                    head = CAT_N_HEAD.match(res)
                    if head:
                        rows = [CAT_N_LINE.match(line) for line in res[head.end() :].splitlines()]
                        rows = [r for r in rows if r]
                        if not rows:
                            return None, "empty_view"
                        start, end = int(rows[0].group(1)), int(rows[-1].group(1))
                        content = clip("\n".join(r.group(2) for r in rows), FILE_CHARS)
                        args = {"filepath": path}
                        if a.get("view_range"):
                            args.update(start_line=start, end_line=end)
                        call = ("read_file", args)
                        out = ok(
                            filepath=path,
                            content=content,
                            start_line=start,
                            end_line=end,
                            total_lines=end,
                            is_truncated=len(content) < sum(len(r.group(2)) + 1 for r in rows) - 1,
                        )
                    else:
                        target = path if path not in (".", "") else "."
                        cmd = f"find {target} -maxdepth 2 -not -path '*/.*' | head -100"
                        listing = "\n".join(cv.rel(line.strip()) for line in res.splitlines()[1:] if line.strip())
                        call, out = (
                            ("run_command", {"command": cmd}),
                            ok(stdout=clip(listing, CMD_CHARS), stderr="", exit_code=0),
                        )
                elif sub == "str_replace":
                    old, new = a.get("old_str", ""), a.get("new_str", "")
                    call = ("edit_file", {"filepath": path, "old_string": old, "new_string": new})
                    if "has been edited" in res:
                        diff = "".join(
                            difflib.unified_diff(
                                old.splitlines(True), new.splitlines(True), f"a/{path}", f"b/{path}", n=1
                            )
                        )
                        out = ok(
                            filepath=path,
                            occurrences=1,
                            strategy="exact",
                            diff=clip(diff, CMD_CHARS),
                            is_truncated=False,
                        )
                    else:
                        out = err("FileEditError", clip(cv.text(res), 600))
                elif sub == "create":
                    content = a.get("file_text", "")
                    call, out = (
                        ("write_file", {"filepath": path, "content": content}),
                        ok(filepath=path, size=len(content)),
                    )
                else:
                    return None, f"editor_{sub}"
            elif name == "finish":
                patch = row["model_patch"] or ""
                new_calls.append(("submit_patch", {}))
                new_results.append(ok(patch_size=len(patch), files_changed=patch.count("diff --git")))
                calls += 1
                final_text = cv.text(a.get("message", "")).strip() or "I have fixed the issue and submitted the patch."
                messages.append(_assistant(text, new_calls))
                messages.extend(_tools(new_calls, new_results, len(messages)))
                messages.append({"role": "assistant", "content": clip(final_text, 600)})
                return (messages, calls), None
            else:
                return None, f"tool_{name}"
            new_calls.append(call)
            new_results.append(out)
            calls += 1
        if not new_calls:
            # think だけの応答は、次の応答の本文に回す代わりに捨てる（ツールのない応答は会話を終わらせるため）
            continue
        messages.append(_assistant(text, new_calls))
        messages.extend(_tools(new_calls, new_results, len(messages)))
        if calls > max_calls:
            return None, "too_many_calls"
    return None, "no_finish"


def _assistant(text, calls):
    return {
        "role": "assistant",
        "content": "",
        "reasoning_content": clip(text, TEXT_CHARS),
        "tool_calls": [
            {
                "id": f"call_{i}",
                "type": "function",
                "function": {"name": n, "arguments": a},
            }
            for i, (n, a) in enumerate(calls)
        ],
    }


def _tools(calls, results, base):
    return [
        {"role": "tool", "tool_call_id": f"call_{i}", "name": n, "content": r}
        for i, ((n, _), r) in enumerate(zip(calls, results, strict=True))
    ]


EDIT_TOOLS = ("edit_file", "write_file")


def trim_verification(messages):
    """最後のソースの編集（/tmp 以外への edit_file・write_file）のあとの確認の段を切り落とし、すぐ提出につなぐ（B'）。

    exp013 では、お手本が直したあとにテストを何度も走らせる段取りを覚え、4.5 分・40 回の予算を使い切った。
    探す・直すの動きは残し、締め（submit_patch とその結果、最後の発言）はそのまま付け直す。
    """
    last = None
    for i, m in enumerate(messages):
        for tc in m.get("tool_calls") or []:
            name, a = tc["function"]["name"], tc["function"]["arguments"]
            if name in EDIT_TOOLS and not str(a.get("filepath", "")).startswith("/tmp"):
                last = i
    if last is None:
        return None
    end = last + 1
    while end < len(messages) and messages[end]["role"] == "tool":
        end += 1
    tail = messages[-3:]  # 提出の呼び出し、その結果、最後の発言
    if end >= len(messages) - 3:
        return messages
    return messages[:end] + tail


def count_pytest(messages):
    return sum(
        1
        for m in messages
        for tc in (m.get("tool_calls") or [])
        if tc["function"]["name"] == "run_command" and "pytest" in json.dumps(tc["function"]["arguments"])
    )


def count_calls(messages):
    return sum(len(m.get("tool_calls") or []) for m in messages if m["role"] == "assistant")


def main():
    import pyarrow.parquet as pq

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", default="data/external/swe_rebench_oh/trajectories.parquet")
    parser.add_argument("--templates", default="data/external/swe_rebench_oh")
    parser.add_argument("--output", default="data/external/swe_rebench_oh/sft_v2.jsonl")
    parser.add_argument("--max-calls", type=int, default=35)
    parser.add_argument("--per-instance", type=int, default=3)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--trim-verification", action="store_true", help="最後の編集のあとの確認の段を切り落とす（B'）")
    parser.add_argument(
        "--max-pytest", type=int, help="pytest を走らせる呼び出しの回数の上限（B' でテストを何度も走らせる癖を除く）"
    )
    args = parser.parse_args()
    tdir = Path(args.templates)
    user_template = (tdir / "user_template.txt").read_text()
    # 評価の trace から取った型の末尾には、そのタスクのリポジトリの木（Workspace Layout）とグラフのツールの説明が入っている。
    # 学習の記録には当てはまらないので落とす
    user_template = user_template.split("## Code Intelligence Tools")[0].rstrip() + "\n"
    system_prompt = (tdir / "system_prompt.txt").read_text()
    tools = tool_declarations()

    by_instance = defaultdict(list)
    reasons = Counter()
    pf = pq.ParquetFile(args.input)
    for i in range(pf.num_row_groups):
        for row in pf.read_row_group(
            i, columns=["instance_id", "repo", "trajectory", "resolved", "model_patch"]
        ).to_pylist():
            if row["resolved"] != 1:
                continue
            if row["repo"].lower().startswith(EVAL_REPOS):
                reasons["eval_repo"] += 1
                continue
            # 切り落とす場合は、元の記録の回数では絞らず、切り落とした後の回数で絞る
            got, why = convert(row, user_template, system_prompt, 80 if args.trim_verification else args.max_calls)
            if got is None:
                reasons[why] += 1
                continue
            messages, calls = got
            if args.trim_verification:
                messages = trim_verification(messages)
                if messages is None:
                    reasons["no_source_edit"] += 1
                    continue
                calls = count_calls(messages)
                if calls > args.max_calls:
                    reasons["too_many_calls_after_trim"] += 1
                    continue
            if args.max_pytest is not None and count_pytest(messages) > args.max_pytest:
                reasons["too_many_pytest"] += 1
                continue
            by_instance[row["instance_id"]].append((calls, row["repo"], messages))
            reasons["ok"] += 1

    random.seed(args.seed)
    out = Path(args.output)
    kept, call_counts = 0, []
    with out.open("w") as f:
        for iid, items in sorted(by_instance.items()):
            for calls, repo, messages in sorted(items, key=lambda x: x[0])[: args.per_instance]:
                f.write(
                    json.dumps(
                        {"instance_id": iid, "repo": repo, "messages": messages, "tools": tools}, ensure_ascii=False
                    )
                    + "\n"
                )
                kept += 1
                call_counts.append(calls)
    call_counts.sort()
    print(f"変換できた記録 {reasons['ok']}、書き出した記録 {kept}（タスク {len(by_instance)}）→ {out}")
    print("除いた理由:", dict(reasons.most_common()))
    if call_counts:
        print("呼び出し回数 p25/50/75:", [call_counts[int(len(call_counts) * q)] for q in (0.25, 0.5, 0.75)])


if __name__ == "__main__":
    main()
