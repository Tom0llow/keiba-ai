# 着順の段ごとの温度の比較（ADR-054のStage A）

## 目的と範囲

[ADR-055](../decisions/ADR-055-compare-per-stage-pl-temperatures-in-evaluation.md)の候補（1〜3着の段ごとの温度）を、
[ADR-054](../decisions/ADR-054-select-stage-3-improvements-on-2021-2025-and-confirm-on-2026.md)の手順で、
運用と同じ1つの温度と比べる。

- 期間: test 2021〜2025年（trainは2006年から、validはtest年の前年）。
- 列: どちらも同じ36列（当時の運用と同じ。ADR-051の後、`stage_temperatures` profileは44列で動く）。
- seed: LightGBMの`seed` 0と1。

2026年（Stage B）は使っていない。

## 実行

datamartは運用の評価と同じ`output/reference-datamart-2006-2025`である（manifestのSHA-256は`dc37514732fdb653…`）。
processed rootも運用と同じ`data/processed`である。

```powershell
uv run python src/main.py model evaluate-pl --config-name stage_temperatures --override processed_root=data/processed --override datamart_path=output/reference-datamart-2006-2025 --override datamart_manifest_sha256=<manifestのSHA-256> --output output/pl-stage-temperatures-2021-2025-seed0
uv run python src/main.py model evaluate-pl --config-name stage_temperatures --override processed_root=data/processed --override datamart_path=output/reference-datamart-2006-2025 --override datamart_manifest_sha256=<manifestのSHA-256> --override lightgbm.seed=1 --output output/pl-stage-temperatures-2021-2025-seed1
uv run python src/main.py model compare-pl-variants --config-name stage_temperatures --override evaluation_path=output/pl-stage-temperatures-2021-2025-seed0 --override pl_report_sha256=<report.jsonのSHA-256> --override pl_predictions_sha256=<predictions.parquetのSHA-256> --override processed_root=data/processed --output output/pl-stage-temperatures-comparison-seed0
```

上のコマンドは、36列の学習用datamartを使う。[ADR-051](../decisions/ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)の後のコードはこのdatamartを拒否するので、
再現するときは、ADR-051の前のコミット`d950cab`の別のcheckoutで行い、`processed_root`・`datamart_path`・`evaluation_path`・`--output`を絶対パスにする（入力は運用のcheckoutのもの、`--output`はまだ使っていない名前）。2026-12-23に、test 2021年・seed 0の評価をこの方法でやり直し、
記録した出力のその年の値と予測が完全に一致することを確かめた。

seed 1の比較も同じ形で行った。評価は`stage_temperatures` profileを加える前に実行した。
そのため、同じ値（`measure`に、test_years・variants・`lightgbm.seed`を`--override`で指定したもの）で行った。
reportの`config`はprofileと同じ値を記録している。

評価と比較は、レビューによる修正の前のコードで行った。その後の修正は次の5つで、確率と指標の計算は変えていない。
そのため、reportの`provenance`では、テスト以外の5つのソースファイルのhashが最終のコードと違う。
5つのファイルは、`configuration/pl_evaluation.py`・`models/experiments/pl_evaluation.py`・`models/experiments/pl_comparison.py`・
`models/experiments/pl_training.py`・`models/probability/calibration.py`である。

- 設定の値の検査
- 黄金分割の探索を1つの関数にまとめたこと（評価の順序は同じ）
- 最終学習の`per_stage`の拒否
- 比較で、段ごとの温度の列があっても`temperature`が年の中で一定であることを検査するようにしたこと（検査だけで、値は変えない）
- docstringの修正

最終のコードでも、記録した値は再現した。

- test 2021年・seed 0を評価し直すと、foldの`variants`の全項目と予測表の83,258行が、記録した出力と完全に一致した。
- seed 0の評価を比較し直すと、`provenance`以外のreportの全項目が、記録した比較と一致した。

| 出力 | SHA-256（先頭16桁） |
| --- | --- |
| `output/pl-stage-temperatures-2021-2025-seed0/report.json` | `8a645d795d7c3263` |
| `output/pl-stage-temperatures-2021-2025-seed0/predictions.parquet` | `4e4eb76e88465e93` |
| `output/pl-stage-temperatures-2021-2025-seed1/report.json` | `db6de67b4aa74764` |
| `output/pl-stage-temperatures-2021-2025-seed1/predictions.parquet` | `c39986c3b388755d` |

