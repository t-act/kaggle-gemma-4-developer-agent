"""agent/（提出物）の識別と要約。検査、compile、zip の作成もここに置く。"""

import hashlib
import json
from pathlib import Path

import yaml
from adk_submission.discovery import find_root_config
from adk_submission.yaml_loader import load_yaml

from src.results import EVAL_CONFIG_KEYS

# bundle に入れないファイル。OS やエディタが勝手に作るもので、提出物の中身ではないため
IGNORED_NAMES = {".DS_Store"}
IGNORED_DIRS = {"__pycache__", ".ipynb_checkpoints"}
IGNORED_SUFFIXES = {".pyc"}
EVAL_CONFIG_FILE = "eval_config.yaml"


def bundle_files(agent_dir):
    """bundle に入るファイルの相対パス（昇順）。"""
    agent_dir = Path(agent_dir)
    files = []
    for path in agent_dir.rglob("*"):
        rel = path.relative_to(agent_dir)
        if any(part in IGNORED_DIRS for part in rel.parts) or path.name in IGNORED_NAMES:
            continue
        if path.suffix in IGNORED_SUFFIXES or path.is_dir():
            continue
        files.append(rel.as_posix())
    return sorted(files)


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def bundle_sha256(agent_dir):
    """agent/ の中身の sha256。zip のバイト列ではなく中身で識別し、zip の作り方を変えても実験の同一性を保つ。"""
    agent_dir = Path(agent_dir)
    lines = "".join(f"{rel}\0{file_sha256(agent_dir / rel)}\n" for rel in bundle_files(agent_dir))
    return hashlib.sha256(lines.encode()).hexdigest()


def load_eval_config(agent_dir):
    path = Path(agent_dir) / EVAL_CONFIG_FILE
    if not path.exists():
        raise ValueError(f"{EVAL_CONFIG_FILE} がない。採点側の既定値は資料ごとに食い違うため、4 つのキーを必ず書く")
    section = (yaml.safe_load(path.read_text()) or {}).get("evaluation")
    # 型の違いも記入の誤りとして扱う。呼び出し側は設定の誤りを ValueError でまとめて受けるため、TypeError にしない
    if not isinstance(section, dict):
        raise ValueError(f"{EVAL_CONFIG_FILE} に evaluation: がない")  # noqa: TRY004
    missing = [k for k in EVAL_CONFIG_KEYS if section.get(k) is None]
    if missing:
        raise ValueError(f"{EVAL_CONFIG_FILE} の evaluation に {missing} がない")
    unknown = set(section) - set(EVAL_CONFIG_KEYS)
    if unknown:
        raise ValueError(f"{EVAL_CONFIG_FILE} の evaluation に採点側が読まないキーがある: {sorted(unknown)}")
    return {
        "timeout_seconds": int(section["timeout_seconds"]),
        "max_tool_calls": int(section["max_tool_calls"]),
        "max_time_minutes": float(section["max_time_minutes"]),
        "max_turns": int(section["max_turns"]),
    }


def _agent_configs(agent_dir):
    """ルートから sub_agents と agent_tool をたどり、(相対パス, 展開済み dict) を重複なく返す。"""
    agent_dir = Path(agent_dir).resolve()
    root = find_root_config(agent_dir)
    seen, order, stack = set(), [], [root.resolve()]
    while stack:
        path = stack.pop()
        if path in seen:
            continue
        seen.add(path)
        config = load_yaml(path, agent_dir)
        order.append((path.relative_to(agent_dir).as_posix(), config))
        refs = [s["config_path"] for s in config.get("sub_agents") or [] if isinstance(s, dict) and "config_path" in s]
        refs += [
            t["agent_tool"]["config_path"]
            for t in config.get("tools") or []
            if isinstance(t, dict) and isinstance(t.get("agent_tool"), dict)
        ]
        stack.extend((path.parent / ref).resolve() for ref in refs)
    return order


