# 着順の段の追加スコアの比較（ADR-054 Amendment 1の探索的Stage A）

## 目的と範囲

[ADR-056](../decisions/ADR-056-compare-pl-stage-offset-scores.md)の2つの候補を、
[ADR-054](../decisions/ADR-054-select-stage-3-improvements-on-2021-2025-and-confirm-on-2026.md)の手順で、
運用と同じ`all_columns`（1頭1スコア・1つの温度）と比べる。

- 候補（どちらも段ごとの温度`per_stage`）:
  - `all_columns_first_stage_offset`: 2出力`(s, d₁)`。段のスコアは`(s+d₁, s, s)`。
  - `all_columns_first_third_stage_offsets`: 3出力`(s, d₁, d₃)`。段のスコアは`(s+d₁, s, s+d₃)`。
- 期間: test 2021〜2025年（trainは2006年から、validはtest年の前年）。
- 列: 3つとも同じ36列（当時の運用と同じ。ADR-051の後、`stage_offsets` profileは44列で動き、2026年のStage Bも44列で行う）。
- seed: LightGBMの`seed` 0と1。

候補の方式・候補の集合・組み合わせる温度は、同じtest 2021〜2025年の結果を見て決めた（下の「方式を決めるために見た結果」）。
そのため、この比較は探索的Stage A（ADR-054 Amendment 1）である。合格は「Stage Bへ進めてよい」ことだけを意味し、
採否は2026年のStage Bだけで決める。2026年は使っていない。

## 実行

datamartとprocessed rootは、運用の評価・#49と同じ`output/reference-datamart-2006-2025`（manifestのSHA-256は
`dc37514732fdb653…`）と`data/processed`である。

```powershell
uv run python src/main.py model evaluate-pl --config-name stage_offsets --override processed_root=data/processed --override datamart_path=output/reference-datamart-2006-2025 --override datamart_manifest_sha256=<manifestのSHA-256> --output output/pl-stage-offsets-2021-2025-seed0
uv run python src/main.py model evaluate-pl --config-name stage_offsets --override processed_root=data/processed --override datamart_path=output/reference-datamart-2006-2025 --override datamart_manifest_sha256=<manifestのSHA-256> --override lightgbm.seed=1 --output output/pl-stage-offsets-2021-2025-seed1
uv run python src/main.py model compare-pl-variants --config-name stage_offsets --override evaluation_path=output/pl-stage-offsets-2021-2025-seed0 --override pl_report_sha256=<report.jsonのSHA-256> --override pl_predictions_sha256=<predictions.parquetのSHA-256> --override processed_root=data/processed --output output/pl-stage-offsets-comparison-seed0
```

上のコマンドは、36列の学習用datamartを使う。[ADR-051](../decisions/ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)の後のコードはこのdatamartを拒否するので、
再現するときは、ADR-051の前のコミット`d950cab`の別のcheckoutで行い、`processed_root`・`datamart_path`・`evaluation_path`・`--output`を絶対パスにする（入力は運用のcheckoutのもの、`--output`はまだ使っていない名前）。2026-12-23に、test 2021年・seed 0の評価をこの方法でやり直し、
記録した出力のその年の値と予測が完全に一致することを確かめた。

seed 1の比較も同じ形で行った。評価と比較は、レビューによる修正を終えた最終のソースで行った（その後に変えたのはテストと文書だけ）。

| 出力 | SHA-256（先頭16桁） |
| --- | --- |
| `output/pl-stage-offsets-2021-2025-seed0/report.json` | `2493883c396e369b` |
| `output/pl-stage-offsets-2021-2025-seed0/predictions.parquet` | `efeb6d744e1de511` |
| `output/pl-stage-offsets-2021-2025-seed1/report.json` | `a0fb1199ce463c96` |
| `output/pl-stage-offsets-2021-2025-seed1/predictions.parquet` | `7ab68366177639eb` |

比較の出力は`output/pl-stage-offsets-comparison-seed0`と`-seed1`である。
2つの評価のreportは`model track-report --report-dir output/pl-stage-offsets-2021-2025-seed0`（seed 1も同じ）で、
ローカルのMLflow（`output/mlflow`、実験`pl-evaluation`）に記録した。親run 1つと子run 3つ（variantごと）がseedごとにあり、
子runのparam `score_mode`は`shared`・`first_stage_offset`・`first_third_stage_offsets`である。

## 計測

時間・CPU時間・ピークメモリは、評価と比較のコマンドを同じインタープリタの中で実行し、`ctypes`の`K32GetProcessMemoryInfo`と
`GetProcessTimes`で測った（スクリプトは`output/pl-first-stage-score-probe-20261209/measure.py`、git-ignored）。
環境は運用の評価と同じWindows 11、Intel Core i5-14400F（16論理コア）、物理メモリ32GBである。