比較の出力は`output/pl-stage-temperatures-comparison-seed0`と`-seed1`である。

2つの評価のreportは、`model track-report --report-dir output/pl-stage-temperatures-2021-2025-seed0`（seed 1も同じ）で、
ローカルのMLflow（`output/mlflow`、実験`pl-evaluation`）に記録した。親run 1つと子run 2つ（variantごと）が、seedごとにある。
`all_columns_stage_temperatures`の子runには、`fold/stage_temperature/1`〜`/3`がtest年をstepとして入る。

## 計測

| 処理 | 時間 |
| --- | --- |
| 評価（seed 0、2 variant × 5 fold） | 531秒 |
| 評価（seed 1、2 variant × 5 fold） | 546秒 |
| 比較（seedごと） | 約63秒 |

- 1 variant × 1 foldの学習・校正・採点は32〜69秒だった。段ごとの温度の校正で増えた時間は、1 foldあたり1秒未満だった。
- ピークのメモリは計測できなかった。venvの`python.exe`は起動用のランチャーで、計算する子プロセスを外から測れなかったため。

## 基準の再現と同じbooster

- seed 0の`all_columns`は、test 2021〜2025年の5 foldのどれでも、運用の評価（`output/pl-evaluation-2016-2025-graded-final3`）と一致した。
  一致したのは`best_iteration`・温度・校正後の勝者のLog Lossで、値は完全に同じだった。
- どちらのseedでも、2つのvariantの`best_iteration`と`best_valid_nll`は、すべてのfoldで同じだった。差は温度の決め方だけによる。

## 段ごとの温度

validで決めた温度（seed 0。seed 1との違いは最大0.0100）。どれも範囲の端（`at_bound`）ではなかった。

| test年 | 1つの温度`T` | `T_1`（1着の段） | `T_2`（2着の段） | `T_3`（3着の段） |
| --- | ---: | ---: | ---: | ---: |
| 2021 | 1.0293 | 0.8626 | 1.0225 | 1.2487 |
| 2022 | 1.0058 | 0.8354 | 1.0354 | 1.1880 |
| 2023 | 1.0147 | 0.8124 | 1.0423 | 1.2423 |
| 2024 | 1.0173 | 0.8322 | 1.0481 | 1.2143 |
| 2025 | 0.9952 | 0.8085 | 0.9990 | 1.2320 |

- 1着の段は1つの温度より鋭く（`T`の約0.80〜0.84倍）、3着の段は平らに（約1.18〜1.24倍）なった。
  2着の段はほぼ同じだった。
- #49のコメントで推定した倍率（1.18 / 0.98 / 0.83）と同じ向きである。

## 結果（全testレース15,108、校正後、pooled、候補−基準）

| 指標 | seed 0の差 [95%区間] | seed 1の差 [95%区間] |
| --- | --- | --- |
| 勝者のLog Loss | −0.01531 [−0.01782, −0.01276] | −0.01532 [−0.01787, −0.01272] |
| 多クラスBrier | −0.00376 [−0.00468, −0.00287] | −0.00375 [−0.00468, −0.00288] |
| 馬単のLog Loss | −0.01531 [−0.01784, −0.01273] | −0.01533 [−0.01787, −0.01273] |
| 馬連のLog Loss | −0.00376 [−0.00530, −0.00216] | −0.00371 [−0.00528, −0.00211] |
| 3連単のLog Loss | −0.02559 [−0.02899, −0.02199] | −0.02569 [−0.02908, −0.02209] |
| **3連複のLog Loss** | **+0.00189 [+0.00110, +0.00265]** | **+0.00188 [+0.00110, +0.00265]** |
| 1着の段のNLL | −0.01531 [−0.01782, −0.01276] | −0.01532 [−0.01787, −0.01272] |
| 2着の段のNLL | −0.00000 [−0.00029, +0.00027] | −0.00001 [−0.00029, +0.00025] |
| 3着の段のNLL | −0.01028 [−0.01251, −0.00793] | −0.01036 [−0.01264, −0.00797] |

3連複のLog Lossは、どちらのseedでも、区間の下限が0を超えた（有意に悪化した）。

### 年ごと（seed 0）

