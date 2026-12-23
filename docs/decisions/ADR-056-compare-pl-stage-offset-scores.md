# ADR-056: PLの評価で着順の段の追加スコアを比べる

- Status: Accepted
- Date: 2026-12-09
- Decision Owners: Repository maintainers
- Related Issues/PRs: Closes #84, Refs #57, Refs #127, Refs #49
- Supersedes: N/A
- Superseded by: N/A

---

## Context

Issue #84の「妥協」案とその拡張を、段階3の手順（ADR-054）で比べられるようにする。具体的には、PLの確率の計算が着順の段ごとに異なるスコア（`StageScores`）を受け取れるようにし、LightGBMのPLの学習に、共通のスコア`s`に段の追加スコアを足す多出力の方式を加える。`first_stage_offset`（2出力`s, d₁`）では段のスコアを`(s+d₁, s, s)`とし、`first_third_stage_offsets`（3出力`s, d₁, d₃`）では`(s+d₁, s, s+d₃)`とする。

Issue #49では、ADR-055のStage Aとしてtest 2021〜2025年に段ごとの温度を比べた。seed 0と1の両方で勝者のLog Lossは−0.0153と有意に改善したが、3連複のLog Lossは+0.0019と有意に悪化したため、Stage Aは不合格となり、運用は変えなかった。2着・3着の段の偏りへの案は#127にある。

設計の前の見積り（2026-12-09、出力は`output/pl-first-stage-score-probe-20261209/`、git-ignored）は、保存済みの運用評価の予測を使った事後の見積り（`probe.py`・`probe2.py`）と、同時に学習する試作（`joint.py`）からなる。事後の見積りでは、運用の評価の予測（seed 0・1）のtest年`Y`ごとに、2016〜`Y−2`年の予測で小さな残差のboosterを学習し、`Y−1`年でearly stoppingした。testは2021〜2025年の15,108レースである。基準（1つの温度）との差（pooled）は次のとおりで、seed 1もほぼ同じだった。

- #49の段ごとの温度を再現した: 勝者−0.0153、3連複+0.0019（有意に悪化）。ADR-055と一致した。
- 全段に共通の残差（対照）: どの指標もほぼ0。差は、積み重ねて学習し直したことによるものではない。
- 1着の段だけの加算: 勝者−0.0185。ただし3連複+0.0058、3着以内の2値Log Loss+0.0065と大きく悪化した。
- 1・2・3着の段それぞれの加算: 勝者−0.0185、3連複+0.0003（区間は0をまたぐ）。9指標のどれも有意に悪化しなかった。
- 市場との勝者Log Lossの差は、基準の+0.0145から−0.0040になった（モデルが良い）。
- 過去5走の勝率0の馬（5走以上）の勝ちの実際÷予測は、基準0.918（z −6.0）、#49は0.937、加算は0.969（z −2.2）だった。6歳馬は0.814、0.877、0.896だった。

同時に学習する試作（`joint.py`、seed 0）は、運用の評価と同じLightGBMの設定で、多出力のcustom objectiveを学習した。

| 方式 | 温度 | 勝者 | 3連複 | 2着の段 | 3着の段 | 9指標 |
| --- | --- | --- | --- | --- | --- | --- |
| `(s+d₁, s, s)` | 1つ | −0.0186 | +0.0002 | **+0.0031** | −0.0123 | 不合格 |
| **`(s+d₁, s, s)`** | **段ごと** | **−0.0183** | **+0.0005 [−0.0014, +0.0025]** | −0.0000 | −0.0140 | **合格** |
| `(s+d₁, s, s+d₃)` | 1つ | −0.0194 | +0.0013 | **+0.0028** | −0.0110 | 不合格 |
| **`(s+d₁, s, s+d₃)`** | **段ごと** | **−0.0192** | **+0.0014 [−0.0009, +0.0036]** | +0.0004 | −0.0120 | **合格** |

1つの温度では2着の段が有意に悪化し、段ごとの温度（ADR-055）を組み合わせると悪化がなくなった。段ごとの温度どうしで比べると、2出力は3出力より3連複・3連単・2着と3着の段が良く、3出力は勝者・多クラスBrier・馬単・馬連が良かった。そのため、段ごとの温度と組み合わせた2つを候補にし、ADR-054の規則で選ぶ。段ごとの温度は、2出力で`T_1`が`T`とほぼ同じ（0.98〜1.05）、`T_2`が0.88〜0.93、`T_3`が1.08〜1.12だった。1着の段を鋭くする役目は、追加スコアが担った。1 foldの学習は、2出力が46〜78秒、3出力が68〜81秒だった。