| 処理 | 時間 | CPU時間 | ピーク作業セット | ピークcommit |
| --- | ---: | ---: | ---: | ---: |
| 評価（seed 0、3 variant × 5 fold） | 1,090秒 | 5,823秒 | 2.19GB | 3.82GB |
| 評価（seed 1、3 variant × 5 fold） | 1,119秒 | 6,039秒 | 2.19GB | 3.82GB |
| 比較（seed 0） | 71秒 | 70秒 | 1.39GB | 2.63GB |
| 比較（seed 1） | 72秒 | 72秒 | 1.37GB | 2.63GB |

- 1 variant × 1 foldの学習・校正・採点は、`all_columns`が37〜70秒、2出力が55〜96秒、3出力が74〜99秒だった。
- 多出力では反復ごとに木を出力の数だけ作るため、1 foldが`all_columns`の約1.5〜2倍になった。

## 基準と試作の再現

- 両seedの`all_columns`は、test 2021〜2025年の5 foldのどれでも、#49の評価
  （`output/pl-stage-temperatures-2021-2025-seed0`・`-seed1`）の`all_columns`と一致した。
  一致したのは`best_iteration`・温度・校正後の勝者のLog Lossで、値は完全に同じだった（AC-16）。
- seed 0の2つの候補の9指標の差（pooled）は、設計の前の試作（`joint.py`、段ごとの温度）の値と、小数点以下5桁まで同じだった
  （ADR-054 Amendment 1の5）。実装は試作と同じ計算になっている。

## 段ごとの温度とbest iteration

validで決めた温度（seed 0）。どれも範囲の端（`at_bound`）ではなかった。

| test年 | 2出力 `T` | `T_1` | `T_2` | `T_3` | 3出力 `T` | `T_1` | `T_2` | `T_3` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 | 1.0248 | 1.0504 | 0.9005 | 1.1245 | 1.0301 | 1.0505 | 0.9392 | 1.1084 |
| 2022 | 1.0067 | 1.0160 | 0.9295 | 1.0759 | 1.0011 | 1.0141 | 0.9489 | 1.0417 |
| 2023 | 1.0043 | 0.9827 | 0.9242 | 1.1233 | 1.0128 | 0.9976 | 0.9278 | 1.1306 |
| 2024 | 1.0136 | 1.0176 | 0.9321 | 1.0946 | 1.0097 | 1.0283 | 0.9507 | 1.0488 |
| 2025 | 0.9902 | 0.9832 | 0.8883 | 1.1130 | 0.9818 | 0.9908 | 0.8836 | 1.0825 |

- 両seedで、2出力の`T_1`は0.983〜1.055、`T_2`は0.882〜0.932、`T_3`は1.074〜1.131だった。
  3出力は`T_1`が0.987〜1.052、`T_2`が0.884〜0.975、`T_3`が1.042〜1.131だった。
- 1着の段の温度は1つの温度とほぼ同じ（#49の`T_1`は両seedで0.81〜0.87）で、1着の段を鋭くする役目は追加スコア$d_1$が担った。
- `best_iteration`は、`all_columns`が147〜351、2出力が155〜288、3出力が187〜287だった。

## 結果（全testレース15,108、校正後、pooled、候補−基準）

### 2出力（`all_columns_first_stage_offset`）

| 指標 | seed 0の差 [95%区間] | seed 1の差 [95%区間] |
| --- | --- | --- |
| 勝者のLog Loss | −0.01832 [−0.02162, −0.01497] | −0.01941 [−0.02279, −0.01602] |
| 多クラスBrier | −0.00482 [−0.00582, −0.00381] | −0.00511 [−0.00612, −0.00406] |
| 馬単のLog Loss | −0.01832 [−0.02187, −0.01485] | −0.02015 [−0.02371, −0.01665] |
| 馬連のLog Loss | −0.00388 [−0.00601, −0.00163] | −0.00574 [−0.00789, −0.00363] |
| 3連単のLog Loss | −0.03233 [−0.03659, −0.02798] | −0.03414 [−0.03854, −0.02985] |
| 3連複のLog Loss | +0.00050 [−0.00134, +0.00234] | −0.00084 [−0.00277, +0.00105] |
| 1着の段のNLL | −0.01832 [−0.02162, −0.01497] | −0.01941 [−0.02279, −0.01602] |
| 2着の段のNLL | −0.00001 [−0.00145, +0.00143] | −0.00075 [−0.00220, +0.00064] |
| 3着の段のNLL | −0.01401 [−0.01654, −0.01142] | −0.01399 [−0.01666, −0.01133] |