def _adapters(agent_dir):
    adapters = []
    adapters_dir = Path(agent_dir) / "adapters"
    if not adapters_dir.is_dir():
        return adapters
    for d in sorted(p for p in adapters_dir.iterdir() if p.is_dir()):
        config = json.loads((d / "adapter_config.json").read_text())
        weights = d / "adapter_model.safetensors"
        adapters.append(
            {
                "name": d.name,
                "r": int(config["r"]),
                "target_modules": sorted(config.get("target_modules") or []),
                "bytes": weights.stat().st_size,
                "sha256": file_sha256(weights),
            }
        )
    return adapters


def describe_agent(agent_dir):
    """results.json の agent に入れる要約。src/results.py の AGENT_SCHEMA に従う。"""
    configs = _agent_configs(agent_dir)
    root_config = configs[0][1]
    return {
        "bundle_sha256": bundle_sha256(agent_dir),
        "eval_config": load_eval_config(agent_dir),
        "sampling": root_config.get("generate_content_config") or {},
        "models": sorted({c["model"] for _, c in configs if c.get("model")}),
        "adapters": _adapters(agent_dir),
        "n_agents": len(configs),
        "files": bundle_files(agent_dir),
    }


def _flatten(prefix, value):
    if isinstance(value, dict):
        return [kv for k, v in value.items() for kv in _flatten(f"{prefix}.{k}", v)]
    return [(prefix, value)]


def _tool_label(tool):
    if isinstance(tool, str):
        return tool
    if isinstance(tool, dict) and isinstance(tool.get("agent_tool"), dict):
        return f"agent_tool({tool['agent_tool']['config_path']})"
    return json.dumps(tool, ensure_ascii=False, sort_keys=True)


def agent_knobs(agent_dir):
    """提出物で変えられる設定を (区分, 項目, 値) の平たい列にする。実験どうしを項目ごとに突き合わせるため。

    プロンプトは本文が長いため、値には行数と sha256 の先頭を入れ、本文は prompts に分けて返す。
    """
    agent_dir = Path(agent_dir)
    knobs = [("予算", k, v) for k, v in load_eval_config(agent_dir).items()]
    knobs.append(("予算", "12 時間の見積もり（h）", round(projected_scorer_hours(load_eval_config(agent_dir)), 2)))
    prompts = {}
    for rel, config in _agent_configs(agent_dir):
        name = config.get("name", rel)
        knobs.append(("構成", f"{name}: 種類", config.get("agent_class", "LlmAgent")))
        knobs.append(("構成", f"{name}: 定義", rel))
        knobs.append(("構成", f"{name}: model", config.get("model")))
        subs = [s.get("config_path", s) if isinstance(s, dict) else s for s in config.get("sub_agents") or []]
        if subs:
            knobs.append(("構成", f"{name}: sub_agents", ", ".join(map(str, subs))))
        knobs.append(("ツール", name, ", ".join(_tool_label(t) for t in config.get("tools") or [])))
        knobs += [
            ("サンプリング", f"{name}: {k[1:]}", v)
            for k, v in _flatten("", config.get("generate_content_config") or {})
        ]
        text = config.get("instruction") or ""
        if text:
            digest = hashlib.sha256(text.encode()).hexdigest()[:8]
            knobs.append(("プロンプト", name, f"{text.count(chr(10)) + 1} 行 · {len(text)} 字 · {digest}"))
            prompts[name] = text
        other = sorted(
            set(config)
            - {
                "name",
                "model",
                "instruction",
                "tools",
                "generate_content_config",
                "sub_agents",
                "agent_class",
                "description",
            }
        )
        knobs += [("その他", f"{name}: {k}", json.dumps(config[k], ensure_ascii=False, sort_keys=True)) for k in other]
    skills = [f for f in bundle_files(agent_dir) if f.startswith("skills/")]
    knobs.append(("skill", "ファイル", ", ".join(skills) or "なし"))
    adapters = _adapters(agent_dir)
    knobs.append(
        ("adapter", "LoRA", ", ".join(f"{a['name']} (r={a['r']}, {a['sha256'][:8]})" for a in adapters) or "なし")
    )
    return {"knobs": [{"group": g, "key": k, "value": v} for g, k, v in knobs], "prompts": prompts}


