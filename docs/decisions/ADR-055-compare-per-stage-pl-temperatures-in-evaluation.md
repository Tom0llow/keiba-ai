# ADR-055: PLの評価で着順の段ごとの温度を比べる

- Status: Accepted
- Date: 2026-12-06
- Decision Owners: Repository maintainers
- Related Issues/PRs: Closes #49、Refs #57、#86
- Supersedes: N/A
- Superseded by: N/A

---

## Context

top-3 PL（ADR-035）は、スコア`s`を1つの温度`T`で割った`s/T`を、1〜3着のすべての段に使う。温度は、validのtop-3 PLの
レース平均NLLを最小にする1つの値である（ADR-035 Decision 6）。ADR-035は「着順段階別の温度は採らない」とし、
2・3着の偏りの補正は#49で決めるとした（Decision 11）。

Issue #49のコメント（2026-11-15）では、運用の評価の予測で、スコア÷温度に掛ける段ごとの倍率を推定した。
倍率は1着の段が1.18、2着の段が0.98、3着の段が0.83だった。2016〜2020年で推定して2021〜2025年に当てはめると、
1着の段と3着の段のNLLが下がった。1つの温度は、もっと鋭くしたい1着の段と、もっと平らにしたい3着の段の妥協になっている。

2026-12-05の誤差分析でも、同じことが確かめられた。運用モデルの勝率は平らすぎた。2016〜2020年で決めた1.18乗の鋭化だけで、
2021〜2025年の市場との勝者のLog Lossの差が+0.0145から−0.0005へ縮んだ。人間は2026-12-06に、#86より先に#49に取りかかると決めた。

## Decision

### 段ごとの温度

1. 段ごとの温度`StageTemperatures(first, second, third)`を、`models/probability/plackett_luce.py`に加える。
   値はどれも正の有限の数とし、boolは拒否する。
2. 段`k`では、残っている馬のスコアを`s/T_k`としてsoftmaxにかける。次の関数の温度の引数は、
   1つの温度（`float`）と`StageTemperatures`の両方を受け取る。
   - `top3_plackett_luce`
   - `top3_marginal_probabilities`
   - `top3_combination_log_probabilities`
   - `race_probability_metrics`
3. `float`のときは、今までと同じ計算の経路を通り、同じ値を返す。
4. `StageTemperatures`のとき、各関数は次の値を返す。
   - NLL: 段`k`のNLLは`logsumexp_{S_k}(s/T_k) − s_{π_k}/T_k`である。`S_k`は、1〜k−1着を除いた馬の集合である。
   - 勾配: `g_j = Σ_k (1[j∈S_k] p^(k)_j − 1[j=π_k]) / T_k`。
   - Hessian対角項: `h_j = Σ_k 1[j∈S_k] p^(k)_j (1 − p^(k)_j) / T_k^2`。
   - 周辺確率: 1着は`softmax(s/T_1)`、2着は1着を除いた`softmax(s/T_2)`、3着は1・2着を除いた`softmax(s/T_3)`の経路の和である。
   - 組合せの確率: 実際の1〜3着の順を、段ごとの温度で計算する。
5. 各段の条件付き分布は、それぞれ和が1になる。そのため、どの温度でも次が成り立つ。
   - 各馬で`P(1着) ≤ P(2着以内) ≤ P(3着以内)`。
   - レース内の和が1・2・3。
6. 連勝式の順序確率`top3_order_probabilities`は変えない。これを使うのは、当日の予測と、ADR-053の同時ケリーのバックテストである。

### 校正

1. 校正の関数`calibrate_stage_temperatures`を、`models/probability/calibration.py`に加える。
   - 段`k`のNLLは`T_k`だけで決まる。そのため、validのtop-3 PLのレース平均NLLを3つの温度で最小にする問題は、
     段ごとの1次元の最小化3つに分かれる。
   - どの段にも、1つの温度と同じ黄金分割を使う。範囲・許容誤差・反復の上限も同じである。