### 3出力（`all_columns_first_third_stage_offsets`）

| 指標 | seed 0の差 [95%区間] | seed 1の差 [95%区間] |
| --- | --- | --- |
| 勝者のLog Loss | −0.01921 [−0.02256, −0.01601] | −0.01797 [−0.02133, −0.01460] |
| 多クラスBrier | −0.00511 [−0.00612, −0.00412] | −0.00470 [−0.00574, −0.00370] |
| 馬単のLog Loss | −0.01880 [−0.02237, −0.01519] | −0.01760 [−0.02132, −0.01402] |
| 馬連のLog Loss | −0.00519 [−0.00752, −0.00282] | −0.00525 [−0.00765, −0.00283] |
| 3連単のLog Loss | −0.03080 [−0.03558, −0.02579] | −0.02949 [−0.03434, −0.02440] |
| 3連複のLog Loss | +0.00143 [−0.00083, +0.00362] | +0.00121 [−0.00103, +0.00351] |
| 1着の段のNLL | −0.01921 [−0.02256, −0.01601] | −0.01797 [−0.02133, −0.01460] |
| 2着の段のNLL | +0.00041 [−0.00107, +0.00189] | +0.00038 [−0.00103, +0.00182] |
| 3着の段のNLL | −0.01201 [−0.01517, −0.00852] | −0.01190 [−0.01513, −0.00851] |

- どちらの候補も、どちらのseedでも、勝者のLog Lossの区間の上限が0未満で、9指標のどれも区間の下限が0を超えなかった。
- 3連複と2着の段は、どちらの候補でも区間が0をまたいだ。#49の段ごとの温度で有意に悪化した3連複（+0.0019）は、悪化しなくなった。
- 2出力は、両seedで3連複と2着の段の点推定が3出力より良い。勝者のLog Lossはseed 0では3出力が、seed 1では2出力が良かった。

### 年ごと（seed 0）

| test年 | レース | 2出力の勝者 | 2出力の3連複 | 3出力の勝者 | 3出力の3連複 |
| --- | ---: | --- | --- | --- | --- |
| 2021 | 3,025 | −0.0219 [−0.0282, −0.0156] | −0.0008 [−0.0043, +0.0027] | −0.0238 [−0.0303, −0.0174] | +0.0019 [−0.0028, +0.0068] |
| 2022 | 3,053 | −0.0202 [−0.0274, −0.0132] | +0.0024 [−0.0016, +0.0066] | −0.0202 [−0.0272, −0.0132] | +0.0020 [−0.0027, +0.0067] |
| 2023 | 3,018 | −0.0160 [−0.0241, −0.0075] | −0.0040 [−0.0079, +0.0001] | −0.0147 [−0.0230, −0.0062] | +0.0000 [−0.0050, +0.0053] |
| 2024 | 2,995 | −0.0231 [−0.0301, −0.0156] | +0.0027 [−0.0016, +0.0068] | −0.0243 [−0.0312, −0.0168] | +0.0047 [−0.0002, +0.0096] |
| 2025 | 3,017 | −0.0104 [−0.0190, −0.0021] | +0.0022 [−0.0023, +0.0070] | −0.0132 [−0.0214, −0.0050] | −0.0015 [−0.0068, +0.0036] |

どの年も、勝者のLog Lossは有意に良くなり、3連複の区間は0をまたいだ。seed 1も同じだった。

### 市場との比較（勝者のLog Loss、市場完全レース、校正後、モデル−市場）

| | seed 0 | seed 1 |
| --- | --- | --- |
| 基準（`all_columns`） | +0.01448 [+0.01119, +0.01773]（市場が良い） | +0.01407 [+0.01080, +0.01730]（市場が良い） |
| 2出力 | −0.00384 [−0.00671, −0.00092]（モデルが良い） | −0.00534 [−0.00811, −0.00241]（モデルが良い） |
| 3出力 | −0.00473 [−0.00745, −0.00199]（モデルが良い） | −0.00390 [−0.00675, −0.00100]（モデルが良い） |

- どちらの候補も、両seedで市場を有意に上回った（#49の段ごとの温度は区間が0をまたいだ）。
- 年ごとの差は、2出力が−0.0087〜+0.0003、3出力が−0.0106〜+0.0031だった（両seed）。基準は+0.0086〜+0.0187だった。

### 平地重賞の部分集合（記録のみ。判定には使わない）

