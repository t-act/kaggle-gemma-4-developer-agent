# 引き継ぎ

セッションをまたいで消えては困る、決定・待ち・次の一手だけを書く。実験の結果と解釈は NOTES.md、実験の事実は results.json が正本で、ここには写さない。
セッションごとに見出しを 1 つ持ち、自分の見出しだけを書き直す。片づいた見出しは消す。

## 実験管理・調査（2026-10-12 更新）

決まったこと
- 実験の写しは Notion に置く（hypothesis・experiments・configs・reports・notes）。正本は repo で、Claude Code が `scripts/notion_rows.py`・`scripts/notion_configs.py` の出力を書く
- 前段（SequentialAgent の setup）を止める手段は、道具の面では「前段に skill だけを持たせる」しかない。callback・exit_loop・回数の上限は使えない。swegemma 0.2.11 の ToolErrorPlugin が前提なので、HARNESS_VERSION を上げないと使えない
- 評価セットは作り直さなくてよい。0.2.11 の除去処理で変わる正解パッチは 129 件中 0 件だった。上げるなら HARNESS_VERSION の変更と、親実験（exp028）の cv19 での測り直し（3 回、約 12〜14 CU）が要る
- 議論は公式 CLI（`kaggle competitions topic-messages`）で取る。nvidia-kaggle は議論の取得に非公開の API（/api/i/）を使うので使わない

人間の判断を待っているもの
- HARNESS_VERSION を wheelhouse-2026-10-09 に上げるか。運営が 10/12 に告知と README の更新を予定している
- hypothesis への仮説 19 件の登録（案は提示済み、「ok」待ち）
- プロンプト以外の手段（1. 必ず通る調べ物の段、2. git の履歴を読む skill、3. 症状を掴むまで編集させない、4. LoopAgent で確かめと直し）のどれを NOTES.md の「提案」に載せるか。Claude Code の勧めは 1。2 は、タイトルだけの 9 タスクで正解パッチの行を git blame して、価値を先に測れる

始めたこと
- 議論は `uv run python scripts/fetch_discussions.py` で `data/discussions/` に全件取り込む（2026-10-12 に 182 件）。差分だけ取り直す
- 所見を書いたら `result-reviewer`（Opus、`.claude/agents/`）に点検させる（CLAUDE.md の規則 8）。まだ一度も使っていない

人間に任せたもの
- Notion の memo DB と試しのページ tmp-format-test の削除

## 評価の実行（exp034〜037、2026-10-12 更新）

決まったこと
- HARNESS_VERSION を wheelhouse-2026-10-09 に上げた（人間の判断）。CV は cv19_v2（cv19_v1 と同じ 19 タスク）で回す。VM はハーネスの 3 つの wheel だけを公式から 1 つずつ取って差し替える（丸ごとの取得は 404）
- 前段に skill だけを持たせると暴走は止まる（exp036）。足りないのは場所ではなく症状
- 実験は単純な形で作る（CLAUDE.md のルール 13、人間の指示）
- 評価は 1 回だけ回して止める。続けるかは人間が決める

人間の判断を待っているもの
- exp038（8 分・42 回）は LB で 12 時間を超えて点なし。exp039（8 分・28 回）を 10/13 22:14 UTC に提出した（57157436、採点中）。LB が出たら make sync-lb
- 次の方向: exp036 系を続けるか（残り 2 回）、LoRA の調べ物（exp017 が下がった原因、git の履歴から学習の例が何件作れるか）に移るか
- 前段の --body で本文の有無を機械的に分ける案は保留

始めたこと
- exp037 は 1 回で 7/19（効かず）。exp038 は 1 回で 11/19、時間切れ 6→2

まだしていないこと
- exp034〜036 の所見を result-reviewer に点検させていない（ルール 8）
