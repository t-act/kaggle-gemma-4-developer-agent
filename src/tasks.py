from swegemma.models import load_tasks as _load_tasks

from src.paths import EMBEDDINGS_DIR, GRAPHS_DIR, SNAPSHOTS_DIR, TASKS_PATH


def load_tasks(path=TASKS_PATH):
    """tasks.jsonl を swegemma の Task として読む。採点側と同じ読み方にするため、自前で JSON を解釈しない。"""
    return _load_tasks(path)


def tasks_by_id(path=TASKS_PATH):
    return {t.instance_id: t for t in load_tasks(path)}


def repo_short(repo):
    """'fastapi/fastapi' -> 'fastapi'。instance_id の接頭辞と同じ。"""
    return repo.split("/")[-1].lower()


def snapshot_path(instance_id):
    return SNAPSHOTS_DIR / f"{instance_id}.tgz"


def required_data_files(instance_ids):
    """評価に要る競技データの相対パス。Colab で全体の zip から必要な分だけ展開するのに使う。

    graphs と embeddings はタスク名のファイルと commit 名のファイルが同じ中身（ハードリンク）。
    swegemma は commit 名で引くため、そちらは tasks.jsonl から base_commit を引いて加える。
    """
    by_id = tasks_by_id()
    paths = {"tasks.jsonl", "sandbox/setup.py"}
    for iid in instance_ids:
        task = by_id[iid]
        paths.add(f"snapshots/{iid}.tgz")
        stem = f"{repo_short(task.repo)}_{task.base_commit}"
        for d, ext in ((GRAPHS_DIR, "json"), (EMBEDDINGS_DIR, "npz")):
            paths.add(f"{d.name}/{iid}.{ext}")
            paths.add(f"{d.name}/{stem}.{ext}")
    return sorted(paths)