- 対象は549レースである。
- 勝者のLog Lossの差は、2出力がseed 0で−0.01538 [−0.03414, +0.00405]、seed 1で−0.01030 [−0.02955, +0.00972]、
  3出力がseed 0で−0.02177 [−0.03986, −0.00334]、seed 1で−0.01140 [−0.03046, +0.00917]だった。
- 3連複の差は、2出力が+0.00648 [−0.00441, +0.01735]と+0.00918 [−0.00210, +0.01951]、
  3出力が−0.00432 [−0.01822, +0.00855]と+0.00616 [−0.00753, +0.02040]だった（seed 0、seed 1の順）。

### 馬ごとの周辺確率の2値Log Loss（1,000頭あたり、レース単位のクラスタの95%区間）

| | 勝率 | 2着以内 | 3着以内 |
| --- | --- | --- | --- |
| 2出力（seed 0） | −1.60 [−1.89, −1.31] | −0.37 [−0.55, −0.20] | +0.01 [−0.13, +0.16] |
| 2出力（seed 1） | −1.70 [−1.98, −1.41] | −0.53 [−0.71, −0.36] | −0.09 [−0.24, +0.06] |
| 3出力（seed 0） | −1.68 [−1.97, −1.40] | −0.47 [−0.66, −0.28] | +0.08 [−0.10, +0.25] |
| 3出力（seed 1） | −1.57 [−1.86, −1.28] | −0.49 [−0.69, −0.29] | +0.06 [−0.12, +0.24] |

段ごとの温度（#49）では3着以内が+0.13 [+0.07, +0.19]と悪化したが、今回の候補では区間が0をまたいだ。
3着以内の確率は複勝の判断に使う。集計の方法は#49と同じで、#49の値も同じ方法で再現した。

## 区分ごとの残差

勝ちの実際÷予測（A/E）と、独立なBernoulliとみなした標準化残差`z`である（`pl_residual_segments_v1`と同じ近似）。
3着以内のA/Eは、どの区分でも0.94〜1.01で、候補と基準の違いは小さかった。

### 馬齢（比較のreportの`age_*`、seed 0）

| 区分 | 頭数 | 基準 | 2出力 | 3出力 |
| --- | ---: | --- | --- | --- |
| 2歳 | 35,980 | 1.000（0.0） | 1.000（0.0） | 1.000（0.0） |
| 3歳 | 87,407 | 1.044（+4.0） | 1.021（+1.9） | 1.020（+1.9） |
| 4歳 | 38,674 | 0.999（−0.1） | 0.986（−0.9） | 0.987（−0.8） |
| 5歳 | 25,788 | 0.906（−3.9） | 0.967（−1.4） | 0.967（−1.4） |
| 6歳 | 12,084 | 0.814（−4.8） | 0.911（−2.2） | 0.912（−2.1） |
| 7歳以上 | 7,193 | 0.852（−2.6） | 0.979（−0.4） | 0.986（−0.2） |

2歳は2歳だけのレースを走るため、レースの中の確率の和と勝ちの数が一致し、A/Eは必ず1になる。seed 1も同じ値（差は0.003以内）だった。

### 過去5走の勝率と前走の4角の位置（事後の集計、seed 0）

予測表に、誤差分析が保存した特徴量の値（`output/error-analysis-20261205/horses.parquet`の`all_columns`の行。
モデルに依らない値）を`race_id`・`horse_id`で結合して集計した（スクリプトは`output/pl-first-stage-score-probe-20261209/s5_segments.py`、
git-ignored）。過去5走の勝率は、出走が5回以上の馬だけを対象にした。4角の位置は前走の相対位置（0が先頭、1が最後方）である。

| 区分 | 頭数 | 基準 | 2出力 | 3出力 |
| --- | ---: | --- | --- | --- |
| 勝率0 | 69,480 | 0.918（−6.0） | 0.970（−2.2） | 0.974（−1.8） |
| 勝率0.2 | 33,280 | 1.019（+1.1） | 1.012（+0.7） | 1.008（+0.4） |
| 勝率0.4以上 | 9,011 | 1.057（+2.0） | 0.976（−0.9） | 0.973（−1.0） |
| 4角 前（0.25以下） | 60,010 | 1.054（+4.7） | 1.012（+1.1） | 1.011（+1.0） |
| 4角 中 | 85,015 | 0.962（−3.2） | 0.986（−1.2） | 0.988（−1.0） |
| 4角 後（0.75超） | 36,464 | 0.910（−3.6） | 0.990（−0.4） | 0.991（−0.3） |
| 4角 欠損 | 25,637 | 1.011（+0.5） | 1.011（+0.5） | 1.005（+0.2） |

