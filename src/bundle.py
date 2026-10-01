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
    if not isinstance(section, dict):
        raise ValueError(f"{EVAL_CONFIG_FILE} に evaluation: がない")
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
