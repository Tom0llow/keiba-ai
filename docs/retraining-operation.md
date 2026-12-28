# 年次の再学習手順

## 目的と範囲

[ADR-048](decisions/ADR-048-rebuild-and-retrain-once-a-year-after-the-last-race-day.md)に従い、年に1回、学習用datamart、PLモデル、当日の購入案の推定器を作り直して同時に切り替える手順である。対象は前年の最終開催日の翌日（JST）から翌年の最初の開催日より前までとする。提示額は常に0円であり、この手順で購入の判断や購入の実行はしない。

この手順は人が実行する。作り直しと切替を自動化しない。当日の特徴量、予測、購入案の常駐CLIは[当日の運用手順](race-day-operation.md)に従う。

## 時期と所要時間の目安

最終開催日の翌日（JST）以後に開始し、最初の開催日より前に終える。historical-oddsは実行日の前日までのレースだけを対象とするため、最終開催日の当日の夜に始めると、その日のレースが取得から漏れる。2027年向けの初回では、2026年の最終開催日の翌日以後に実行する。年ごとに`Y`を翌年として読み替える。

- datamartの全期間再構築は約2.6〜3.1時間、ピークcommitは約8 GBである。
- PL評価は、2 variantのときに約20分だった。[ADR-051](decisions/ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)で7 variantにしたため、約1時間かかる（試行の実測で約59分・ピークcommit約4 GB、[計算済みの列の追加の試行](experiments/pl-added-columns.md)）。購入方策のバックテストは約7分、推定器の作成は約3〜3.5分（いずれも2 variantの評価結果での実測）、最終学習は約2分である。7 variantの評価結果でも、バックテストは約3分、推定器の作成は約3分、ピークcommitはどちらも約3.5 GBだった（試行の実測）。
- MLflowへの記録（手順7）は、44列の版の評価（7 variant）が約6秒、バックテストが約3秒だった。
- 最終開催日より前からhistorical-oddsを進めておく。race-day-oddsまたは開催日の常駐CLIと、datamartの構築を重ねない。

## 2027年向けの作り直しでの注意（ADR-051）

閉じた数値列に8列を加えて`all_columns`（44列）を運用の既定にした変更（[ADR-051](decisions/ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)）は、2026-12-21にmainへマージした。運用のcheckoutは同じ日に更新し、3成果物は2026-12-23に44列の版へ切り替えた（ADR-051 Amendment 1、「版の履歴」の2行目）。2027年向けの作り直しは、運用のcheckoutで、下の「手順」のとおりに行う。ADR-051のための別のcheckoutは要らない。

- 前年の記録には、44列の評価`output/pl-evaluation-2016-2025-r2`、バックテスト`output/ev-betting-backtest-2016-2025-r5`、推定器`output/ev-betting-estimator-2026-r2`を使う（[運用の成果物の作り直し](experiments/pl-added-columns.md)）。切替の前の運用の記録（`output/pl-evaluation-2016-2025-graded-final3`など）の`all_columns`は、元の36列である。44列の評価とバックテストは、2026-12-25に手順7と同じコマンドでMLflowへ記録した。
- 2027年向けの切替から切り戻すときは、「版の履歴」の2行目の版へ戻す。この版も44列なので、ADR-051の前のコードへは戻さない。

## 手順

以下の値は初回の`Y`=2027を例にする。翌年以降は、対象終了日、test年、valid年、出力名の末尾を年`Y`に合わせて読み替える。各段階のstdoutの要約と、以下で示すSHA-256の値を残す。CLIへ渡すSHA-256は小文字の16進でなければならない。`Get-FileHash`は大文字を出すので、`(Get-FileHash <ファイル> -Algorithm SHA256).Hash.ToLower()`で得る。失敗した段階は、同じ入力と設定で新しい`--output`を指定してやり直す。

手順2の前に、作り直しに使うcheckoutへ最新のmainを取り込む（運用のcheckoutでは`git pull`と`uv sync --locked`）。取り込みの前と後の`git rev-parse HEAD`を控える。運用のcheckoutの取り込む前のコミットは、前年の版へ切り戻すときに戻すコードである。