- 基準は、過去に勝っていない馬・前走で後方だった馬・高齢の馬の勝ちを多く見積もり、
  勝っている馬・前走で前にいた馬・3歳馬を少なく見積もっていた。
- 候補では、どの偏りも小さくなった。過去5走の勝率0の馬は、|z|が6.0から2.2（2出力）に下がった。
- seed 1も同じ向きで、A/Eの違いは0.003以内だった。

## 方式を決めるために見た結果（ADR-054 Amendment 1の4）

候補を決める前に、次の結果を見た。どれもtest 2021〜2025年で、出力は`output/pl-first-stage-score-probe-20261209/`（git-ignored）にある。

- 事後の見積り（`probe.py`・`probe2.py`、seed 0と1の運用の評価の予測）: 段ごとの温度の再現、全段に共通の残差（対照）、
  1着の段だけの加算、1・2・3着の段それぞれの加算。9指標、3着以内の2値Log Loss、過去5走の勝率と馬齢の残差を見た。
- 同時に学習する試作（`joint.py`、seed 0だけ）: 2出力`(s+d₁, s, s)`と3出力`(s+d₁, s, s+d₃)`のそれぞれを、1つの温度と段ごとの温度で。
  9指標を見た。1つの温度では2着の段が有意に悪化したため、候補は段ごとの温度と組み合わせた2つにした。

seed 0の候補の値は試作と同じなので、seed 0の比較は独立な確認ではない。seed 1は、学習の乱数による揺らぎの確認にとどまる。

## 探索的Stage Aの判定

**2つの候補とも合格。選ぶのは2出力（`all_columns_first_stage_offset`）。**

- 勝者のLog Lossの区間の上限は、どちらの候補もどちらのseedでも0未満だった。9指標のどれも、区間の下限が0を超えなかった。
- ADR-054 Decision 4により、両seedで合格した候補のうち、勝者のLog Lossの差の点推定の2つのseedの平均が最も小さいものを選ぶ。
  2出力は−0.01886、3出力は−0.01859で、2出力を選ぶ。
  - 差は0.00027と小さく、seedによって大小が入れ替わる。勝者のLog Lossでは、2つの候補は実質的に同じである。
  - 2出力は出力が少なく、両seedで3連複・2着の段・3着以内の2値Log Lossの点推定が3出力より良い。

探索的Stage Aの合格は、「Stage Bへ進めてよい」ことだけを意味する（95%区間は方式を選んだことを考慮していない）。
採否は2026年のStage B（ADR-054 Decision 5、基準は変えない）だけで決める。
運用（最終学習・当日の予測・連勝式の順序確率・同時ケリー・市場との合成・バックテストと推定器の設定）は、
この結果では変えない。運用への反映とStage Bは、後続のタスクで行う。

## 2026年のStage B（ADR-054 決定5）

状態: 未実施（2026-12-21に手順を固定）

### 固定したもの

2026-12-21に、2026年の結果を見る前に次を固定した。候補は`all_columns_first_stage_offset`、基準は`all_columns`であり、どちらも44列である。test年は2026年、trainは2006〜2024年、validは2025年とする。seedは0と1、評価profileと比較profileはいずれも`stage_offsets_stage_b`とする。基準はADR-054決定5のままとする。結果を見た後に、候補・基準・profileの値・seed・比較の設定（`bootstrap`）と、候補に固有のコード（段の追加スコアと段ごとの温度）を変えない。判定の前の確認で運用の評価との一致を戻す場合だけ、`measure.yaml`から継承する設定とコードを運用の評価に合わせる。

### いつ行うか

2027年向けの作り直し（[作り直しの手順](../retraining-operation.md)）で、手順6の最終学習が成功した後に行う。datamartは、その作り直しで切替に使う2006〜2026年のdatamartとする。`-r2`などで作り直したときは、その版を使う。手順6で`bin_construct_sample_cnt`を入れたときは、その設定のまま行う。`stage_offsets_stage_b`は`measure.yaml`を継承する。

Stage Bの結果は2027年向けの切替を変えず、運用は`all_columns`のままとする。2006〜2025年までのdatamartには2026年のfoldがないため、2026-12-31までを対象にしたdatamart以外では行わない。作り直しを別のcheckoutで行うときは、[作り直しの手順](../retraining-operation.md)の「臨時の作り直し」と同じく、`data/processed`と`output/`に運用のcheckoutの絶対パスを指定する。
そのとき、`model evaluate-pl`と`model compare-pl-variants`は、手順3〜6と同じcheckoutと環境で、絶対パスを使って行う。`model track-report`は記録先（`--database`と`--artifact-root`。既定は作業ディレクトリの`output/mlflow`の下）を作業ディレクトリの`output/`の下に限るので、`track-report`と、この節のPowerShellだけは、運用のcheckoutを作業ディレクトリにして、コマンドのとおりに行う。