| test年 | レース | 勝者のLog Lossの差 | 3連複のLog Lossの差 |
| --- | ---: | --- | --- |
| 2021 | 3,025 | −0.0152 [−0.0203, −0.0103] | +0.0030 [+0.0014, +0.0044] |
| 2022 | 3,053 | −0.0170 [−0.0224, −0.0116] | +0.0005 [−0.0012, +0.0021] |
| 2023 | 3,018 | −0.0132 [−0.0199, −0.0066] | +0.0014 [−0.0005, +0.0035] |
| 2024 | 2,995 | −0.0197 [−0.0251, −0.0139] | +0.0018 [+0.0001, +0.0035] |
| 2025 | 3,017 | −0.0116 [−0.0179, −0.0055] | +0.0028 [+0.0009, +0.0047] |

seed 1も同じ向きで、どの年もseed 0との違いは0.0005未満だった。

### 市場との比較（勝者のLog Loss、市場完全レース、校正後）

| | seed 0 | seed 1 |
| --- | --- | --- |
| 基準（1つの温度） | +0.01448 [+0.01119, +0.01773]（市場が良い） | +0.01407 [+0.01080, +0.01730]（市場が良い） |
| 候補（段ごとの温度） | −0.00083 [−0.00362, +0.00188]（判定なし） | −0.00125 [−0.00402, +0.00150]（判定なし） |

- 段ごとの温度で、市場との差はなくなった。点推定は市場をわずかに下回るが、区間は0をまたぐ。
- 年ごとの差（seed 0）は、基準では+0.0086〜+0.0187、候補では−0.0030〜+0.0031だった。

### 平地重賞の部分集合（記録のみ。判定には使わない）

- 対象は549レースである。
- 勝者のLog Lossの差は、seed 0が−0.01247 [−0.02486, +0.00126]、seed 1が−0.01443 [−0.02658, −0.00120]だった。
- 3連複の差は、seed 0が+0.00183 [−0.00179, +0.00521]、seed 1が+0.00213 [−0.00146, +0.00554]だった。

## 3連複が悪化する理由（事後の切り分け）

判定の後に、原因を調べるためだけに行った計算である。候補の選択には使っていない。

seed 0のtestのスコアに、段の温度を1つずつ変えて当て、基準との差（pooled）を求めた。

| 温度 | 勝者 | 馬連 | 3連単 | 3連複 |
| --- | ---: | ---: | ---: | ---: |
| `(T_1, T, T)`（1着の段だけ） | −0.01531 | −0.00388 | −0.01531 | +0.00646 |
| `(T, T, T_3)`（3着の段だけ） | 0 | 0 | −0.01028 | +0.00254 |
| `(T, T_2, T)`（2着の段だけ） | 0 | +0.00114 | 0 | −0.00025 |
| `(T_1, T_2, T_3)`（候補） | −0.01531 | −0.00376 | −0.02559 | +0.00189 |

- 1着の段を鋭くするだけでも、3着の段を平らにするだけでも、3連複は悪化する。
  - 1着の段を鋭くすると、人気馬を含む3頭の組に確率が集まる。
  - 実際の3着以内の組は、それほど人気馬に寄っていない。
- 段ごとの温度は、順序のある確率（単勝・馬単・3連単）を改善する。一方で、順序のない3着以内の組の確率は、少し悪くする。
- 馬ごとの周辺確率の2値Log Loss（1,000頭あたり、レース単位のクラスタの95%区間）で見ると、次のとおりだった。
  - 勝率: −1.34 [−1.57, −1.10]
  - 2着以内: −0.34 [−0.47, −0.21]
  - 3着以内: +0.13 [+0.07, +0.19]

  どれもseed 0の値で、seed 1もほぼ同じだった。3着以内の確率は、複勝の判断に使う。

## Stage Aの判定

**不合格。**

- 勝者のLog Lossの差の95%区間の上限は、どちらのseedでも0未満だった。この条件は満たした。
- 3連複のLog Lossの95%区間の下限は、どちらのseedでも0を超えた。「9指標のどれも有意に悪化しない」は満たさない。

ADR-054により、運用（最終学習・当日の予測・バックテスト・推定器）は変えない。
評価のvariant（`temperature_mode: per_stage`）は、今後の比較のために残す。
