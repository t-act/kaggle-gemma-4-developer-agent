#!/usr/bin/env bash
# GPU 環境（Colab などの Linux x86_64 + NVIDIA）に、採点側と同じ版の vLLM とハーネスを Python 3.12 の .venv で入れる。
# 何度実行してもよい。以後のコマンドは RUN="uv run --no-sync" で呼ぶ（uv run が lock に合わせ直して vLLM を消さないよう）。
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$(uname -s)-$(uname -m)" != "Linux-x86_64" ]; then
	echo "Linux x86_64 で実行する（vLLM の wheel が manylinux x86_64 だけのため）" >&2
	exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
	curl -LsSf https://astral.sh/uv/install.sh | sh
	export PATH="$HOME/.local/bin:$PATH"
fi

WHEELHOUSE=vendor/wheelhouse
# 評価セットの競技データと wheelhouse は、まとめた private データセットから 1 回で取る（scripts/make_data_dataset.sh）。
# ファイルごとに取ると Kaggle API のレート制限に当たるため。取れなければ従来どおり個別に取る
DATASET=mototact/g4da-data
if [ ! -f data/.g4da-dataset ] && uv run --no-project --with kaggle kaggle datasets download "$DATASET" -p data/_dl --unzip; then
	mkdir -p data vendor
	# Kaggle は上げた tar を展開して保存するため、tar のまま届くとは限らない。両方の形を受ける
	find data/_dl -name '._*' -delete
	if [ -f data/_dl/g4da-data.tar ]; then
		tar xf data/_dl/g4da-data.tar -C data
		tar xf data/_dl/wheelhouse.tar -C vendor
	else
		cp -a data/_dl/g4da-data/. data/
		mkdir -p "$WHEELHOUSE"
		find data/_dl -path data/_dl/g4da-data -prune -o -name '*.whl' -exec mv {} "$WHEELHOUSE"/ \;
	fi
	rm -rf data/_dl
	touch data/.g4da-dataset
fi
if ! ls "$WHEELHOUSE"/vllm-*.whl >/dev/null 2>&1; then
	mkdir -p "$WHEELHOUSE"
	uv run --no-project --with kaggle kaggle datasets download metric/gemma-4-developer-agent-wheelhouse -p "$WHEELHOUSE" --unzip
fi
# private データセットの wheelhouse は 9/30 の版。ハーネスを上げたときは、pyproject が固定する 3 つだけを公式から 1 つずつ取って差し替える。
# 公式の wheelhouse を丸ごと取ると 404 が返った（2026-10-12）。ほかの 38 個は 10/09 の版と名前・版が同じ
for whl in $(grep -oE 'vendor/wheelhouse/[^"]+\.whl' pyproject.toml | xargs -n1 basename); do
	if [ ! -f "$WHEELHOUSE/$whl" ]; then
		name=${whl%%-*}
		rm -f "$WHEELHOUSE/$name"-*.whl
		uv run --no-project --with kaggle kaggle datasets download metric/gemma-4-developer-agent-wheelhouse -f "$whl" -p "$WHEELHOUSE"
	fi
done

# Colab の既定の Python は 3.13 で google-adk 2.x が入っている。wheelhouse は cp312 のため、別の venv を作る。
# Colab にある python3.12 は ensurepip を持たず、swegemma の subprocess サンドボックスが venv.create で落ちる。
# そのためシステムの Python ではなく、uv が配る Python を使う
if [ -x .venv/bin/python ] && ! .venv/bin/python -c "import ensurepip" >/dev/null 2>&1; then
	rm -rf .venv
fi
[ -x .venv/bin/python ] || uv venv --python 3.12 --python-preference only-managed .venv

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

# wheelhouse の wheel を全部入れる。公式ノートは --no-deps で Kaggle のイメージに重ねるが、Colab には土台がないため依存も解決する。
# ただし wheelhouse は依存の宣言が互いに矛盾している（google-adk 1.36.1 は starlette<1、prometheus-fastapi-instrumentator 8.1.0 は
# starlette>=1、xgrammar 0.2.5 は transformers<5 を要求する）。矛盾する 3 つの計測用の wheel は外して、両立する版を PyPI から選ばせ、
# 残りの矛盾は override で採点側の版に寄せる。計測用の 3 つは推論の結果に関わらない
ls "$WHEELHOUSE"/*.whl | grep -v -E 'prometheus_fastapi_instrumentator|opentelemetry_exporter_otlp|opentelemetry_semantic_conventions_ai' >"$WORK/requirements.txt"
cat >>"$WORK/requirements.txt" <<'EOF'
-e .
torch==2.10.0+cu128
torchvision==0.25.0+cu128
torchaudio==2.10.0+cu128
EOF
cat >"$WORK/overrides.txt" <<'EOF'
transformers==5.13.1
starlette>=0.49.1,<1
torch==2.10.0+cu128
torchvision==0.25.0+cu128
torchaudio==2.10.0+cu128
EOF

uv pip install --python .venv/bin/python -r "$WORK/requirements.txt" --override "$WORK/overrides.txt" \
	--extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match

.venv/bin/python - <<'EOF'
import importlib.metadata as md

import torch

versions = {name: md.version(name) for name in ["vllm", "torch", "transformers", "google-adk", "swegemma", "adk-submission"]}
print(versions)
# 手元（pyproject の固定）と違う版が入ったら止める。違う版で回した結果は、手元の記録と比べられないため
import re  # noqa: E402

pins = dict(re.findall(r'"(swegemma|adk-submission)(?:\[\w+\])?==([\d.]+)"', open("pyproject.toml").read()))
wrong = {k: (versions[k], v) for k, v in pins.items() if versions[k] != v}
if wrong:
    raise SystemExit(f"公式の wheelhouse の版が固定と違う（入った版, 固定）: {wrong}")
print("cuda:", torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
import vllm  # noqa: E402,F401  import が通ることだけ確かめる

print("vllm import ok")
EOF

# 学習用の記録を集めるとき（EXTRA_TEST_DEPS=1）だけ、fastapi のテストが読み込む依存を VM の環境に足す。
# エージェントは subprocess のサンドボックスで VM の環境のパッケージを使って再現やテストを走らせるため。
# 評価のときは足さない。inline-snapshot が pytest のプラグインとして rich を先に読み込み、rich のタスクで手元の修正ではなく
# 入っている rich がテストされてしまうため
if [ "${EXTRA_TEST_DEPS:-0}" = "1" ]; then
	grep -hvE '^\s*(#|$)' evalsets/overlay_wheels.txt evalsets/overlay_fastapi_wheels.txt >"$WORK/extra.txt"
	uv pip install --python .venv/bin/python -r "$WORK/extra.txt"
	echo "extra test deps installed: $(wc -l <"$WORK/extra.txt") packages"
fi