# 採点の 12 時間の見積もりに使う値。サンドボックスの準備（snapshot の展開と依存の導入）は Mac の Docker で 1 タスク 12〜15 秒、
# 採点機の実測の報告では 30〜60 秒。少なめに見て予算を使い切ると、1 件の超過で提出全体がエラーになるため、多めの 1 分を取る
SANDBOX_SETUP_MINUTES = 1.0
# 見積もりの誤差に備えて、12 時間の 92% を超えたら警告する。12 時間を超える見積もりはエラーにする
SCORER_TIME_SAFETY = 0.92
# vLLM は prompt + max_tokens が max_model_len を超える要求を拒否する。出力枠を大きく取るほど、長くなった会話が弾かれる
MAX_OUTPUT_TOKENS_WARN = 16384
GRADING_TIMEOUT_WARN_SECONDS = 120
MAX_ADAPTERS = 8
MAX_LORA_RANK = 128


def projected_scorer_hours(eval_config):
    """全タスクを予算いっぱいまで使ったときの採点の所要時間（時間）。"""
    from src.stack import SCORER_STARTUP_MINUTES, SCORER_TASK_COUNT

    minutes = SCORER_TASK_COUNT * (eval_config["max_time_minutes"] + SANDBOX_SETUP_MINUTES) + SCORER_STARTUP_MINUTES
    return minutes / 60


def static_check(agent_dir, allow_over_12h=False):
    """採点側の制約と、このリポジトリの方針に照らして agent/ を検査し、(errors, warnings) を返す。"""
    from swegemma.config import ALLOWED_SUBMISSION_EXTENSIONS, MAX_SUBMISSION_SIZE_BYTES

    from src.stack import MODEL_NAME, SCORER_TIME_LIMIT_HOURS

    agent_dir = Path(agent_dir)
    errors, warnings = [], []
    paths = [agent_dir / rel for rel in bundle_files(agent_dir)]
    links = [p for p in agent_dir.rglob("*") if p.is_symlink()]
    if links:
        errors.append(f"symlink は使えない: {[str(p.relative_to(agent_dir)) for p in links]}")
    bad_ext = [
        p.relative_to(agent_dir).as_posix() for p in paths if p.suffix.lower() not in ALLOWED_SUBMISSION_EXTENSIONS
    ]
    if bad_ext:
        errors.append(f"採点側が受け付けない拡張子: {bad_ext}")
    total = sum(p.stat().st_size for p in paths)
    if total >= MAX_SUBMISSION_SIZE_BYTES:
        errors.append(f"展開後の合計 {total / 2**30:.2f} GiB が上限 3 GiB 以上")

    try:
        eval_config = load_eval_config(agent_dir)
    except ValueError as e:
        errors.append(str(e))
    else:
        hours = projected_scorer_hours(eval_config)
        if hours > SCORER_TIME_LIMIT_HOURS:
            # 見積もりは全タスクが上限まで使う最悪の場合。多くのタスクが早く終わる予算を人間が承知で出すときだけ警告に下げる
            (warnings if allow_over_12h else errors).append(
                f"予算を使い切ると採点に約 {hours:.1f} 時間かかり、12 時間を超える。"
                "超えると提出全体がエラーになるため、max_time_minutes を減らす"
            )
        elif hours > SCORER_TIME_LIMIT_HOURS * SCORER_TIME_SAFETY:
            warnings.append(
                f"予算を使い切ると採点に約 {hours:.1f} 時間かかり、12 時間の {SCORER_TIME_SAFETY:.0%} を超える。"
                "提出前に Kaggle の 4xL4 で 1 タスクあたりの実時間を確かめる"
            )
        if eval_config["timeout_seconds"] < GRADING_TIMEOUT_WARN_SECONDS:
            warnings.append(
                f"timeout_seconds {eval_config['timeout_seconds']} 秒は採点時の pytest の制限時間にもなる。"
                "正しいパッチでもテストが時間切れで落ちうる"
            )

    try:
        configs = _agent_configs(agent_dir)
    # adk_submission の YAML 読み込みは失敗の種類ごとに別の例外を投げるため、型を絞らずに検査の失敗として返す
    except Exception as e:  # noqa: BLE001
        errors.append(f"agent の YAML を読めない: {type(e).__name__}: {e}")
        return errors, warnings
    models = {c.get("model") for _, c in configs if c.get("model")}
    if models != {MODEL_NAME}:
        errors.append(f"model は全 agent で {MODEL_NAME} にする: {sorted(models)}")
    for rel, config in configs:
        gen = config.get("generate_content_config") or {}
        if gen.get("max_output_tokens", MAX_OUTPUT_TOKENS_WARN) >= MAX_OUTPUT_TOKENS_WARN:
            warnings.append(
                f"{rel}: max_output_tokens が {MAX_OUTPUT_TOKENS_WARN} 以上（未指定なら既定の 16384）。"
                f"会話が {32768 - MAX_OUTPUT_TOKENS_WARN} tokens を超えると vLLM が要求を拒否する"
            )
        if (gen.get("thinking_config") or {}).get("thinking_level") is not None:
            warnings.append(f"{rel}: thinking_level は vLLM では reasoning_effort に化けるため、thinking_budget を使う")

    adapters = _adapters(agent_dir) if (agent_dir / "adapters").is_dir() else []
    if len(adapters) > MAX_ADAPTERS:
        errors.append(f"adapter は {MAX_ADAPTERS} 個まで: {len(adapters)} 個")
    for a in adapters:
        if a["r"] > MAX_LORA_RANK:
            errors.append(f"adapter {a['name']} の rank {a['r']} が上限 {MAX_LORA_RANK} を超える")
    return errors, warnings