2. 結果は段ごとの`TemperatureCalibration`を3つ持つ。各要素の`raw_valid_nll`と`calibrated_valid_nll`は、その段のレース平均NLLである。
3. 学習（custom objective）は変えない。温度は学習の後にvalidだけで決め、testの着順は使わない（ADR-035 Decision 5）。

### 評価のvariant

1. `model evaluate-pl`のvariantに、任意のキー`temperature_mode`を加える。
   - 値は`single`（既定）か`per_stage`である。
   - 省略したときは`single`とする。nullや他の値は、datamartを読む前に拒否する。
   - `model train-pl`の設定は、このキーを今までどおり拒否する。
2. どちらのmodeでも、今までの1つの温度を求め、reportの`temperature`と予測表の`temperature`列に記録する。
   `per_stage`のときは、比べるための参考値になる。
3. `per_stage`のときは、さらに段ごとの温度を求める。次の値は、この3つの温度で計算する。
   - 校正後の指標
   - 周辺確率
   - 校正表とオッズ帯の校正
   - 部分集合と市場完全レースの報告
   - 予測表の確率

   raw（`T=1`）の指標と市場の基準は変わらない。
4. 出力に加えるもの（`pl_probability_evaluation`はformat_version 1のまま）:
   - `report.variants[]`の各要素: `temperature_mode`
   - `folds[].variants.<name>.stage_temperatures`: `single`ではnull、`per_stage`では次の3要素のリスト。
     `[{"stage", "temperature", "raw_valid_nll", "calibrated_valid_nll", "at_bound"}, ...]`
   - `predictions.parquet`: `temperature`の直後に、float64・非nullの`stage1_temperature`・`stage2_temperature`・
     `stage3_temperature`を加える。中身は`p_win`・`p_top2`・`p_top3`を作った温度で、`single`では3つとも`temperature`と同じである。
   - 進捗の行: `per_stage`のときだけ3つの温度を加える。

### 比較と記録

1. `model compare-pl-variants`（ADR-052 Amendment 1）は、予測表に3列がそろっていれば、その温度で確率と9指標を計算し直す。
   3列とも無ければ、今までどおり`temperature`を全段に使う。
2. `model track-report`（ADR-050）は、`stage_temperatures`がnullでなければ、`fold/stage_temperature/1`〜`/3`を
   test年をstepとして記録する。

### 候補と実験

1. 比較はADR-054の手順で行う。
2. 基準は`all_columns`（36列・`single`。運用と同じ）である。
3. 候補は`all_columns_stage_temperatures`（36列・`per_stage`）の1つだけとする。候補を増やさず、選択による楽観を抑える
   （人間の決定、2026-12-06）。
4. 設定は`configs/pl_evaluation/stage_temperatures.yaml`と`configs/pl_comparison/stage_temperatures.yaml`である。
5. 同じ列・同じ設定（`deterministic: true`）の2つのvariantは同じboosterになるので、差は温度の決め方だけによる。

### 範囲

このADRは、評価で比べることまでを決める。運用への反映は、Stage Aに合格した場合だけ、別のタスクで行う。対象は次のとおり。

- 最終学習と成果物`pl_top3_model`の温度
- 当日の予測と`prediction.json`
- 連勝式の順序確率
- バックテスト・推定器の設定
- 2026年でのStage B

バックテスト（ADR-043〜045・ADR-053）は、`per_stage`の予測の`p_win`・`p_top2`・`p_top3`を読める。ただし、次の2つの方法は
段ごとの温度に対応していない。運用に反映するときは、これらにも対応する。

- 同時ケリー（ADR-053）: 勝率の対数から1つの温度のPLで結果の分布を作り直し、複勝の候補の確率と`1e-6`で照合する。
  `per_stage`の`p_top2`・`p_top3`はこれと合わないので、照合で拒否される（終了コード1）。
- 市場との合成（ADR-044）: 勝率と市場の確率から強さを作り、2着以内・3着以内も同じ強さから求める。
  そのため、2着・3着の段の温度は使われない。

## Rationale

- 1つの温度は、1着の段と3着の段の要求の妥協になっている。段ごとの温度は、この妥協を直接なくす最小の変更である。
- 段ごとのNLLが各段の温度だけで決まるので、3つの温度をvalidのtop-3 NLLの最小化として一度に決められる。ADR-035の考え方（validのtop-3 NLLを最小にする）を保ったまま、
  自由度を3つにするだけである。