今回の比較は、候補の方式・候補の集合・組み合わせる温度の決め方をtest 2021〜2025年の結果（試作や事後の分析を含む）を見て決めたため、「探索的Stage A」である。ADR-054のStage Aと同じ手順・合格条件・選び方を使うが、95%区間は方式を選んだことを考慮しない。採否は2026年のStage Bで決める。

---

## Decision

### D1. 段ごとのスコア`StageScores`

- `models/probability/plackett_luce.py`に、frozen dataclass `StageScores(first, second, third)`を加える。
  - 各フィールドは1次元のfloat64の配列で、行数が同じで、すべて有限でなければならない（違反は`ValueError`）。
  - 受け取った配列はfloat64へ変換して保持する。bool・複素数・非数値のdtypeは拒否する。
  - classmethod `StageScores.from_stage_offsets(shared, first_offset, third_offset)`は、`StageScores(shared + first_offset, shared, shared + third_offset)`を返す。3つは同じ行数の1次元の有限の配列でなければならない。`third_offset`がすべて0.0なら、3着の段のスコアは`shared`と同じ値になる（有限の`x`で`x + 0.0 == x`）。
- `top3_plackett_luce`・`top3_marginal_probabilities`・`top3_combination_log_probabilities`の`scores`は、`npt.ArrayLike | StageScores`を受け取る。
  - 1次元の配列のときは、今と同じコード経路で同じ値を返す。
  - `StageScores`のとき、段`k`では、残っている馬の段`k`のスコアを`T_k`で割ってsoftmaxにかける。`temperature`が`float`なら`T_1 = T_2 = T_3 = T`、`StageTemperatures`なら段ごとの値である。
    - NLL: 段`k`のNLLは`logsumexp_{S_k}(x^(k)/T_k) − x^(k)_{π_k}/T_k`。`x^(k)`は段`k`のスコア、`S_k`は1〜k−1着を除いた馬の集合。
    - 勾配: `Top3PlackettLuce.gradient`は形`(n, 3)`で、列`k`は段`k`のスコアでの偏微分`(1[j∈S_k] p^(k)_j − 1[j=π_k]) / T_k`である。
    - Hessian対角項: `hessian_diagonal`も形`(n, 3)`で、列`k`は`1[j∈S_k] p^(k)_j (1 − p^(k)_j) / T_k^2`である。
    - 周辺確率: 1着は段1、2着は1着を除いた段2、3着は1・2着を除いた段3のsoftmaxの経路の和。
    - 組合せ: 実際の1〜3着の順を、段ごとのスコアで計算する。
  - 1次元の入力のときの`gradient`と`hessian_diagonal`は、今までどおり1次元である（docstringに明記する）。
  - 各段の条件付き分布はそれぞれ和が1になるので、どのスコアと温度でも、各馬で`P(1着) ≤ P(2着以内) ≤ P(3着以内)`、レース内の和が1・2・3になる。
- `race_probability_metrics`の`scores`も`npt.ArrayLike | StageScores`を受け取る。
- `calibrate_temperature`と`calibrate_stage_temperatures`の`scores`も`npt.ArrayLike | StageScores`を受け取る。目的関数は今と同じ（全段のレース平均NLL、または段`k`のレース平均NLL）で、黄金分割も同じである。
- 公開の関数`stage_offset_derivatives(shared, first_offset, third_offset, finish_positions, layout)`を加える（D2で使う）。
  - 温度1の`top3_plackett_luce(StageScores.from_stage_offsets(...), ...)`の`(n, 3)`の勾配`g`とHessian対角項`h`から、形`(n, 3)`の組を返す。列0（`s`）は`g.sum(axis=1)`と`h.sum(axis=1)`、列1（`d₁`）は`g[:, 0]`と`h[:, 0]`、列2（`d₃`）は`g[:, 2]`と`h[:, 2]`である。どれも、総NLLのその出力での偏微分と、対角の2階偏微分に一致する。
  - 純粋な数値計算なので確率のモジュールに置き、呼び出し元のbackendから使う。unit testで中心差分と照合する（テストは非公開の関数を直接使わない、`docs/rules/testing.md`）。
