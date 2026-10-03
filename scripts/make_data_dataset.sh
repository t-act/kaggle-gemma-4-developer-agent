#!/usr/bin/env bash
# 評価セットに要る競技データとテスト用 wheel、公式 wheelhouse を 2 つの tar にまとめ、private な Kaggle データセットに上げる。
# Colab の VM がファイルごとに競技データを取ると、Kaggle API のレート制限（429）に当たるため、VM は毎回これを 1 回で取る。
# 外部に置く操作なので、人が実行する。2 回目以降（評価セットを増やしたとき）は新しい版として上げる。
set -euo pipefail
cd "$(dirname "$0")/.."

DATASET=$(uv run python -c 'from src.paths import DATA_DATASET; print(DATA_DATASET)')
OUT=data/kaggle_dataset
mkdir -p "$OUT"

uv run python - <<'EOF' >"$OUT/filelist.txt"
from pathlib import Path

from src.evalsets import load_evalset
from src.paths import EVALSETS_DIR
from src.tasks import required_data_files

ids = sorted(set().union(*(load_evalset(p.stem)["instance_ids"] for p in EVALSETS_DIR.glob("*.json"))))
print("\n".join(required_data_files(ids) + [f"wheels/{p.name}" for p in sorted(Path("data/wheels").glob("*.whl"))]))
EOF
(cd data && tar cf ../"$OUT"/g4da-data.tar -T ../"$OUT"/filelist.txt)
(cd vendor && tar cf ../"$OUT"/wheelhouse.tar wheelhouse)
rm "$OUT/filelist.txt"
printf '{"title": "%s", "id": "%s", "licenses": [{"name": "other"}]}\n' "${DATASET#*/}" "$DATASET" >"$OUT/dataset-metadata.json"
ls -la "$OUT"

# create は private で作る。既にあれば新しい版にする
if uv run kaggle datasets status "$DATASET" >/dev/null 2>&1; then
	uv run kaggle datasets version -p "$OUT" -m "update"
else
	uv run kaggle datasets create -p "$OUT"
fi