Stage Bを行った後に作り直しをやり直したとき（手順書の、mainの取り込みによる手順2からの作り直しや、`-r2`のやり直し）は、切替に使う版のdatamartでStage Bをもう一度行う。判定の前の確認が一致せず、運用の評価との一致を戻してやり直すときも同じである。どちらも、4つの出力名の末尾に`-r2`のような版の番号を付ける（例: `output/pl-stage-offsets-2026-seed0-r2`）。判定に使うのは、切替に使うdatamartと判定の前の確認で一致した最後のStage Bだけである。前の版の結果は結果の表の下に記録するが、判定には使わない。

前の版で比較まで行っていたときは、2026年の結果を見た後のやり直しになる。やり直しで変えてよいのは、作り直しに必要な変更と、判定の前の確認で運用の評価との一致を戻す変更だけである。候補に固有のコードと比較の設定は変えない。判定の前に、運用のcheckoutで次のPowerShellを実行し、前の版と後の版の4つの`report.json`で、`src/models/`の下のコードのSHA-256（`provenance.source_files`）と、datamart・パス・入力のハッシュのほかの設定（`config`。variantの定義、test年、比較の組、`bootstrap`、`lightgbm`など）が同じこと（4行とも`True`）を確かめる。前の版が`-r2`で後の版が`-r3`のときは、1つ目のパスの末尾に`-r2`を足し、2つ目のパスの`-r2`を`-r3`にする。どれかが`False`のとき、または版によって判定が変わるときは、違いと両方の結果を記録し、判定をせずに人に上げる。手順6で`bin_construct_sample_cnt`を入れたときのように、作り直しに必要な変更でも`False`になることがある。そのときも、違いを記録して人に上げる。

```powershell
$s = { param($p) $j = Get-Content "$p/report.json" -Raw -Encoding utf8 | ConvertFrom-Json; if ($null -eq $j) { return '' }
  $m = $j.provenance.source_files.PSObject.Properties | Where-Object Name -like 'src/models/*' | ForEach-Object { '{0}={1}' -f $_.Name, $_.Value }
  $c = $j.config.PSObject.Properties | Where-Object Name -notin 'datamart_path', 'datamart_manifest_sha256', 'processed_root', 'pl_report_sha256', 'pl_predictions_sha256' |
    ForEach-Object { '{0}={1}' -f $_.Name, (ConvertTo-Json -InputObject $_.Value -Depth 10 -Compress) }
  (@($m) + @($c)) -join ';' }
foreach ($n in 'seed0', 'seed1', 'comparison-seed0', 'comparison-seed1') {
  $x = & $s "output/pl-stage-offsets-2026-$n"
  $y = & $s "output/pl-stage-offsets-2026-$n-r2"
  'same {0}: {1}' -f $n, (($x -ne '') -and ($x -eq $y))
}
```

### コマンド

PowerShellでseed 0とseed 1をそれぞれ評価、比較、記録する。比較に渡すSHA-256は、`(Get-FileHash <ファイル> -Algorithm SHA256).Hash.ToLower()`で得る。

```powershell
uv run python src/main.py model evaluate-pl `
  --config-name stage_offsets_stage_b `
  --override processed_root=data/processed `
  --override datamart_path=output/reference-datamart-2006-2026 `
  --override datamart_manifest_sha256=<datamartのmanifest SHA-256> `
  --output output/pl-stage-offsets-2026-seed0

uv run python src/main.py model evaluate-pl `
  --config-name stage_offsets_stage_b `
  --override processed_root=data/processed `
  --override datamart_path=output/reference-datamart-2006-2026 `
  --override datamart_manifest_sha256=<datamartのmanifest SHA-256> `
  --override lightgbm.seed=1 `
  --output output/pl-stage-offsets-2026-seed1
```

2つの評価が終わったら、比較の前に、下の「判定の前の確認」を行う。`match: True`を確かめてから、次の比較と記録を行う。

```powershell
uv run python src/main.py model compare-pl-variants `
  --config-name stage_offsets_stage_b `
  --override evaluation_path=output/pl-stage-offsets-2026-seed0 `
  --override pl_report_sha256=<seed 0のreport.jsonのSHA-256> `
  --override pl_predictions_sha256=<seed 0のpredictions.parquetのSHA-256> `
  --override processed_root=data/processed `
  --output output/pl-stage-offsets-2026-comparison-seed0