- `top3_order_probabilities`は変えない（運用への反映の範囲）。
- `__all__`に`StageScores`と`stage_offset_derivatives`を加える。

### D2. 段の追加スコアの学習

- `fit_native_pl_booster`にキーワード引数`score_mode: Literal["shared", "first_stage_offset", "first_third_stage_offsets"] = "shared"`を加える。
  - 実行時にも検査し、3つ以外の値（他の文字列・null・bool）は学習の前に`ValueError`にする（他の引数の検査と同じ）。
  - `shared`は今と同じで、同じ引数のLightGBMの呼出しと同じboosterになる。
  - `first_stage_offset`は`num_class=2`、`first_third_stage_offsets`は`num_class=3`で、callableのobjectiveのboosterを学習する。出力0が共通のスコア`s`、出力1が1着の段の追加スコア`d₁`、出力2（3出力だけ）が3着の段の追加スコア`d₃`である。2出力では`d₃ = 0`とみなす。段のスコアは`StageScores.from_stage_offsets(s, d₁, d₃)`である。
    - objectiveは`stage_offset_derivatives`の`(n, 3)`の組から、2出力では列0・1、3出力では列0・1・2を返す。
    - LightGBMがobjectiveへ1次元で予測を渡した場合も、`(n, K)`へ戻して扱う。それ以外の形は`ValueError`。
    - early stoppingの指標は、validの温度1の`StageScores`のレース平均top-3 NLLで、名前は今と同じ`PL_VALID_METRIC`。
    - すべての出力は同じLightGBMの設定と同じ反復数で学習する（反復ごとに木がK本）。`best_iteration`は反復の数である。
    - datasetの作り方とearly stoppingのcallbackは`shared`と同じにする。
- 予約キーに`num_class`と`num_classes`を加える（`shared`でも拒否する）。どの方式も出力の数を内部で決めるためである。今の設定ファイルにこのキーは無い。
- `PLBoosterFit`に`score_mode`のフィールドを加える。
  - `predict_scores`は`shared`だけで使え、それ以外では`ValueError`にする（取り違えを防ぐ）。
  - 新しいメソッド`predict_stage_offsets(arrays)`は、`shared`以外だけで使え、`(s, d₁, d₃)`の3つの1次元の配列を返す（2出力では`d₃`はすべて0.0）。`shared`では`ValueError`。形・有限性の検査は`predict_scores`と同じにする。
- 最終学習（`pl_training.py`）と当日の予測は変えない。最終学習は`score_mode`が`shared`以外なら拒否する（D4）。

### D3. 評価のvariant・report・予測表

- `PLVariant`に`score_mode: Literal["shared", "first_stage_offset", "first_third_stage_offsets"] = "shared"`を加え、`PLEvaluationSettings.__post_init__`で検査する。
- 設定のvariantの任意キーを`{temperature_mode, score_mode}`にする。
  - `score_mode`は上の3つの文字列だけ。nullや他の値は、datamartを読む前に終了コード1で拒否する。
  - 省略したときは`shared`とする。`temperature_mode`とは独立に組み合わせられる（6通りとも受け付ける）。
- foldのvariantの処理:
  - `shared`は今と同じコード経路（1次元のスコア）を通し、同じ値を出す。
  - それ以外は、`fit_native_pl_booster(..., score_mode=...)`で学習し、valid・testの`(s, d₁, d₃)`を`predict_stage_offsets`で求め、`StageScores.from_stage_offsets(s, d₁, d₃)`にする。
    - 1つの温度（reportの`temperature`と予測表の`temperature`）と、`per_stage`なら段ごとの温度を、validの`StageScores`で求める。
    - rawの指標は温度1の`StageScores`、校正後の指標・周辺確率・校正表・オッズ帯の校正・部分集合と市場完全レースの報告・予測表の確率は、`temperature_mode`で決まる温度と`StageScores`で計算する。
    - 市場の基準は変えない。
