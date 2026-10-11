"""Notion の configs データベースへ写すページを、各実験の agent/ から JSON で出す。

1 実験 1 ページ。プロパティに予算・サンプリング・構成の要点、本文に親からの差分と全ファイルを置く。
正本は repo の agent/ で、Notion はその写し。Claude Code がこの出力を Notion MCP で書き込む。
"""

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.bundle import agent_knobs, bundle_files
from src.paths import AGENT_DIR, CONFIG_FILE, EXPERIMENTS_DIR


def text_files(agent_dir):
    # LoRA のアダプタは重みで読めず、skill は実験の大半で親と同じ長いスクリプトなので、本文にはエージェントの定義だけを出す
    return {
        rel: (agent_dir / rel).read_text()
        for rel in bundle_files(agent_dir)
        if not rel.startswith(("skills/", "adapters/"))
    }


def other_files(agent_dir):
    return [rel for rel in bundle_files(agent_dir) if rel.startswith(("skills/", "adapters/"))]


INNER_FENCE = "'''"
INNER_FENCE_RE = re.compile(r"^([+\- ]?\s*)```", re.MULTILINE)


def fence(text, lang):
    # 分業の構成のプロンプトは報告の書式を ``` で囲んでいる。Notion は 4 つ以上の ` の囲みを解釈せず
    # コードブロックが途中で切れるため、中の ``` を ''' に置き換えて表示する（正本は repo のまま）
    # 差分の行は先頭に +・-・空白が付くので、それを除いた位置で見る
    body = INNER_FENCE_RE.sub(lambda m: m.group(1) + INNER_FENCE, text.rstrip())
    return f"```{lang}\n{body}\n```"


def has_inner_fence(text):
    return bool(INNER_FENCE_RE.search(text))


def indent(block):
    return "\n".join("\t" + line if line else "\t" for line in block.splitlines())


def lang_of(rel):
    return {".yaml": "yaml", ".yml": "yaml", ".md": "markdown", ".py": "python"}.get(Path(rel).suffix, "plain text")


def diff_text(parent_files, files):
    chunks = []
    for rel in sorted(set(parent_files) | set(files)):
        old, new = parent_files.get(rel, ""), files.get(rel, "")
        if old == new:
            continue
        chunks += difflib.unified_diff(
            old.splitlines(), new.splitlines(), f"親/{rel}", f"この実験/{rel}", n=2, lineterm=""
        )
    return "\n".join(chunks)


def knob(knobs, group, key_suffix):
    for k in knobs:
        if k["group"] == group and k["key"].endswith(key_suffix):
            return k["value"]
    return None


def page(exp_dir, experiments):
    agent_dir = exp_dir / AGENT_DIR
    config = yaml.safe_load((exp_dir / CONFIG_FILE).read_text()) or {}
    parent = config.get("parent")
    k = agent_knobs(agent_dir)
    knobs, prompts = k["knobs"], k["prompts"]
    roots = [x for x in knobs if x["group"] == "ツール"]
    tools = sorted({t.strip().split("(")[0] for x in roots for t in str(x["value"]).split(",") if t.strip()})
    files = text_files(agent_dir)
    parent_dir = experiments.get(parent)
    lines = []
    if parent_dir is None:
        lines.append("## 親からの変更\n親なし")
    else:
        diff = diff_text(text_files(parent_dir / AGENT_DIR), files)
        lines.append(f"## 親（{parent}）からの変更")
        lines.append(fence(diff, "diff") if diff else "agent/ は親と同じ")
    if any(has_inner_fence(t) for t in files.values()):
        # 注記に ` を書くと（\ で逃がしても）Notion が後続の見出しまで 1 つの段落にまとめるため、言葉で書く
        lines.append(f"表示の都合で、ファイルの中の 3 連のバッククォートを {INNER_FENCE} に置き換えている")
    lines.append("## ファイル")
    rest = other_files(agent_dir)
    if rest:
        lines.append("本文を省いたファイル: " + "、".join(f"`{r}`" for r in rest))
    for rel, text in files.items():
        # ファイル名をそのまま書くと Notion が system.md などをリンクに変えるため、インラインのコードにする
        lines.append(f'### `{rel}` {{toggle="true"}}\n{indent(fence(text, lang_of(rel)))}')
    adapters = knob(knobs, "adapter", "LoRA")
    props = {
        "実験": exp_dir.name,
        "持ち時間（分）": knob(knobs, "予算", "max_time_minutes"),
        "ツール上限": knob(knobs, "予算", "max_tool_calls"),
        "ターン上限": knob(knobs, "予算", "max_turns"),
        "コマンド上限（秒）": knob(knobs, "予算", "timeout_seconds"),
        "12 時間の見積もり（h）": knob(knobs, "予算", "12 時間の見積もり（h）"),
        "温度": knob(knobs, "サンプリング", ": temperature"),
        "top_p": knob(knobs, "サンプリング", ": top_p"),
        "思考予算": knob(knobs, "サンプリング", "thinking_budget"),
        "思考を返す": "__YES__" if knob(knobs, "サンプリング", "include_thoughts") else "__NO__",
        "出力上限": knob(knobs, "サンプリング", "max_output_tokens"),
        "エージェント数": len(roots),
        "ツール": tools,
        "skill": "__NO__" if knob(knobs, "skill", "ファイル") == "なし" else "__YES__",
        "LoRA": "" if adapters == "なし" else adapters,
        "プロンプト（字）": sum(len(p) for p in prompts.values()),
    }
    # コードブロックの直後の行は、空行で区切らないと後続の見出しと 1 つの段落にまとめられてしまう
    return {"properties": {k: v for k, v in props.items() if v not in (None, "")}, "content": "\n\n".join(lines)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("exp_ids", nargs="*", help="省略すると全実験")
    args = parser.parse_args()
    experiments = {p.parent.name: p.parent for p in sorted(EXPERIMENTS_DIR.glob(f"*/{CONFIG_FILE}"))}
    pages = [page(d, experiments) for name, d in experiments.items() if not args.exp_ids or name in args.exp_ids]
    json.dump(pages, sys.stdout, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