手順2から切替までは、作り直しに使うcheckoutのコードを変えない。途中でmainの変更を取り込み、それが特徴量・datamart・学習・予測のコードに関わるなら、手順2から作り直す。コードの変更は、各段階の検査では検出しきれないためである。学習用datamartの列が動いているコードと違えば、特徴量の常駐CLI・`model evaluate-pl`・`model train-pl`・`model compare-pl-variants`は拒否するが、`model backtest-betting`と`model fit-betting-estimator`は照合しない。列を変えない計算・学習・予測のコードの変更は、どのCLIも検出しないことがある。

### 1. 固定snapshotを作る

最終開催日の翌日（JST）以後に`latest`を実行し、続けてhistorical-oddsの予定を確認して取得を実行する。完全Parquetのsnapshotは`latest`も公開する。historical-oddsの実行のうちでは、`--plan-only`でない実行が全年の取得を終え、公開を待つ年があるときにだけ再構築して公開する。`--plan-only`と`--confirm-provider-missing`は公開しない。CURRENTのIDは、最後のhistorical-oddsの実行の後に読む。

```powershell
uv run python src/main.py --retrieve --mode=latest
uv run python src/main.py --retrieve --mode=historical-odds --plan-only
uv run python src/main.py --retrieve --mode=historical-odds
```

- 実行する日付（JST）が最終開催日の翌日以後であることを確かめる。historical-oddsは実行日の前日までのレースだけを対象とし、`--plan-only`の出力は年と件数だけでレースを示さない。
- `failed/empty_response_unverified`で止まった項目は、[READMEの`--confirm-provider-missing`の手順](../README.md)に従ってJRA-VAN側の欠落を確認するまで完了扱いにしない。`--confirm-provider-missing`を使ったら、その後に`--plan-only`なしでhistorical-oddsを実行し直す。
- それ以外の`failed`（表の欠落、不正なスキーマ、archiveやプロセスの失敗）は、欠落の確認に回さない。原因を直してhistorical-oddsを実行し直す（実行が中断された場合は`--recover`を付ける）。
- 最後の`--plan-only`なしの実行が、終了コード0で、`Complete Parquet rebuild failed.`を出さずに終わったことを確かめる。

その後、次を実行し、`--plan-only`の出力のJSONが`"year": null`と`"requested_specs": 0`を示すことを確かめてから、CURRENTのIDを控える。`--plan-only`はrawだけを見るので、取得の完了だけを示す（`status`は常に`plan`である）。公開は、上の最後の`--plan-only`なしの実行で確かめる。

```powershell
uv run python src/main.py --retrieve --mode=historical-odds --plan-only
Get-Content data/processed/CURRENT
```

以後のdatamart、評価、バックテスト、推定器、最終学習は、このIDのsnapshotだけを読む（評価・バックテスト・推定器は、datamartとreportに記録されたsnapshotを読む）。

### 2. 学習用datamartを全期間で作り直す

対象2006-01-01〜2026-12-31、履歴2005-01-01からを、固定したsnapshotと`measure`で1回だけ構築する。年別出力を束ねたり、途中から再開したりしない。

```powershell
uv run python src/main.py datamart build-reference `
  --config-name measure `
  --override processed_root=data/processed `
  --override snapshot_id=<CURRENTのID> `
  --override target_start=2006-01-01 `
  --override target_end=2026-12-31 `
  --output output/reference-datamart-2006-2026

(Get-FileHash output/reference-datamart-2006-2026/manifest.json -Algorithm SHA256).Hash.ToLower()
```

2027年向けの作り直しでは、所要時間に加えてCPU時間とピークcommitを、子孫のプロセスまで含めて測り、「記録として残すもの」に残す。運用中の44列のdatamartはADR-051の試行で構築したもので、そのときは測れなかった（[計算済みの列の追加の試行](experiments/pl-added-columns.md)）。venvの`python.exe`は実体のインタープリタを子として起動するため、起動したプロセスだけを測ると、CPU時間は0になり、ピークcommitも実体より小さく出る。Windowsのジョブ（Job Object）を作り、構築のプロセスを停止状態で起動してジョブに入れてから再開し、終了後にジョブ全体のCPU時間とピークcommitを読む（Win32 APIの`CreateJobObject`・`AssignProcessToJobObject`・`QueryInformationJobObject`。起動後にジョブに入れると、先に起動した子がジョブの外に残る）。この計測は、人間の依頼でClaude Codeが自分の道具で行ってよい。測れなかったときは「未計測」と記録し、構築とその後の手順は止めない。