- reportへ追加する項目: `report.variants[]`の各要素に`score_mode`を加える。foldの項目は増やさない（`best_iteration`は反復の数。反復ごとの木の本数は出力の数）。
- `predictions.parquet`への追加: `score`の直後に、float64・非nullの`first_stage_offset`と`third_stage_offset`をこの順で加える。
  - `shared`では両方0.0、`first_stage_offset`では`d₁`と0.0、`first_third_stage_offsets`では`d₁`と`d₃`である。`score`は、どれでも共通のスコア`s`（2着の段のスコア）である。
  - `p_win`・`p_top2`・`p_top3`は、`StageScores.from_stage_offsets(score, first_stage_offset, third_stage_offset)`と段の温度の列で再現できる。
  - 既存の列の名前・型・値は変えない。
- 進捗の行は変えない。

### D4. 最終学習・比較・記録・バックテストの対応

- 最終学習: `PLTrainingSettings`は`variant.score_mode`が`shared`以外なら`ValueError`にする（`temperature_mode`と同じ形、`pl_training.py`の`temperature_mode`の検査）。`model train-pl`の設定のvariantのキーは`{name, excluded_columns}`のままにする。
- `model compare-pl-variants`（ADR-052 Amendment 2）:
  - 評価のreportの`variants[]`から、variantごとの`score_mode`を読む（`_evaluation_report`）。キーが無い古いreportのvariantだけを`shared`とみなす。他の値は拒否する。
  - 予測表の`first_stage_offset`・`third_stage_offset`は「2列とも有るか無いか」とし、一部だけなら拒否する。有る場合は、float64・非null・有限でなければ拒否する。
  - reportの`score_mode`と予測表を照合し、合わなければ拒否する。
    - `shared`: 2列が無いか、そのvariantの値がすべて0.0である。
    - `first_stage_offset`: 2列が必須で、`third_stage_offset`はすべて0.0である。
    - `first_third_stage_offsets`: 2列が必須である。
  - `shared`のvariantは、今までの1次元の経路で計算し直す（既存の比較と同じ値）。それ以外のvariantは、`StageScores.from_stage_offsets(score, first_stage_offset, third_stage_offset)`と温度（段ごとの温度の列があればそれ）で確率と9指標を計算し直す。
  - 保存された`p_*`との照合（許容誤差1e-9）は今と同じに行う。`pl_variant_comparison`の出力形式は変えない。
  - CLIの読込列（`src/cli/pl_comparison.py`）に、任意の列として2列を加える（無い予測表も読める）。
- `model track-report`: `report.variants[]`に`score_mode`があれば、子runのparam `score_mode`に記録する。無い古いreportは今までどおり受け付ける。
- バックテストの予測の読込は変えない。2列は読まず、`p_*`を読む（`sizing: independent`は新方式を受け付ける）。
- 同時ケリー（ADR-053 Amendment 1）: `model backtest-betting`は、reportの`config.variants`のうち`pl_variant`の要素の`score_mode`（省略は`shared`）と`temperature_mode`（省略は`single`）を読み、`sizing`が`joint`で、どちらかが既定でなければ、予測表を読む前に終了コード1で拒否する。今まで受け付けていた`per_stage`の`joint`も拒否になる（照合の穴を閉じるため）。
- 市場との合成（ADR-044）は段の追加スコアを使わない。これはADR-055の`per_stage`と同じで、運用への反映の範囲とする。

### D5. 探索的Stage A

- 今回の比較は、ADR-054 Amendment 1に定める探索的Stage Aとして扱う。
- 手順、合格の条件、複数の候補からの選択は、ADR-054 Decision 1・3・4の規則による。合格は候補をStage Bへ進めてよいことだけを意味し、採用は2026年のStage Bだけで決める。

### D6. 候補と実験の設定（探索的Stage Aの前に固定する）

- 基準: `all_columns`（36列・`shared`・`single`。運用と同じ）。
- 候補（人の決定、2026-12-09）。どちらも36列・`per_stage`。
  - `all_columns_first_stage_offset`（`score_mode: first_stage_offset`）
  - `all_columns_first_third_stage_offsets`（`score_mode: first_third_stage_offsets`）
- 選び方: ADR-054 Decision 4のとおり。seed 0と1の両方で合格した候補のうち、勝者のLog Lossの差の点推定を2つのseedで平均し、最も小さい1つを選ぶ。合格がなければ、運用は変えない。
- `configs/pl_evaluation/stage_offsets.yaml`（新規）: `measure`を継承し、`test_years: [2021, 2022, 2023, 2024, 2025]`と上の3つのvariantを持つ。
- `configs/pl_comparison/stage_offsets.yaml`（新規）: `compare`を継承し、`comparisons`を2組（各候補→`all_columns`）とする。
- 学習は3 variant × 5 fold × 2 seedの30回（試作では1回46〜81秒、合計30〜45分の見込み）。

