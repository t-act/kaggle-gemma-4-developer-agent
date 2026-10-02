#!/usr/bin/env bash
# 採点用のサンドボックス画像を data/docker/Dockerfile.public から作り、画像 ID を表示する。
# タグは src/stack.py の SANDBOX_IMAGE。wheel の一部が x86_64 専用のため linux/amd64 で作る。
set -euo pipefail

cd "$(dirname "$0")/.."
DOCKER_DIR=data/docker
WHEELS_DIR=data/wheels
for path in "$DOCKER_DIR/Dockerfile.public" "$DOCKER_DIR/imp.py" "$DOCKER_DIR/telnetlib.py" "$WHEELS_DIR"; do
	if [ ! -e "$path" ]; then
		echo "$path がない。make data で競技データを展開する" >&2
		exit 1
	fi
done

# タグを書き写すと src/stack.py と食い違ったときに気づけないため、定数から読む
IMAGE=$(uv run python -c 'from src.stack import SANDBOX_IMAGE; print(SANDBOX_IMAGE)')

# data/ を丸ごと文脈にすると snapshots（約 20GB）まで Docker に送られるため、要るものだけを一時ディレクトリに集める
CONTEXT=$(mktemp -d)
trap 'rm -rf "$CONTEXT"' EXIT
cp "$DOCKER_DIR/Dockerfile.public" "$CONTEXT/Dockerfile"
cp "$DOCKER_DIR/imp.py" "$DOCKER_DIR/telnetlib.py" "$CONTEXT/"
cp -R "$WHEELS_DIR" "$CONTEXT/wheels"

# 既定の provenance 証明はビルド時刻を含み、キャッシュだけで作り直しても画像 ID が変わる。
# 対照と再採点の記録は画像 ID で突き合わせるため、中身が同じなら ID も同じになるよう外す
docker build --platform linux/amd64 --provenance=false --sbom=false -t "$IMAGE" "$CONTEXT"
echo "$IMAGE $(docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$IMAGE")"