def compile_check(agent_dir):
    """採点側と同じ手順で agent/ を検証し、ADK の agent に組み立てる。失敗すれば例外を投げる。

    モデルの口は使わないため、どこにもつながらない api_base を渡す。
    """
    from adk_submission import compile_submission, discover_adapters
    from adk_submission.discovery import validate_directory
    from swegemma.config import ALLOWED_ADAPTER_EXTENSIONS, build_submission_limits
    from swegemma.context import SwegemmaContext
    from swegemma.models import setup_gemma_model_registry, validate_single_declared_model
    from swegemma.models.registry import resolve_swegemma_adapter

    agent_dir = str(Path(agent_dir).resolve())
    limits, generation_constraints = build_submission_limits()
    validate_directory(agent_dir, limits)
    validate_single_declared_model(agent_dir)
    adapters = discover_adapters(agent_dir, adapter_extensions=ALLOWED_ADAPTER_EXTENSIONS)
    models = setup_gemma_model_registry(api_base="http://127.0.0.1:9/v1", api_key="EMPTY", adapter_manifest=adapters)
    return compile_submission(
        submission_dir=agent_dir,
        tool_registry=SwegemmaContext().create_tools(),
        model_registry=models,
        limits=limits,
        generation_constraints=generation_constraints,
        adapter_manifest=adapters,
        adapter_resolver_fn=lambda base, info: resolve_swegemma_adapter(base, info, models),
    )


# zip の中の時刻を固定し、同じ中身なら同じバイト列にする。提出物の zip の sha256 を記録と突き合わせるため
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


def build_zip(agent_dir, out_path):
    """agent/ をルートに置いた決定的な zip を作り、その sha256 を返す。"""
    import zipfile

    agent_dir = Path(agent_dir)
    out_path = Path(out_path)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in bundle_files(agent_dir):
            info = zipfile.ZipInfo(rel, date_time=_ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, (agent_dir / rel).read_bytes())
    return file_sha256(out_path)