---

## Rationale

- `StageScores`で段ごとのスコアを確率計算の既存の責務へ渡せるため、共通スコアを基準にした2出力・3出力の方式を同じ評価手順で比べられる。
- `shared`のコード経路と既存の出力値を保ち、段の追加スコアを選ぶvariantだけに新しい計算を適用することで、既存の評価・設定・運用との境界を保てる。
- 1つの温度では2着の段が有意に悪化した一方、段ごとの温度と追加スコアを組み合わせた2つの候補は試作で9指標の条件を満たしたため、D6の候補とした。
- ADR-054のStage Aの選択規則を使い、2026年を未使用のStage Bとして残すことで、探索的な比較と運用採否を分けられる。

---

## Consequences

### Positive

- PLの確率計算、学習、評価variant、比較、report、予測表の各境界で、段の追加スコアを同じ表現で扱える。
- `shared`は既存の1次元経路と同じ値を出し、既存の設定・既存のvariantの出力の値、CLIの引数、成果物`pl_top3_model`と当日の予測は変えない。
- 2つの候補を同じ期間・同じ基準・seed 0と1で比較し、ADR-054の規則で選べる。

### Negative

- 公開の確率・校正・指標関数、`fit_native_pl_booster`、`PLBoosterFit`、評価設定、report、`predictions.parquet`、比較入力の契約を拡張する。
- 多出力ではすべての出力を同じLightGBMの設定と反復数で学習するため、追加スコアの木の正則化を別にできず、追加スコアが学習しすぎる、または足りない可能性がある。
- `score`だけでは新方式の1着・3着の段のスコアを表さず、2列と組み合わせて解釈する必要がある。
- 探索的Stage Aに合格しても運用への反映は行わず、最終学習、当日の予測、連勝式の順序確率、同時ケリー、市場との合成は後続のタスクの範囲になる。

### Neutral / Follow-on effects

- `model backtest-betting`の`sizing: joint`では、`score_mode`・`temperature_mode`が既定でないvariantとの組み合わせを拒否する。運用のバックテスト（`all_columns`・`single`）は影響を受けない。
- 市場との合成は段の追加スコアを使わず、運用への反映の範囲とする。
- 実データの計測ではローカルの運用のcheckoutの`output/`にあるdatamartと#49の評価を読み、別の出力名に書く。運用の成果物は変えない。

---

## Alternatives Considered

### Option A: 1つの温度との組合せ

Summary:

段の追加スコアを1つの温度と組み合わせる。

Advantages:

- 段ごとの温度を追加せずに方式を評価できる。

Disadvantages:

- 試作で2着の段が有意に悪化した。

Reason not selected:

今回の候補にはしない（variantとしては動く）。

### Option B: 事後の残差のbooster（積み重ね）

Summary:

保存済みの予測へ事後に残差のboosterを重ねる。

Advantages:

- 保存済みの予測から追加スコアを見積もれる。

Disadvantages:

- 学習に前のfoldの予測が要り、最終学習の手順が複雑になる。

Reason not selected:

最終学習の手順を複雑にするため。

### Option C: 2着の段にも追加スコアを持つ方式

Summary:

1〜3着の段のスコアを`(s+d₁, s+d₂, s+d₃)`として学習する。

Advantages:

- 3段に対して対称な形で表現できる。

Disadvantages:

- `s' = s+d₂`、`d₁' = d₁-d₂`、`d₃' = d₃-d₂`と置けば`(s'+d₁', s', s'+d₃')`と書け、`first_third_stage_offsets`と同じ段ごとのスコアの集合になる。`d₂`は識別できず、表現力を増やさないのに出力を1つ増やす。

Reason not selected:

`first_third_stage_offsets`と同じ表現力で、識別できない`d₂`のために出力を増やすため。

### Option D: 損失に段ごとの倍率を入れる案と、2・3着を条件付きの別のモデルにする案

Summary:

損失に段ごとの倍率を入れ、木の学習と倍率の推定を交互に行う方式（ADR-055 Option A、#127の案1）と、2・3着を条件付きの別のモデルにする方式（ADR-055 Option D）。