uv run python src/main.py model compare-pl-variants `
  --config-name stage_offsets_stage_b `
  --override evaluation_path=output/pl-stage-offsets-2026-seed1 `
  --override pl_report_sha256=<seed 1のreport.jsonのSHA-256> `
  --override pl_predictions_sha256=<seed 1のpredictions.parquetのSHA-256> `
  --override processed_root=data/processed `
  --output output/pl-stage-offsets-2026-comparison-seed1

uv run python src/main.py model track-report --report-dir output/pl-stage-offsets-2026-seed0
uv run python src/main.py model track-report --report-dir output/pl-stage-offsets-2026-seed1
```

### 判定の前の確認

seed 0のStage Bの`all_columns`の2026年のfold（`folds[]`の`test_year`が2026の要素の`variants.all_columns`）について、`best_iteration`・`temperature.temperature`・`all_test_races.calibrated.winner_log_loss`が、手順3の運用の評価（`output/pl-evaluation-2016-2026`。やり直したときはその版）の同じfoldの`all_columns`と一致することを確かめる。一致しなければ、判定の前に原因を調べる。これはADR-054 Amendment 1の再現の確認と同じ考え方である。

確認には評価の`report.json`の設定・datamartのmanifest・`all_columns`の値だけを読み、比較と候補の値は見ない。このPowerShellと「値の読み方」のPowerShellは、運用のcheckoutを作業ディレクトリにして実行する（パスは運用のcheckoutの`output/`からの相対パスである）。確認は次のPowerShellで行い、`match: True`になることを確かめる。`match: True`になるのは、次のすべてを満たすときである。seed 0の`all_columns`の値が運用の評価と一致する。Stage Bの2つの評価のseedがそれぞれ0と1で、ほかの設定は同じである。Stage Bの評価のtest年が2026年だけで、variantが固定した2つ（基準の`all_columns`と、`first_stage_offset`・`per_stage`の候補。どちらも除く列はない）である。運用の評価のtest年が2026年のほかの年も含む。3つの評価のdatamartのmanifestが同じである。`report.json`を読めないときや2026年のfoldがないときは、`match: False`になる。作り直しやStage Bのやり直しで`-r2`などの版を使ったときは、運用の評価とStage Bの評価のパスを、判定に使う版にする。

```powershell
$r = { param($p) Get-Content "$p/report.json" -Raw -Encoding utf8 | ConvertFrom-Json }
$f = { param($j) ($j.folds | Where-Object test_year -eq 2026).variants.all_columns }
$d = { param($j) ($j.variants | ForEach-Object { '{0}:{1}:{2}:{3}' -f $_.name, $_.score_mode, $_.temperature_mode, ($_.excluded_columns -join '+') }) -join ',' }
$k = { param($j) if ($null -eq $j) { return '' }; $c = $j.config | ConvertTo-Json -Depth 10 | ConvertFrom-Json; $c.lightgbm.seed = $null; $c | ConvertTo-Json -Depth 10 -Compress }
$jb = & $r output/pl-stage-offsets-2026-seed0
$j1 = & $r output/pl-stage-offsets-2026-seed1
$jo = & $r output/pl-evaluation-2016-2026
foreach ($j in $jb, $j1, $jo) { 'seed {0}, test years {1}, datamart {2}' -f $j.config.lightgbm.seed, ($j.test_years -join ','), $j.datamart.manifest_sha256 }
'variants: {0}' -f (& $d $jb)
$b = & $f $jb
$o = & $f $jo
foreach ($v in $b, $o) { '{0} {1} {2}' -f $v.best_iteration, $v.temperature.temperature, $v.all_test_races.calibrated.winner_log_loss }
$ok = ($null -ne $b.best_iteration) -and ($null -ne $o.best_iteration) -and ($null -ne (& $f $j1).best_iteration) -and
  ($b.best_iteration -eq $o.best_iteration) -and ($b.temperature.temperature -eq $o.temperature.temperature) -and
  ($b.all_test_races.calibrated.winner_log_loss -eq $o.all_test_races.calibrated.winner_log_loss) -and
  ($jb.config.lightgbm.seed -eq 0) -and ($j1.config.lightgbm.seed -eq 1) -and ($null -ne $jo.datamart.manifest_sha256) -and
  ($jb.datamart.manifest_sha256 -eq $jo.datamart.manifest_sha256) -and ($j1.datamart.manifest_sha256 -eq $jo.datamart.manifest_sha256) -and
  (($jb.test_years -join ',') -eq '2026') -and (@($jo.test_years).Count -gt 1) -and
  ((& $d $jb) -eq 'all_columns:shared:single:,all_columns_first_stage_offset:first_stage_offset:per_stage:') -and
  ((& $k $jb) -ne '') -and ((& $k $jb) -eq (& $k $j1))
