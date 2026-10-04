COMPETITION := gemma-4-developer-agent
WHEELHOUSE := metric/gemma-4-developer-agent-wheelhouse
HARNESS_WHEELS := swegemma-0.2.7-py3-none-any.whl adk_submission-0.2.12-py3-none-any.whl adk_eval_core-0.1.0-py3-none-any.whl
# GPU 環境では vLLM を lock の外で入れるため、uv run が環境を lock に合わせ直して消さないよう --no-sync で呼ぶ
RUN ?= uv run
SET ?= smoke3_v1
# 空なら実行環境から判定する（colab、kaggle、mac、linux）
PLATFORM ?=
# scripts/eval.py に渡す追加の引数。例: EVAL_ARGS="--kv-cache-dtype fp8"
EVAL_ARGS ?=
TIME_SCALE ?= 1.0
CONCURRENCY ?= 1
# Colab の評価の並列数。G4 の 1 ストリーム（約 50 tok/s）は採点機（推定 25〜35 tok/s）より速いため、並列で速度を近づける（2026-10-02 決定）
EVAL_CONCURRENCY ?= 3
PARALLEL ?= 0
BACKEND ?= docker
# 採点の画像。overlay は公開 wheel に欠けたテスト依存を足したもの（make overlay で作る）
PROFILE ?= public

.PHONY: setup wheelhouse-harness wheelhouse data data-subset model setup-gpu image new bundle eval regrade \
	controls evalset repeats validate dashboard test submit submissions sync-lb overlay colab-up colab-setup colab-eval colab-down colab-run colab-status kaggle-calibrate kaggle-calibrate-fetch kaggle-lora-probe kaggle-lora-probe-fetch

# Mac の開発環境。公式 wheel のうちハーネスの 3 つだけを vendor/ に置いてから uv sync する
setup: wheelhouse-harness
	uv sync

wheelhouse-harness:
	@mkdir -p vendor/wheelhouse
	@for w in $(HARNESS_WHEELS); do \
		test -f vendor/wheelhouse/$$w || uv run --no-project --with kaggle kaggle datasets download $(WHEELHOUSE) -f $$w -p vendor/wheelhouse; \
	done

# GPU 環境用。vLLM を含む 41 個の wheel をすべて取得する
wheelhouse:
	uv run --no-project --with kaggle kaggle datasets download $(WHEELHOUSE) -p vendor/wheelhouse --unzip

# 競技データ全体（約 22GB）を取得して展開する。Mac で Docker 採点に使う
data:
	$(RUN) kaggle competitions download -c $(COMPETITION) -p data
	cd data && unzip -oq $(COMPETITION).zip && rm $(COMPETITION).zip

# 評価セットに要る分だけを zip から展開する。Colab のディスクと時間を節約するため。例: make data-subset SET=dev30_v1
data-subset:
	$(RUN) python scripts/fetch_data.py --evalset $(SET)

model:
	$(RUN) python scripts/fetch_model.py

setup-gpu:
	bash scripts/setup_gpu.sh

# 採点用のサンドボックス画像。wheel の一部が x86_64 専用のため linux/amd64 で作る
image:
	bash scripts/build_image.sh

# 公式画像に、公開 wheel に欠けていたテスト依存（evalsets/overlay_wheels.txt）を足した画像を作る
overlay:
	uv run --with pip python scripts/build_overlay_image.py

# 既存の実験を新しい番号で複製する。例: make new FROM=exp001 ORIGIN=claude
new:
	@test -n "$(FROM)" -a -n "$(ORIGIN)" || { echo "例: make new FROM=exp001 ORIGIN=human|claude"; exit 1; }
	$(RUN) python scripts/new_experiment.py --from $(FROM) --origin $(ORIGIN)

# agent/ を検査し、compile を通し、submission.zip を作る。例: make bundle EXP=exp001
bundle:
	@test -n "$(EXP)" || { echo "例: make bundle EXP=exp001"; exit 1; }
	$(RUN) python scripts/bundle.py --exp $(EXP)

# GPU 環境で評価セットを回し、results.json と records/ を更新する。例: make eval EXP=exp001 SET=dev30_v1
eval:
	@test -n "$(EXP)" || { echo "例: make eval EXP=exp001 SET=dev30_v1"; exit 1; }
	$(RUN) python scripts/eval.py --exp $(EXP) --evalset $(SET) $(if $(PLATFORM),--platform $(PLATFORM)) \
		--time-scale $(TIME_SCALE) --concurrency $(CONCURRENCY) $(EVAL_ARGS)
	$(MAKE) validate

# Mac から Colab CLI で GPU ランタイムを動かす。up の後、Kaggle のトークンは人が送る:
#   colab upload -s g4da ~/.kaggle/access_token /root/.kaggle/access_token
colab-up:
	$(RUN) python scripts/colab.py up

colab-setup:
	$(RUN) python scripts/colab.py setup --evalset $(SET)

# 評価して results.json と records/ を持ち帰る。例: make colab-eval EXP=exp001 SET=dev30_v1
colab-eval:
	@test -n "$(EXP)" || { echo "例: make colab-eval EXP=exp001 SET=dev30_v1"; exit 1; }
	$(RUN) python scripts/colab.py eval --exp $(EXP) --evalset $(SET) --time-scale $(TIME_SCALE)
	$(MAKE) validate