Advantages:

- 着順の段ごとの重要度や条件付きの構造を直接表せる。

Disadvantages:

- 損失に段ごとの倍率を入れる方式は、学習の目的と手順を変える。条件付きの別モデルは、モデルと成果物が増え、学習と当日の予測の変更が大きい。

Reason not selected:

段の追加スコアは試作で9指標の条件を満たし、変更も小さい。損失に段ごとの倍率を入れる案は#127で引き続き扱う。条件付きの別モデルは、ADR-055と同じくモデルと成果物が増え、学習と当日の予測の変更が大きい。1つのboosterで段の構造を持たせられるため、まず採らない。

### Option E: 異分散のThurstone型

Summary:

Issue #84の「忠実」案で、当日の出来のばらつきを馬ごとに持つ。

Advantages:

- 当日の出来のばらつきをモデル化できる。

Disadvantages:

- 数値積分が要り、計算が重い。

Reason not selected:

Issue #84の「妥協」案である1着の段の追加スコアは、同じ効果を近似的に表す安価な方法なので、まず試す。

---

## Implementation Notes

### 配置と責務

- `models/probability/plackett_luce.py`: `StageScores`、3つの関数の段ごとのスコアへの対応、`stage_offset_derivatives`（numpyだけ、I/Oなし）。
- `models/probability/calibration.py`: 2つの校正の関数の引数の型の拡張。
- `models/evaluation/probability_metrics.py`: `race_probability_metrics`の引数の型の拡張。
- `models/backends/lightgbm.py`: `score_mode`、多出力のobjective（微分は確率のモジュールを呼ぶ）、予約キー、`PLBoosterFit`の予測。
- `models/experiments/pl_evaluation.py`: `PLVariant.score_mode`、foldの切替、reportと予測表の追加項目。
- `configuration/pl_evaluation.py`・`cli/pl_evaluation.py`: variantの任意キーの検査と受け渡し。
- `models/experiments/pl_training.py`: `score_mode`の拒否。
- `models/experiments/pl_comparison.py`・`cli/pl_comparison.py`: 2列の読込、reportの`score_mode`との照合、計算し直し。
- `models/experiments/report_tracking.py`: `score_mode`のparam。
- `cli/betting_backtest.py`: 同時ケリーと段の構造を持つvariantの組合せの拒否（reportの検査、境界の責務）。
- `configs/pl_evaluation/stage_offsets.yaml`・`configs/pl_comparison/stage_offsets.yaml`（新規）。

### 公開・永続化する契約

- PLの確率の関数・校正の関数・`race_probability_metrics`が`StageScores`を受け取る（1次元の入力の結果は変えない）。公開の関数`stage_offset_derivatives`を加える。
- `fit_native_pl_booster`のキーワード引数と`PLBoosterFit`の追加。予約キーに`num_class`・`num_classes`を追加する（ADR-035 Decision 3の拒否の範囲が広がる。今の設定には無いキー）。
- 評価の設定のvariantに任意キーを追加する。
- `pl_probability_evaluation`のreportに`variants[].score_mode`、`predictions.parquet`に2列を追加する（format_version 1のまま。ADR-035 Amendment 1・3と同じ扱い）。
- `pl_variant_comparison`の入力として、2列を任意に受け付け、reportの`score_mode`と照合する。
- `model backtest-betting`は、`sizing: joint`と、`score_mode`・`temperature_mode`が既定でないvariantの組合せを拒否する。
- 既存の設定・既存のvariantの出力の値は変えない。CLIの引数も変えない。成果物`pl_top3_model`と当日の予測は変えない。

実装は、このADRと関連ADRのAmendmentを先に書き、段階ごとの変更を行い、実データの計測と探索的Stage Aの判定を行う。

---

## Validation

- unit test:
  - `StageScores(s, s, s)`の結果が、1次元の`s`の結果と一致する（`float`の温度と`StageTemperatures`の両方）。
  - 段ごとのスコアの結果が、スカラーの参照実装（頭数3〜18）と全順列の列挙（頭数3〜6、1つの温度と段ごとの温度）に一致する。
  - 勾配とHessian対角項の各列と、`stage_offset_derivatives`の3つの列が、中心差分と一致する。
  - 確率の不等式と和、極端な値での有限性、入力の検査、`d₃`がすべて0のときに3着の段が`s`とビット単位で同じになること。
  - 2つの校正の関数が、`StageScores`の合成データで温度をおおむね回復する。