- 学習を変えないので、boosterは基準と同じになる。差が温度の決め方だけによることを確かめられる。
- `float`の経路を変えないので、既存の評価・最終モデル・当日の予測の値は変わらない。
- 予測表に温度を記録すると、比較のCLIが保存された予測から確率と指標を再現して照合できる。

## Consequences

### Positive

- 2・3着の偏りの補正を、ADR-054の手順で運用と同じ列で比べられる。
- 既存のvariant・設定・出力の値は変わらない。

### Negative

- 予測表とreportの項目が増える。`temperature`列は、`per_stage`では確率を作った温度ではなく、参考の1つの温度になる。
- validは、early stoppingと温度の両方に使われる（ADR-035のまま）。温度の自由度は3つになる。
- 同時ケリーのバックテストは`per_stage`の予測を拒否し、市場との合成の方法は2着・3着の段の温度を使わない（範囲を参照）。

### Neutral / Follow-on effects

- 運用への反映には、成果物の形式の版の変更と当日の予測の変更が必要になる。

## Alternatives Considered

### Option A: 段ごとの倍率を損失に入れて木と交互に推定する（#49の忠実な案）

Summary:

学習の損失に段ごとの倍率を入れ、木の学習と倍率の推定を交互に行う。

Advantages:

- 学習と温度が同じ目的で決まる。

Disadvantages:

- 学習のobjectiveと手順を変えるので、変更が大きい。boosterが基準と変わり、差の原因を分けにくい。

Reason not selected:

まず学習を変えない小さな変更で効果を確かめるため。この候補が合格しなかった場合に、別のIssueとして検討する。

### Option B: 1着の段だけ温度を分ける

Summary:

1着の段の温度と、2・3着に共通の温度の2つにする。

Advantages:

- 自由度が2つで済む。

Disadvantages:

- #49のコメントでは3着の段の倍率も1から離れていた（0.83）。3着の段の改善を取りこぼす。

Reason not selected:

段ごとの温度がこの案を含み、候補を1つに絞るため（人間の決定、2026-12-06）。

### Option C: 単勝のLog Lossだけで温度を合わせる（ADR-035 Option B）

Summary:

validの勝者のLog Lossを最小にする温度を全段に使う。

Advantages:

- 単勝の校正だけを見れば良くなりやすい。

Disadvantages:

- 2・3着の確率が単勝に合わせて歪む。

Reason not selected:

ADR-035と同じく、全券種を一つのモデルから出すため。

### Option D: 2・3着を条件付きの別のモデルにする

Summary:

1着を除いた2着、1・2着を除いた3着を、別に学習したモデルで出す。

Advantages:

- 段ごとの特徴量の効き方の違いも扱える。

Disadvantages:

- モデルと成果物が増え、学習と当日の予測の変更が大きい。

Reason not selected:

まず温度だけで偏りを補正できるかを確かめるため。

## Implementation Notes

- `models/probability/plackett_luce.py`: `StageTemperatures`と、段ごとの温度の計算。
- `models/probability/calibration.py`: `calibrate_stage_temperatures`と`StageTemperatureCalibration`。
- `models/evaluation/probability_metrics.py`: `race_probability_metrics`の温度の型。
- `models/experiments/pl_evaluation.py`: `PLVariant.temperature_mode`、foldの校正の切替、reportと予測表の項目。
- `configuration/pl_evaluation.py`・`cli/pl_evaluation.py`: variantの任意キー。
- `models/experiments/pl_comparison.py`・`cli/pl_comparison.py`: 段ごとの温度の列の読込。
- `models/experiments/report_tracking.py`: 段ごとの温度の記録。

## Validation

- unit test:
  - `float`と同じ値の`StageTemperatures`の結果が一致する。
  - 段ごとの温度の結果が、スカラーの参照実装（頭数3〜18）と全順列の列挙（頭数3〜6）に一致する。
  - 勾配とHessian対角項が、中心差分と一致する。
  - 確率の不等式と和が成り立つ。
  - 合成データで、段ごとの温度が回復する。