'match: {0}' -f $ok
```

一致しないときに直してよいのは、運用の評価との一致を戻すことだけである（`measure.yaml`から継承する`lightgbm`の設定、たとえば手順6で入れた`bin_construct_sample_cnt`や、手順3と同じコード）。候補、variantの定義、`stage_offsets_stage_b`の値、seedは変えない。直したら、評価からやり直す。

### 値の読み方

比較の`report.json`から、候補の9指標の差と区間を出す。

```powershell
$j = Get-Content output/pl-stage-offsets-2026-comparison-seed0/report.json -Raw -Encoding utf8 | ConvertFrom-Json
$c = $j.comparisons | Where-Object candidate -eq 'all_columns_first_stage_offset'
'evaluation {0}, datamart {1}, test years {2}' -f $j.inputs.evaluation.path, $j.inputs.datamart.manifest_sha256, ($j.test_years -join ',')
"{0} vs {1}, races {2}" -f $c.candidate, $c.baseline, $c.all_test_races.pooled.race_count
$c.all_test_races.pooled.PSObject.Properties | Where-Object Name -ne 'race_count' | ForEach-Object {
  '{0,-18} {1,9:+0.00000;-0.00000} [{2:+0.00000;-0.00000}, {3:+0.00000;-0.00000}] {4}' -f $_.Name,
    $_.Value.mean_difference, $_.Value.confidence_interval_lower, $_.Value.confidence_interval_upper, $_.Value.conclusion
}
$d = $c.all_test_races.pooled.winner_log_loss.mean_difference
$ok = ($null -ne $d) -and (($j.test_years -join ',') -eq '2026') -and (@($j.comparisons).Count -eq 1) -and ($c.baseline -eq 'all_columns') -and ($d -lt 0)
'winner_log_loss mean_difference < 0: {0} ({1})' -f $ok, $d
```

seed 1は、入力の`seed0`を`seed1`に置き換えて同じように読む。Stage Bをやり直したときは、判定に使う版（`-r2`など）の比較を読む。最後の行が`False ()`のように差の値を出さないときは、`report.json`を読めていないので、判定しない。1行目の評価のパスが判定に使う版のそのseedのStage Bの評価であることと、datamartのmanifestが判定の前の確認で出したものと同じことを確かめる。test年が2026だけでないときや、比較の組が1つでないとき、基準が`all_columns`でないときも、最後の行は`False`になる。

### 判定

合格は、seed 0と1のどちらでも次の両方を満たすことである。

- `winner_log_loss`の`mean_difference`が0未満である。
- 9指標（`winner_log_loss`・`multiclass_brier`・`exacta_log_loss`・`quinella_log_loss`・`trifecta_log_loss`・`trio_log_loss`・`stage1_nll`・`stage2_nll`・`stage3_nll`）のどれも`confidence_interval_lower`が0を超えない。`conclusion`が`baseline_better`でないことでも確認する。

判定には`report.json`の値そのものを使う。表示は小数5桁に丸めるので、勝者のLog Lossの差の符号は最後の行（`winner_log_loss mean_difference < 0`）で、下限は`conclusion`で確かめる。

平地重賞の部分集合（`jra_flat_graded_stakes_v1`）と市場との差は記録するが、判定には使わない。

### 判定の後

- 合格した場合は、Issue #129の運用への反映を別のタスクで始める。対象は最終学習と成果物、当日の予測、バックテストと推定器の設定、連勝式の順序確率、同時ケリー、市場との合成、年の途中の切替である。ADR-048の例外はそのタスクのADRで決める。2027年向けの切替は`all_columns`のまま行う。
- 不合格の場合は、運用を変えない。結果を記録する。
- どちらの場合も、結果はこの節の表とADR-056のDecision Historyに記録し、作り直しの後のPRに含める。#129と#57に結果を書く。

### 結果

| 指標 | seed 0の差 [95%区間] | seed 1の差 [95%区間] |
| --- | --- | --- |
| 勝者のLog Loss | 未実施 | 未実施 |
| 多クラスBrier | 未実施 | 未実施 |
| 馬単のLog Loss | 未実施 | 未実施 |
| 馬連のLog Loss | 未実施 | 未実施 |
| 3連単のLog Loss | 未実施 | 未実施 |
| 3連複のLog Loss | 未実施 | 未実施 |
| 1着の段のNLL | 未実施 | 未実施 |
| 2着の段のNLL | 未実施 | 未実施 |
| 3着の段のNLL | 未実施 | 未実施 |

| 判定 | 結果 |
| --- | --- |
| Stage B | 未実施 |