### 3. PL確率を評価する

手順2のstdoutの要約の`manifest_sha256`（上の`Get-FileHash`の値と同じ）を`<datamartのmanifest SHA-256>`に入れ、test年2016〜2026の評価を行う。`model evaluate-pl`はSHA-256を出力しないので、次の段階に渡す2つのファイルのSHA-256を`Get-FileHash`で得る。

```powershell
uv run python src/main.py model evaluate-pl `
  --config-name measure `
  --override processed_root=data/processed `
  --override datamart_path=output/reference-datamart-2006-2026 `
  --override datamart_manifest_sha256=<datamartのmanifest SHA-256> `
  --override 'test_years=[2016,2017,2018,2019,2020,2021,2022,2023,2024,2025,2026]' `
  --output output/pl-evaluation-2016-2026

(Get-FileHash output/pl-evaluation-2016-2026/predictions.parquet -Algorithm SHA256).Hash.ToLower()
(Get-FileHash output/pl-evaluation-2016-2026/report.json -Algorithm SHA256).Hash.ToLower()
```

### 4. 購入方策をバックテストする

手順3の`predictions.parquet`と`report.json`のSHA-256を入れ、同じtest年2016〜2026でバックテストする。`model backtest-betting`もSHA-256を出力しないので、`report.json`のSHA-256を`Get-FileHash`で得る。

```powershell
uv run python src/main.py model backtest-betting `
  --config-name measure `
  --override processed_root=data/processed `
  --override pl_evaluation_path=output/pl-evaluation-2016-2026 `
  --override pl_predictions_sha256=<predictions.parquetのSHA-256> `
  --override pl_report_sha256=<report.jsonのSHA-256> `
  --override 'test_years=[2016,2017,2018,2019,2020,2021,2022,2023,2024,2025,2026]' `
  --output output/ev-betting-backtest-2016-2026

(Get-FileHash output/ev-betting-backtest-2016-2026/report.json -Algorithm SHA256).Hash.ToLower()
```

### 5. 2027年の推定器を作る

手順4の`report.json`のSHA-256を入れ、最後のtest年の翌年である2027年の推定器を作る。

```powershell
uv run python src/main.py model fit-betting-estimator `
  --backtest output/ev-betting-backtest-2016-2026 `
  --backtest-report-sha256 <バックテストのreport.jsonのSHA-256> `
  --pl-evaluation output/pl-evaluation-2016-2026 `
  --processed-root data/processed `
  --output output/ev-betting-estimator-2027

(Get-FileHash output/ev-betting-estimator-2027/manifest.json -Algorithm SHA256).Hash.ToLower()
```

### 6. PLモデルを最終学習する

同じdatamartから、train 2006〜2025年、valid 2026年の最終PLモデルを作る。`<datamartのmanifest SHA-256>`は手順3と同じ値である。

書込みが欠損の枝の照合で拒否された場合は、[ADR-038](decisions/ADR-038-train-and-persist-the-final-top3-pl-model.md) Amendment 1のとおり、`configs/pl_evaluation/measure.yaml`と`configs/pl_training/final.yaml`の`lightgbm`に同じ`bin_construct_sample_cnt`（最終学習のtrainの行数以上）を入れ、手順3〜6をやり直す。手順3〜5の出力先は既にあり、各CLIは既存の出力先を拒否するので、やり直す段階の出力名の末尾に`-r2`のような版の番号を付ける（例: `output/pl-evaluation-2016-2026-r2`）。手順4〜6に渡すSHA-256は、やり直した出力から得る。最初の手順5の推定器は使わない。設定の変更は作り直しの後のPRに含める。やり直しが終わるまでは「間に合わないとき・切り戻し」に従う。2027年には2026年の推定器を使えないため、Amendment 1の「今の推定器」で運用を続けることはできない。