- integration test:
  - 同じ列の`single`と`per_stage`で、boosterとスコアが一致する。
  - testの着順を変えても、スコア・確率・温度が変わらない。
  - 設定の受付と拒否、比較の再計算、記録。
- 実データでの比較（ADR-054のStage A）は、[段ごとの温度の比較](../experiments/pl-stage-temperatures.md)に記録した。
  対象はtest 2021〜2025年の15,108レースで、seed 0と1の両方で行った。
  - seed 0の基準は、運用の評価と`best_iteration`・温度・校正後の勝者のLog Lossが完全に一致した。
    2つのvariantは、すべてのfoldで同じboosterだった。
  - 勝者のLog Lossの差は、seed 0が−0.01531 [−0.01782, −0.01276]、seed 1が−0.01532 [−0.01787, −0.01272]だった。
    市場との差は、seed 0では+0.0145から−0.0008に、seed 1では+0.0141から−0.0013になり、候補の区間は0をまたいだ。
  - 多クラスBrier、馬単・馬連・3連単のLog Loss、1着と3着の段のNLLも、どちらのseedでも有意に良くなった。
  - 3連複のLog Lossは、seed 0が+0.00189 [+0.00110, +0.00265]、seed 1が+0.00188 [+0.00110, +0.00265]で、有意に悪化した。
  - **Stage Aは不合格**（9指標のどれも有意に悪化しない、を満たさない）。運用は変えない。

## Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| 2021〜2025年は、勝率が平らすぎることを見つけた期間である | 結果が楽観的になる | 候補を1つに固定し、2026年のStage Bで確かめるまで運用に採らない |
| 温度を前年のvalidで決める | 年ごとの変化に1年遅れで追従し、効果が見込みより小さい可能性がある | 結果をそのまま記録する |
| 3着の段を平らにすると、2着の段は変わらない | 一部の指標が悪化する可能性がある | 9指標で悪化がないことを両方のseedで確かめる |
| 運用への反映が年末の作り直しに間に合わない | 反映が2027年の作り直しまで遅れる | 合格した場合の後続のタスクを、作り直しの前に終える |

## Security / Privacy Impact

外部への送信、認証情報、個人情報は扱わない。新しい依存関係は加えない。

## Operational Impact

既定の評価・最終学習・当日の予測・バックテスト・推定器の動作は変わらない。`per_stage`のvariantでは、校正の時間が少し増える。

## Migration / Rollback

### Migration

なし。既存の設定はvariantの`temperature_mode`を省略でき、既存の予測表とreportをそのまま比較・記録できる。

### Rollback

`per_stage`のvariantを評価しなければ、今までの評価と同じになる。コードを戻す場合は、追加した関数・キー・列を削除する。

## Documentation Changes

- [x] `README.md`
- [x] `ARCHITECTURE.md`
- [x] `docs/experiments/pl-probability-model.md`
- [x] `docs/experiments/pl-stage-temperatures.md`
- [x] ADR-035 Amendment 3とDecision History
- [x] ADR-052 Amendment 1とDecision History

## Follow-up Actions

- [ ] Stage Aに合格した場合: 運用への反映とStage BをIssueにする。同時ケリーと市場との合成の対応も含める。
- [ ] Stage Aに合格しなかった場合: 段ごとの倍率を損失に入れる案（Option A）をIssueにするかを、人間が決める。

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-12-06 | Accepted | GATE 1で人間が、段ごとの温度を評価のvariantとして加え、候補を1つにしてADR-054の手順で比べることを決めた |
| 2026-12-06 | Accepted | test 2021〜2025年のStage Aで、勝者のLog Lossは両seedで有意に改善したが、3連複のLog Lossが両seedで有意に悪化し、不合格になった。運用は変えない |
| 2026-12-20 | Accepted | [ADR-051](ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)が運用の既定を44列の`all_columns`にした。決定2・3の36列は、Stage Aを行った当時の運用の列である。ADR-051の後は、`stage_temperatures` profileの基準と候補は44列になる |
