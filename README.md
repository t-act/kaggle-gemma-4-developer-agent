# kaggle-gemma-4-developer-agent

[Kaggle「Gemma 4 Developer Agent」](https://www.kaggle.com/competitions/gemma-4-developer-agent)の実験リポジトリ。

- [ダッシュボード](dashboard/index.html)（`make dashboard` で生成）
- [NOTES.md](NOTES.md) / [HANDOFF.md](HANDOFF.md) / [CLAUDE.md](CLAUDE.md)

## 構成

```
.
├── experiments/   実験（agent/・config.yaml・results.json）
├── evalsets/      固定の評価セット
├── src/           評価・採点の本体
├── scripts/       make から呼ぶスクリプト
├── kaggle/        Kaggle ノートブック（提出・較正）
├── notebooks/     Colab 用ノートブック
├── docs/          設計と過去のメモ
└── dashboard/     ダッシュボード
```