```powershell
uv run python src/main.py model train-pl `
  --config-name final `
  --override datamart_path=output/reference-datamart-2006-2026 `
  --override datamart_manifest_sha256=<datamartのmanifest SHA-256> `
  --override valid_year=2026 `
  --output output/pl-final-model-2006-2026

(Get-FileHash output/pl-final-model-2006-2026/manifest.json -Algorithm SHA256).Hash.ToLower()
```

### 7. 評価とバックテストをMLflowに記録する

手順6が成功した後に、手順3の評価と手順4のバックテストを、前年の版と並べて比べられるようにローカルのMLflowへ記録する（[ADR-050](decisions/ADR-050-record-evaluation-and-backtest-reports-in-mlflow.md) Amendment 1）。`-r2`などでやり直したときは、切替に使う版の出力を指定する。

```powershell
uv run python src/main.py model track-report --report-dir output/pl-evaluation-2016-2026
uv run python src/main.py model track-report --report-dir output/ev-betting-backtest-2016-2026
```

- どちらも終了コード0で終わり、評価は`tracked: experiment=pl-evaluation`（`children`は評価のvariantの数）、バックテストは`tracked: experiment=betting-backtest`で始まる行を出すことを確かめる。記録済みのreportには、何もせずに`already recorded`を出す。
- この手順は切替の条件ではない。出力ディレクトリを読むだけなので、「切替の前の確認」や切替を待たせず、切替の後に行ってもよい。失敗したとき（終了コード1、Ctrl+Cで止めたときは130。作ったrunは`FAILED`になる）も切替を止めず、原因を直してから同じコマンドで記録し直す。
- 記録した後に作り直したときは、切替に使う版も記録する。前の版のrunは残してよい。出力ディレクトリの名前が付くのは、評価の親runとバックテストのrunだけである。評価の指標を持つ子runの名前は、どの版でもvariantの名前なので、親runで版を区別する。
- 正本は出力ディレクトリとそのSHA-256で、MLflowはそこから作り直せる派生の索引である。「切替の前の確認」で前年の記録と並べる値は、MLflowではなく正本で確かめる。評価とバックテストの値は`report.json`、推定器の`method`・`α`・`β`は推定器の`manifest.json`にある（バックテストの`report.json`にある係数は、test年ごとに当てはめた別の値である）。PLモデルと推定器はMLflowに登録しない（[ADR-038](decisions/ADR-038-train-and-persist-the-final-top3-pl-model.md)の決定6）。
- 2026年のStage Bの2つの評価は、[段の追加スコアの比較](experiments/pl-stage-offsets.md)の「2026年のStage B」のコマンドで記録する。variant同士の比較のreportは、`model track-report`では記録できない（#121）。
- UIの起動は[README](../README.md)の「評価とバックテストの結果をMLflowに記録する」に従う。runのtagに出力ディレクトリの絶対パスが入るので、MLflowの内容は外へ共有しない。

## 段階3の候補の確認（Stage B）

2027年向けの作り直しでは、手順6が成功した後に、ADR-054のStage B（ADR-056の2出力`first_stage_offset`、Issue #129）を`stage_offsets_stage_b` profileで行う。手順、コマンド、判定は[段の追加スコアの比較](experiments/pl-stage-offsets.md)の「2026年のStage B」に従う。

所要時間の目安は、1 fold × 2 variant × 2 seedの評価と2回の比較で、合わせて十数分である。探索的Stage Aの実測では、1 variant × 1 foldは`all_columns`が37〜70秒、2出力が55〜96秒、比較は約70秒からであった。

Stage Bの結果は切替を変えない。切替と並べて行う必要はなく、切替の前の確認や切替を待たせない。結果の記録は作り直しの後のPRに含める。

## 切替の前の確認

前日の夜に切り替える前に、次を確かめる。

- `datamart build-reference`・`model fit-betting-estimator`・`model train-pl`のstdoutの要約の`manifest_sha256`が、各`manifest.json`の`Get-FileHash`の値（小文字）と一致する。`model evaluate-pl`と`model backtest-betting`はSHA-256を出力しない。それらのファイルは、次の段階が渡されたSHA-256で固定して照合する。
- 評価とバックテストの`report.json`のtest年が、2016〜2026年のちょうどすべての年である。途中の年が抜けても推定器の`target_year`は2027のままで、CLIは検出しない（2026年が抜けると`target_year`が2026になり、購入案の常駐CLIが2027年の`--date`で起動を拒否する）。
- 推定器の`target_year`が2027であること、最終モデルのvalid年が2026であることを確認する。
- バックテストの`report.json`の`config.pl_variant`と、PLモデルの`manifest.json`の`features.variant`が同じで、PLモデルの`features.excluded_columns`が評価の`report.json`の同名のvariantの`excluded_columns`と同じである。購入案の常駐CLIは名前の違いだけを起動時に拒否する。
- PLモデルの`training.label_usable_through`が、切替後の最初の開催日の最も早いfreezeより前である。
- 評価のtest年2026の成績、バックテストの回収率と95%区間、推定器の`method`・`α`・`β`を前年の記録と並べる。2027年向けの作り直しでは、前年の記録に44列の版を使う（「2027年向けの作り直しでの注意」）。この並べ方は確認のためで、加えた列の採否には使わない（ADR-051の決定5）。ADR-042〜045の採否、方策、方法の選択を変えうる差があれば、人間が判断する。

提示額は0円のままとし、この確認で方策や提示額を変更しない。

## 切替

開催日の前日の夜に、[当日の運用手順](race-day-operation.md)の特徴量、予測、購入案の常駐CLIへ渡す値を同時に替える。

| 新しい値 | 渡すCLIとオプション |
| --- | --- |
| `output/reference-datamart-2006-2026`とその`manifest.json`のSHA-256 | 特徴量の常駐CLI（`datamart build-reference-prediction-live`）の`--reference-datamart`・`--reference-datamart-manifest-sha256` |
| `output/pl-final-model-2006-2026`とその`manifest.json`のSHA-256 | 予測の常駐CLI（`model predict-pl-live`）と購入案の常駐CLI（`model propose-bets-live`）の両方の`--pl-model`・`--pl-model-manifest-sha256` |
| `output/ev-betting-estimator-2027`とその`manifest.json`のSHA-256 | 購入案の常駐CLI（`model propose-bets-live`）の`--estimator`・`--estimator-manifest-sha256` |

予測の常駐CLIだけでモデルを替えると、購入案の常駐CLIはモデルの不一致で各重賞を保留する。

`--snapshot-id`には、従来どおり当日の前日の夜に`latest`で固定したCURRENTのIDを渡す。学習に使ったsnapshot IDで置き換えない。開催日の途中には切り替えない。

## historical-oddsの対象年を延ばす

年`Y`の作り直しと切替を終えた後、年`Y`の最初の開催日の翌日（JST）以後で、年`Y`のレースをhistorical-oddsでbackfillする前に、対象年の終わりを`Y`へ延ばす。初回は、2027年の最初の開催日の翌日以後に行う。

次の順に実行する。

1. 進捗台帳`data/runtime/jvlink/historical-odds-progress.db`（`configs/data.toml`の`jvlink_runtime_dir`の下）を複製し、切り戻し用に保管する。
2. 当日の運用のcheckoutで、`configs/jvlink.toml`の`[historical_odds.batch].last_year`を`Y`にする。
3. `--plan-only`でhistorical-oddsを実行し、`policy differs`で拒否されずに予定が出ることを確かめる。この実行は台帳へ書き込まない。予定の年は未完了の最も古い年で、それより前の年がすべて取得済みのときに`Y`になる。
4. `--plan-only`なしでhistorical-oddsを実行する。この実行で既存の台帳に年`Y`を`pending`として加え、`policy_hash`を新しい設定へ移す。
5. `configs/jvlink.toml`の`last_year`と、それを確かめる`src/tests/integration/test_setting.py`の値を変えるPRを作る（作り直しの記録PRには含めない）。マージまで、当日の運用のcheckoutでは`configs/jvlink.toml`の変更を戻さない（戻すと延長した台帳が拒否される）。マージの後に当日の運用のcheckoutを更新するときは、historical-oddsのコマンドを実行していない間に、`git checkout -- configs/jvlink.toml`で手元の変更を捨ててから`git pull`する（手元の変更が残っていると`git pull`は上書きを拒否する）。

```powershell
uv run python src/main.py --retrieve --mode=historical-odds --plan-only
uv run python src/main.py --retrieve --mode=historical-odds
```

年`Y`の最初の開催日より前に`last_year`を上げない。台帳へ書き込むhistorical-oddsのコマンドは、通常の実行だけでなく`--recover`と`--confirm-provider-missing`も延長を行う。延長で加えた年`Y`は公開待ち（`pending`）になり、年`Y`の候補がまだなくても、次の`--plan-only`なしの実行が完全Parquetの再構築を行う（rawデータベースが大きいため長い時間がかかる）。最初の開催日の後であれば、年`Y`のレースの取得によってどのみち再構築が必要になる。

延長後は、古い設定や古いコードでは台帳の方針が一致せず拒否される。切り戻すときは、設定やコードだけでなく、手順1で複製した延長前の台帳も元の場所へ戻す。

## 間に合わないとき・切り戻し

新しい3成果物が揃わない、常駐CLIが起動に失敗する、または新しいモデルのラベル利用境界が最初の開催日に届かない場合は、特徴量と予測の常駐CLIを前年のdatamartとPLモデルで動かす。購入案の常駐CLIは起動しない。前年の推定器は新しい年の`--date`に対して起動できないためである。

新しい版へ切り替えた後に問題が出た場合も同じ手順で切り戻す。新しい版が間に合わないときも、切替の後に切り戻すときも、作り直しの前または切替でコードや依存を替えていたら、控えておいたコミットのコード・依存と成果物を必ず一緒に戻す。前年の版で運用した開催日を、この文書の「前年の版で運用した開催日」の表に記録する。

運用した学習用datamart、PLモデル、推定器のディレクトリは消さずに残す。[ADR-047](decisions/ADR-047-connect-wide-and-exacta-race-day-odds-to-expected-value-decisions.md)の評価では、当日に残した特徴量を、その開催日に結び付いたPLモデルで後から採点する。特徴量はモデルと同じ学習用datamartに結び付くため、ほかのモデルでは採点できない。各開催日のモデルは、「版の履歴」の表の切替日と、「前年の版で運用した開催日」の表で決まる（ADR-047の決定6の「その年の固定したPLモデル」は、ADR-048の決定7でこの意味に改めた）。

### 36列の版へ戻すとき

「版の履歴」の1行目の版（36列）は、ADR-051の後のコードでは動かない。特徴量の常駐CLIが、36列の学習用datamartを拒否する。この版へ戻すときは、コードを`83fb809`（44列のコードへ更新する前の、運用のcheckoutのコミット）へ、3成果物を1行目の版へ、必ず一緒に戻す。

1. [当日の運用手順](race-day-operation.md)の「止める・戻す」で自動の取得を止めて登録を消し（`83fb809`には`race-day`コマンドがない）、常駐CLIとrace-day-oddsが動いていないことを確かめ、運用のcheckoutの今のコミットを控えてから、コードと依存を戻す。以後のrace-day-oddsは手で起動する。

   ```powershell
   git rev-parse HEAD
   git checkout 83fb809
   uv sync --locked
   ```

   運用のcheckoutにあるこの文書も古い版に戻るので、続きはGitHubのmainの版で読む。

2. 推定器の取り違えは、起動時に検出されない（どちらの版の推定器も2026年用で、variantの名前も同じである）。`--estimator`と`--estimator-manifest-sha256`が1行目の値であることを、起動の前に確かめる。
3. 「版の履歴」の1行目の3成果物で常駐CLIを起動する。2026年の開催日では、この版の2026年の推定器を使えるので、購入案の常駐CLIも起動する。2027年の開催日では起動しない。
4. この版で運用した開催日を「前年の版で運用した開催日」の表に記録する。

`git checkout`の後の運用のcheckoutはブランチから外れ、`git pull`できない。この版のままmainの修正を取り込むには、先にADR-051の変更を取り消すPRが要る。44列の版へ進めるときは、`git switch main`・`git pull`・`uv sync --locked`を行い、3成果物も44列の版にする。このときも、推定器が44列の版のものであることを確かめる。

## 作り直しの後のPR

作り直しと切替の記録を残すPRを作る。次を更新する。

- `configs/pl_evaluation/measure.yaml`と`configs/betting_backtest/measure.yaml`の`test_years`（`configs/betting_backtest/measure.yaml`の「計測の後に値を変えない」という注記の対象は、ADR-043・044が計測の前に固定した値で、`test_years`と`pl_variant`は含まない）
- `configs/betting_backtest/measure.yaml`と`configs/pl_training/final.yaml`の運用既定が`all_columns`（44列）のままであり、それを固定して確かめるテスト（`src/tests/integration/test_pl_variant_configs.py`など）とREADMEの最終学習・バックテストの節が一致すること。列の群ごとのvariant（`without_post_position`など）を翌年以降の評価に残すかも決める（残すと評価の時間が延びる）
- `configs/pl_training/final.yaml`の`valid_year`
- 上の値の年を書いた先頭のコメント（`configs/pl_evaluation/measure.yaml`の「test 2016-2025」、`configs/pl_training/final.yaml`の「train 2006-2024 ... 2025」）
- 上の運用の年を固定して確かめるテスト（評価・バックテスト・最終学習のCLIの統合テストで、`measure.yaml`の`test_years`や`final.yaml`の`valid_year`の値を確かめているもの）。変えないと`Test`のCIが失敗する
- READMEのPLの評価と最終学習の節に書いた年（`measure.yaml`のtest年、`final.yaml`のtrainとvalidの年）
- 評価、バックテスト、最終学習の実験の記録
- この文書の「版の履歴」の表（新しい行を足し、前の行は残す）と、「前年の版で運用した開催日」の表

初回の作り直しで使う年の値は設定ファイルを先に変えず、手順の`--override`で渡す。

## 臨時の作り直し

年の途中には通常の作り直しをしない。LightGBMの更新、閉じた数値列・計算契約・特徴量の定義（`configs/features.toml`）の変更、ADR-038 Amendment 1による`bin_construct_sample_cnt`の変更のときは、同じ年の範囲（datamartの対象〜前年、test年2016〜前年、推定器はその年、validは前年）でこの手順を臨時に行う（ADR-048の決定9）。

- 年の途中に行うときは、新しい版へ切り替えるまで、今のdatamart、PLモデル、推定器で運用を続ける（購入案の常駐CLIも起動する）。切り戻しも今の3つへ戻す。
- 臨時の作り直しの手順2〜6は、当日の運用に使うcheckoutと環境とは別のcheckout・環境（変更のブランチのworktreeなど）で行う。`data/`と`output/`はgitの対象外で、取得の設定（`configs/data.toml`）はデータのパスをcheckoutからの相対パスで決める。そのため、手順1の取得とsnapshotの固定は当日の運用のcheckoutで行う。別のcheckoutでは、`processed_root`・`--processed-root`・`datamart_path`・`pl_evaluation_path`・`--backtest`・`--pl-evaluation`・`--output`に、運用のcheckoutの`data/processed`と`output/`の下を絶対パス（`C:/.../data/processed`のように`/`で区切る）で指定する。`Get-FileHash`のパスも、同じ絶対パスにする。成果物を別のcheckoutの中に置かない（worktreeを消すと中の成果物も消える）。年明けと同じ年の範囲なので、出力名は運用中の成果物と重なる。各CLIは既存の出力先を拒否するため、出力名の末尾に`-r2`・`-r3`のように版の番号を付ける（まだ使っていない次の番号を選ぶ。例: 運用中の`output/pl-final-model-2006-2026`に対して`output/pl-final-model-2006-2026-r2`）。計算契約・閉じた数値列・特徴量の定義を変えたcheckoutでは、特徴量の常駐CLIが今の学習用datamartを拒否する。LightGBMを更新した環境では、前の版のPLモデルを読めない（学習時のLightGBMのversionとの違いで拒否する）。当日の運用のcheckoutと環境は、切替の夜まで前のコードと依存のままにする。切替の夜にコード・依存と3成果物を一緒に替え、切り戻しは両方を戻す。
- 手順7の記録は、運用のcheckoutを作業ディレクトリにして行う。`model track-report`は、記録先を作業ディレクトリの`output/`の下に限るためである。運用のcheckoutの前のコードがreportを拒否するときは、切替でコードを替えた後に記録する。
- LightGBMの更新の後は、前の版のPLモデルで当日に残した特徴量を採点できない。ADR-047の評価のための後からの採点は、更新の前に済ませるか、前のLightGBMの環境で行う。
- 年明けの作り直しの中での欠損の枝の照合による拒否は、手順6に従う。

## 記録として残すもの

- historical-oddsの完了を確認したCURRENTのID、`latest`と各段階の開始・終了時刻。
- 各CLIのstdoutの要約、`Get-FileHash`で照合したSHA-256、使用した`--override`。
- datamart、PL評価、バックテスト、推定器、最終モデルの出力先。
- 評価のtest年、推定器の`target_year`、最終モデルのvalid年、前年との成績・回収率・95%区間・`method`・`α`・`β`の比較。
- 手順7の`tracked`または`already recorded`の行。記録に失敗したか、後に回したときは、その理由と、後で記録した日。
- 切替日、切り戻しの有無と理由、前年の版で運用した開催日、当日の常駐CLIの起動結果。
- 作り直しの前に最新のmainを取り込む前と、切替の前と後の、運用のcheckoutのコミット（`git rev-parse HEAD`）。
- 2027年向けの作り直しは、44列のdatamartの構築のCPU時間・ピークcommit（測れなかったときは「未計測」）。

## 版の履歴

運用した版を、切替のたびに1行ずつ足す。前の行は消さない。最後の行が運用中の版である。1行目は2026-11-21に確認した版で、固定snapshotのIDは学習用datamartの`manifest.json`の`snapshot.snapshot_id`から転記した。切替日は記録が残っていないため未記録とする。2行目からは、両方を記録する。

2行目は、ADR-051の44列への臨時の作り直し（#130）の版である。運用のcheckoutは2026-12-21に`83fb809`から`ffc3954`へ更新し、3成果物は2026-12-23に切り替えた。評価・バックテストと各段階の計測は[計算済みの列の追加の試行](experiments/pl-added-columns.md)の「運用の成果物の作り直し」に記録した。1行目の版へ戻すときは「36列の版へ戻すとき」に従う。

| 固定snapshot ID | 切替日 | 学習用datamart | datamart manifest SHA-256 | PLモデル | PLモデル manifest SHA-256 | 推定器 | 推定器 manifest SHA-256 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `098ce3f4b5d7480282269218d80cef05` | 未記録 | `output/reference-datamart-2006-2025` | `dc37514732fdb653ce9ed3a6e836a0f6f120a5613a905c5574d43cdc0f4b51b9` | `output/pl-final-model-2006-2025-r3` | `89656d49140504993c57695f320a83068e73e020cefb37f37ee9a55e6a2a2aee` | `output/ev-betting-estimator-2026-final` | `f87671a43af31fe373c4115f84a8aed6430443b68351adbde291f5aeabf3efa3` |
| `098ce3f4b5d7480282269218d80cef05` | 2026-12-23 | `output/reference-datamart-2006-2025-added-columns` | `be94e8aafc807ca54242acf503500a344f8545b920c95052d2c63a208deaf669` | `output/pl-final-model-2006-2025-r4` | `a002f78192d2ab8a8920d94ca5a3594b5db060591175d24e52390cc29c762f5b` | `output/ev-betting-estimator-2026-r2` | `73cb082c7ad5d8d57d779551bef1634c7439cc207229ac492e113291e6f76be9` |

## 前年の版で運用した開催日

切替の後に、前年の版（または臨時の作り直しの前の版）で特徴量と予測を運用した開催日を記録する。まだ記録はない。

| 開催日 | 使った学習用datamart manifest SHA-256 | 使ったPLモデル manifest SHA-256 | 理由 |
| --- | --- | --- | --- |