- integration test:
  - 2出力の合成データで、`d₁`が1着だけを決める特徴量を学び、validのNLLが`shared`より小さい。3出力も学習でき、どちらも決定的である。
  - `shared`の評価は、`score_mode`を省略した評価とreport・予測表が同じで、2列はすべて0.0である。
  - 新方式の確率・指標・温度が、予測表の`score`・2列と温度から再現でき、温度はvalidの`StageScores`で決まる。
  - 設定の受付と拒否、最終学習の拒否、比較の照合と計算し直し（古い評価を含む）、記録、同時ケリーの拒否。
- 実データでの比較（ADR-054 Amendment 1の探索的Stage A）は、[段の追加スコアの比較](../experiments/pl-stage-offsets.md)に記録した。
  対象はtest 2021〜2025年の15,108レースで、seed 0と1の両方で行った。
  - 両seedの`all_columns`は、#49の評価と`best_iteration`・温度・校正後の勝者のLog Lossが完全に一致した。
    seed 0の2つの候補の9指標の差は、設計の前の試作と小数点以下5桁まで同じだった。
  - 勝者のLog Lossの差は、2出力がseed 0で−0.01832 [−0.02162, −0.01497]、seed 1で−0.01941 [−0.02279, −0.01602]、
    3出力がseed 0で−0.01921 [−0.02256, −0.01601]、seed 1で−0.01797 [−0.02133, −0.01460]だった。
  - 3連複のLog Lossは、2出力が+0.00050 [−0.00134, +0.00234]と−0.00084 [−0.00277, +0.00105]、
    3出力が+0.00143 [−0.00083, +0.00362]と+0.00121 [−0.00103, +0.00351]で、どれも区間が0をまたいだ（seed 0、seed 1の順）。
    2着の段のNLLも区間が0をまたいだ。他の指標はどれも有意に良くなった。
  - 市場との勝者のLog Lossの差は、基準の+0.0145と+0.0141（市場が良い）から、2出力で−0.0038と−0.0053、3出力で−0.0047と−0.0039になり、
    どれも有意にモデルが良くなった。
  - 過去5走の勝率0の馬の勝ちのA/Eは0.918（z −6.0）から0.970（z −2.2、2出力）に、6歳馬は0.814から0.911になった。
  - 評価1回（3 variant × 5 fold）は1,090〜1,119秒、ピークの作業セットは2.19GB、ピークcommitは3.82GBだった。
  - **探索的Stage Aは2つの候補とも合格**。ADR-054 Decision 4により、勝者のLog Lossの差の2つのseedの平均が小さい2出力
    （−0.01886。3出力は−0.01859）を選ぶ。採否は2026年のStage Bだけで決め、運用はこの結果では変えない。

---

## Risks

| Risk | Impact | Mitigation |
| --- | --- | --- |
| 選択の楽観（D5の探索的Stage A） | 設計の前の見積りと試作は、Stage Aと同じtest 2021〜2025年の結果を見て、方式と温度を決めた。seed 0の比較は試作の再現になり、独立した確認にはならない。seed 1は、学習の乱数による揺らぎの確認にとどまる。95%区間は、方式を選んだことを考慮していない。2つの候補のうち良い方を選ぶので、選んだ候補の差はさらに楽観的になる。 | 採否は2026年のStage B（ADR-054、基準は変えない）だけで決める。この期間は一度も見ていない。 |
| 追加スコアの学習しすぎ、または不足 | 出力はすべて同じ設定と同じ反復数で学習する。追加スコアの木の正則化を別にできない。 | 試作では、勝者のLog Lossが事後の見積り（−0.0185）と同じ程度に改善したので、大きな問題はないと見込む。 |
| 共通スコアのHessian近似 | 共通のスコア`s`のHessianは、段ごとの対角項の和（出力の間の交差項は無視）である。 | LightGBMの多出力は出力ごとの対角を使うので、標準的な近似とする。 |
| `score`の意味の取り違え | 新方式のvariantでは、`score`は2着の段のスコア`s`で、1着・3着の段のスコアは`score`に2列を足した値である。 | 文書に明記する。比較は2列も読み、バックテストは`p_*`を読む。 |
| 同時ケリーと段の構造を持つvariantの組合せ | `per_stage`のvariantにも拒否が及ぶ。 | `score_mode`・`temperature_mode`が既定でないvariantとの`sizing: joint`を予測表を読む前に拒否する。運用のバックテスト（`all_columns`・`single`）は影響を受けない。 |
| PR #119との切替順序 | PR #119（#83、ADR-051）は、同じ`pl_evaluation.py`・設定・文書を変えており、切替の夜にマージする予定である。 | 先にマージされた方に、もう一方を合わせる必要がある。 |
| 運用への反映の遅延 | 運用への反映は、合格した場合の後続のタスクになる。年末の作り直し（ADR-048、2026年の最終開催日の後）でStage Bを行うには、その前に後続のタスクを終える必要がある。 | 日程が合わなければ、運用への反映は2027年の作り直しまで遅れる。 |
| 実データの計測の入力と出力の境界 | 実データの計測では、ローカルの運用のcheckoutの`output/`にあるdatamartと#49の評価を読み、別の出力名に書く。 | 運用の成果物は変えない。 |