# 確保から停止までを、Claude Code や端末が落ちても止まらないよう切り離して回す。ログは data/colab/<EXP>-<SET>.log。
# EXP に複数の実験を空白区切りで渡すと、セットアップ 1 回で続けて評価する。例: make colab-run EXP="expA001 expA002" SET=dev30_v1
# PARALLEL=1 を付けると、実験ごとに G4 を 1 台ずつ確保して同時に回す（CU はほぼ同じで、時間が台数分の 1 になる）
# トークンの送付を待つ間に、人が colab upload -s g4da ~/.kaggle/access_token /root/.kaggle/access_token を実行する
colab-run:
	@test -n "$(EXP)" || { echo "例: make colab-run EXP=exp001 SET=dev30_v1"; exit 1; }
	@mkdir -p data/colab
ifeq ($(PARALLEL),1)
	@for e in $(EXP); do \
		nohup $(RUN) python scripts/colab.py --session g4da-$$e run --gpu G4 --exp $$e --evalset $(SET) --time-scale $(TIME_SCALE) \
			--concurrency $(EVAL_CONCURRENCY) > data/colab/$$e-$(SET).log 2>&1 & \
		echo "$$e: セッション g4da-$$e、ログ data/colab/$$e-$(SET).log"; \
	done
	@echo "各セッションでトークンを求められたら: colab upload -s g4da-<実験> ~/.kaggle/access_token /root/.kaggle/access_token"
else
	nohup $(RUN) python scripts/colab.py run --exp $(EXP) --evalset $(SET) --time-scale $(TIME_SCALE) \
		--concurrency $(EVAL_CONCURRENCY) > data/colab/$(firstword $(EXP))-$(SET).log 2>&1 &
	@echo "data/colab/$(firstword $(EXP))-$(SET).log に記録する。終わったら make validate と make regrade を行う"
endif

# make colab-run の進捗（段階、タスク数、残り時間の目安、CU）
# 提出候補を Kaggle の 4xL4 で逐次に評価し、1 タスクあたりの時間を測る。例: make kaggle-calibrate EXP=expA012 SET=dev30_v1
kaggle-calibrate:
	$(RUN) python scripts/calibrate_kaggle.py push --exp $(EXP) --evalset $(SET)

kaggle-calibrate-fetch:
	$(RUN) python scripts/calibrate_kaggle.py fetch --exp $(EXP)

# LoRA の配線を Kaggle の 4xL4 で確かめる。学習中のアダプタと同じ形の乱したアダプタを使う。例: make kaggle-lora-probe
# 学習済みのアダプタで確かめるときは ADAPTER_DATASET=<owner/slug> を付ける
kaggle-lora-probe:
	$(RUN) python scripts/lora_probe_kaggle.py push $(if $(ADAPTER_DATASET),--adapter-dataset $(ADAPTER_DATASET))

kaggle-lora-probe-fetch:
	$(RUN) python scripts/lora_probe_kaggle.py fetch

colab-status:
	@$(RUN) python scripts/colab.py status $(if $(ALL),--all)

# つないでいるだけで CU を消費するため、評価が終わったら止める
colab-down:
	$(RUN) python scripts/colab.py down

# Colab で作ったパッチを Mac の Docker で採点し直す。例: make regrade EXP=exp001 RUN_ID=dev30_v1-colab-r1
regrade:
	@test -n "$(EXP)" -a -n "$(RUN_ID)" || { echo "例: make regrade EXP=exp001 RUN_ID=dev30_v1-colab-r1"; exit 1; }
	$(RUN) python scripts/regrade.py --exp $(EXP) --run-id $(RUN_ID) --concurrency $(CONCURRENCY)
	$(MAKE) validate dashboard

# 全タスクの gold と empty を採点し、評価セットの材料にする。例: make controls BACKEND=docker PROFILE=overlay CONCURRENCY=3
controls:
	$(RUN) python scripts/make_controls.py --backend $(BACKEND) --profile $(PROFILE) --concurrency $(CONCURRENCY)

evalset:
	$(RUN) python scripts/make_evalset.py

# run の trace から、同じツール呼び出しの繰り返しをタスクごとに数える。例: make repeats EXP=exp001 RUN_ID=dev30_v1-colab-r2
repeats:
	@test -n "$(EXP)" -a -n "$(RUN_ID)" || { echo "例: make repeats EXP=exp001 RUN_ID=dev30_v1-colab-r2"; exit 1; }
	$(RUN) python scripts/tool_repeats.py --exp $(EXP) --run-id $(RUN_ID)

validate:
	$(RUN) python scripts/validate_results.py

dashboard:
	$(RUN) python scripts/build_dashboard.py

test:
	$(RUN) pytest -q

# 提出は 1 日 1 回で外部に記録が残るため、人間の指示があるときだけ行う。例: make submit EXP=exp001
submit:
	@test -n "$(EXP)" || { echo "例: make submit EXP=exp001"; exit 1; }
	$(RUN) python scripts/submit.py --exp $(EXP)
	@echo "採点後に make sync-lb で results.json の lb を更新する"

submissions:
	$(RUN) kaggle competitions submissions -c $(COMPETITION)

sync-lb:
	$(RUN) python scripts/sync_lb.py
	$(MAKE) validate dashboard