---

## Security / Privacy Impact

この決定では、セキュリティやプライバシーの契約を変更しない。

---

## Operational Impact

運用への反映は行わない。運用の評価・バックテスト・推定器・当日の常駐CLIは変えず、改善案の計測は運用の出力とは別の出力名に書く。

---

## Migration / Rollback

### Migration

なし。探索的Stage Aの比較を実装し、合格した候補の運用への反映は別のタスクで扱う。

### Rollback

運用への反映はこのADRの範囲外である。比較の方式を変更する場合は、新しい候補と手順を別の決定で扱う。

---

## Documentation Changes

- [x] `README.md`
- [x] `ARCHITECTURE.md`
- [x] `docs/experiments/pl-probability-model.md`
- [x] `docs/experiments/pl-stage-offsets.md`
- [x] ADR-035 Amendment 4とDecision History
- [x] ADR-052 Amendment 2とDecision History
- [x] ADR-053 Amendment 1とDecision History
- [x] ADR-054 Amendment 1とDecision History

---

## Follow-up Actions

- [x] 探索的Stage Aに合格した2出力（`first_stage_offset`）について、運用への変更（最終学習、当日の予測、連勝式の順序確率、同時ケリー、市場との合成）と2026年のStage BをIssue #129として起票した（2026-12-20）。
- [ ] 2026年のStage Bを2027年向けの作り直しで行い、結果を記録する（#129、[実験の記録](../experiments/pl-stage-offsets.md)の「2026年のStage B」）。
- [ ] #127をどう扱うかを人間が決める。今回の候補では、#49で残った3連複と3着以内の悪化はなくなった。

---

## Decision History

| Date | Status | Notes |
| --- | --- | --- |
| 2026-12-09 | Accepted | D1〜D4・D6として、PLの段ごとの追加スコアを評価variantで比較する契約、候補、実験設定、探索的Stage Aの前提を決定 |
| 2026-12-20 | Accepted | 実データのtest 2021〜2025年（seed 0と1）で探索的Stage Aを行い、2つの候補とも合格した。ADR-054 Decision 4により2出力`first_stage_offset`を選んだ。採否は2026年のStage Bで決め、運用は変えない |
| 2026-12-20 | Accepted | [ADR-051](ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)が運用の既定を44列の`all_columns`にした。基準と候補の36列は、Stage Aを行った当時の運用の列である。人間は、2026年のStage Bを`stage_offsets` profileの44列（基準`all_columns`と`first_stage_offset`）で行うと決めた（ADR-051の決定8）。リスクの「PR #119との切替順序」は、この合わせ込みで解消する |
| 2026-12-21 | Accepted | 人間が#129を分割した。2026年のStage Bの設定（`stage_offsets_stage_b`: test 2026、`all_columns`と`all_columns_first_stage_offset`、seed 0と1）と手順を、2026年のデータの前に固定した。運用への反映は、Stage Bに合格した後の別のタスクで行い、年の途中に切り替える（ADR-048の例外はそのタスクのADRで決める）。リスクの「運用への反映の遅延」は、Stage Bの準備を年末の前に終え、運用への反映を年の途中の切替にすることで置き換わる（年の途中の切替はそのタスクのADRで決める） |
