# アーキテクチャ — keiba-ai

## 状態

このリポジトリは、開発自動化、ローカルでのJRA-VANレースデータ取得、rawからprocessedへの前処理、
学習と予測のためのParquet読込を含む。引き続き、Pythonの配布物としてはインストールされていない。

以前のローカルの試作版は、現行の要件の出典でも、設計の判断根拠でもない。製品の動作と永続的な
アーキテクチャ上の決定は、明示的な要件、またはAcceptedのアーキテクチャ決定記録（ADR）に
基づかなければならない。

## 現行の実行環境とツール

- Python: 3.12
- 環境・依存関係の管理ツール: uv
- データCLI: Typer
- フォーマッターとリンター: Ruff
- 型チェッカー: mypy
- テストフレームワーク: pytest
- 自動化: GitHub Actions、GitHubのruleset、GitHub Appによるエージェント識別

ロック済みの開発環境は`pyproject.toml`と`uv.lock`で定義する。プロジェクトにはビルドシステムが
ないため、`uv sync`は、このリポジトリをPythonの配布物としてインストールせずに依存関係を
インストールする。

リポジトリ全体の検証には次を使う。

```bash
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest
```

## 開発自動化

ADR-031とADR-067は、Claude CodeとCodexが協働する方法と、信頼を強制する場所を定める。役割と引き継ぎは
`docs/rules/agent-collaboration.md`に、Git、PR、CI、マージの規則は
`docs/rules/git-workflow.md`にある。

```text
.agents/skills/              # Codex専用スキル + 共用スキルの正本
.claude/
├─ skills/                   # Claude専用のcc-*スキル + 共用スキルへのリンク
├─ agents/reviewer.md        # 独立した読み取り専用のレビュー用サブエージェント
└─ settings.json             # Claude Codeの権限
.codex/                      # Codexの設定と実行規則（Git・gh・ネットワークなし）
.github/
├─ workflows/ci.yml          # 必須のQualityとTestのチェック
├─ CODEOWNERS                # 人間のオーナーがすべての変更を承認する
└─ rulesets/                 # main-protectionとmain-merge-restriction
scripts/github-app/github-app.ps1   # App JWTをインストールトークンへ交換するヘルパー
scripts/race-day/                   # race-day runのタスクの定義と登録（ADR-059）
```

- Claude Codeは、タスクの設計と調整、実装の検証、二系統の独立したレビューを行い、
  エージェントによるGit・GitHubへの書き込みをすべて`keiba-ai-agent` GitHub Appとして行う。
  Codexは、使えるときに、Gitの変更、`gh`、ネットワークアクセスを使わずに`.worktrees/<task-id>/`で
  実装し、読み取り専用のレビューを行う。使えないときは、人間に確かめずにClaude Codeが代わる。
- 人間が関わるのは、着手時の方向性の確認と、PRのレビュー・マージの2か所である。
- `.claude/settings.json`は、方向性の確認からPR作成までに必要なコマンドを許可する。スキルに書いた
  コマンドと許可が一致することを、`src/tests/integration/test_agent_workflow_contract.py`が検証する。
- `github-app.ps1`は、リポジトリの外に保管した秘密鍵でRS256のApp JWTに署名し、このリポジトリに
  限定した1時間有効のインストールトークンと交換する。Gitの資格情報プロトコルには
  `x-access-token`のpush URLに対してだけ応答し、allow-listにある`gh`のサブコマンドだけを
  実行する。Appには`workflows`権限がない。ADR-033により、AppはIssuesの読み書き権限を持ち、
  helperは`gh issue`の`create`、`view`、`list`、`comment`、`edit`だけを許可する。`check`は、トークンの
  権限で`contents`・`pull_requests`・`issues`が`write`であり、`workflows`がないことを検証する。
- `main`はサーバー側で保護される。最新のpushに対するcode ownerの承認と解決済みの会話を備えた
  PR、GitHub Actionsのappに紐づく厳格な`Quality`と`Test`のチェック、線形履歴、force pushと
  削除の禁止を必須とし、バイパスはない。二つ目のrulesetにより、管理者だけがPRを通じて
  `main`を更新できるため、Appはマージできない。
- 共用スキルは、`.claude/skills/`から`.agents/skills/`への、スキルごとの相対シンボリック
  リンクとする。`src/tests/integration/test_agent_skills_layout.py`がこの配置を検証する。

## 現行の機能境界

```text
configs/                        # 既存3 TOMLとHydra実験YAML
src/
├─ main.py                      # CLI組立・登録・起動
├─ cli/                         # options/json_io/notification/stage_inputsと機能別CLI
├─ configuration/               # TOML・共通パス・DataPaths・Hydra実験設定
├─ data/                        # 共通データ基盤
│  ├─ loader/                   # JSON・Parquet・SQLite物理読込
│  ├─ preprocessor/             # SQLite値からArrowへの純粋変換
│  ├─ saver/                    # JSON・Parquet物理保存
│  └─ storage/                  # snapshot生成・構造・CURRENT・原子的公開
├─ jra_van_retriever/            # 取得とロック・台帳・復旧
├─ make_features/               # 特徴量契約・生成・監査・テーブル
├─ make_datamart/                # 純粋結合・参考datamartと着順別モデルの入力の組立て・検証・保存契約
├─ models/                      # dataset・ranking・training・backends・evaluation・artifacts・experiments・probability・market・betting
├─ domain/                      # 共有RaceKey
└─ tests/
   ├─ unit/                     # 純粋処理と外部境界mockの分離テスト
   ├─ integration/              # 実ファイル・DB・process・機能接続のテスト
   └─ test_project_environment.py # 既存環境契約の確認
```

全ソースファイルの責務と移行対応、最終全ファイルツリーは
[PR #21リファクタリング記録](docs/refactoring-pr21.md)に記録する。
ADR-024はADR-008とADR-021〜023の配置判断を置換し、既存の計算・保存形式・CLIを維持する。
旧settings/utils/retriever/preprocesser/featuresパッケージは廃止した。
ADR-025がADR-024のデータ基盤とCLI共通処理・登録の配置判断を部分置換する。
data内の4責務と既存保存契約は継承し、configurationは独立したまま維持する。
ADR-026がルート設定のフォルダー名をconfigsへ変更し、src/tests内を分類する。
3 TOMLは内容と相対値を維持し、src/tests/unitとsrc/tests/integrationを既存のpytest・mypyで検査する。
環境確認テストは既存のsrc/tests/test_project_environment.pyに置く。
全件の分類と対応は[設定・テスト移行記録](docs/refactoring-pr21-configs-tests.md)に記録する。

### パッケージ間のimportの向き

| パッケージ | importしてよいパッケージ |
| --- | --- |
| `domain` | なし |
| `configuration` | なし |
| `data` | `configuration`、`domain` |
| `jra_van_retriever` | `configuration`、`domain` |
| `make_features` | `configuration`、`data` |
| `make_datamart` | `data`、`make_features` |
| `models` | `configuration`、`data`、`make_features` |
| `cli` | `configuration`、`data`、`domain`、`jra_van_retriever`、`make_datamart`、`make_features`、`models` |
| `main` | `cli` |

同じパッケージの中のimportは対象外とする。`tests`はどのパッケージからもimportしてはならず、
`src/tests/`自身は検査の対象外とする。`typer`をimportしてよいのは`cli`と`main`だけとする。
関数の中と`TYPE_CHECKING`の中のimportにも、同じ一覧を適用する。

[ADR-057](docs/decisions/ADR-057-enforce-import-directions-between-packages.md)と
`src/tests/integration/test_import_directions.py`がこの規則を定めて強制する。向きまたは`src/`直下の
パッケージを加える変更では、ADR-057のAmendment、ここにある表、テストの一覧を同じPRで更新し、循環を加えない。
パッケージの内側の境界は`docs/rules/architecture.md`に残す。

## 設定管理

`configs/data.toml`、`jvlink.toml`、`features.toml`のキー・値・相対パス値は変更しない。
`configuration/loader.py`だけがTOMLを物理読込し、ファイルと解析エラーをそのまま返す。
`path_resolver.py`は非空の文字列、ホーム展開、設定ファイルの親からの相対パス、絶対パスを扱う。
`data_paths.py`は共有のraw SQLite、processed、JVLink runtimeの必須パスを検証してDataPathsを作る。
`value_checks.py`は、評価・比較・バックテストのHydra設定が共有する検査（整数、4桁の年と連続する年、有限の数値と増加するリスト、確率の帯、bootstrap、SHA-256で固定したパス）を持つ。

`jra_van_retriever/config/profiles.py`はJVLinkConfig/JVLinkProfile/HistoricalOddsBatchと
TOMLからの変換、`validation.py`は取得固有の値と期間・DataSpec・モードの検証を所有する。
XML生成は`acquisition/setting_xml.py`が型付きprofileから行い、TOMLを読まない。
`make_features/catalog/loader.py`は共通TOML読込を使い、ID・名前・重複・順序を検証する。
独自の非空IDを受け付ける既存契約も維持し、F01〜F21限定の新制約は導入しない。
実装と定義の対応はcatalog/registry.pyが所有する。

共通TOML読込とパス解決の依存は`機能の設定 → configuration → 標準ライブラリ`の一方向である。
configurationは業務機能へ依存しない。暗黙の設定読込とsingletonは設けない。
ADR-027により`configuration/experiments.py`が明示呼出し時にHydra Compose APIで
`configs/experiments/`のYAMLとグループ・上書きを合成する。既存3 TOMLは変更しない。
実験の相対パスは呼出時cwdから解決し、生成物とMLflowのSQLite/artifactはcwdの`output/`内に限定する。
ADR-050により、PLの評価とバックテストの公開済み`report.json`も、`model track-report`で事後に同じMLflowの別の実験
（`pl-evaluation`・`betting-backtest`）へ記録する。出力ディレクトリが正本で、MLflowは派生の索引である。PLのモデルは登録しない（ADR-038）。

## データI/O・変換・スナップショット

データ経路は`JVLinkToSQLite → raw SQLite → SnapshotBuilder → versioned Parquet → DataLoader`。
モデルはraw SQLiteを直接読まない。これはADR-008の保存契約を維持する。

| 所有者 | 責務 |
| --- | --- |
| data/loader/read_sqlite.py | read-only接続と単一取引、表・列の列挙、rowid順のバッチ読込。Arrowと保存を扱わない。 |
| data/preprocessor/sqlite_to_arrow.py | TEXT/DATETIME宣言をnullable stringへ変換し、NULL・先頭ゼロ・列順を保持。I/Oを持たない。 |
| data/saver/write_parquet.py | 明示Arrow schema/table/batchの物理保存。空表もschemaを保存する。 |
| data/loader/read_parquet.py | 明示Parquetパスのtable/metadata/RecordBatchの物理読込。CURRENTを扱わない。 |
| data/storage/snapshot_builder.py | 読込・変換・保存・保存結果照合・完成版公開を統括。DataPreprocesserのAPI名も維持する。 |
| data/storage/snapshot_store.py | complete/race別保存構造、versionパス、CURRENT解決、表パスの所有。 |
| data/storage/file_replacer.py | 小さなファイルの排他的な作成（既存なら失敗）と、置換の直前に内容が期待どおりか確かめてからの一時ファイルと`os.replace`による原子的な置換（Windowsで拒否された置換は短い間隔で有限回だけ再試行し、一時ファイルを残さない）。ADR-046の購入の台帳が使う。書き手は同時に1つとし、読み直しと置換の間は排他しない。 |
| data/storage/snapshot_publisher.py | stagingの完成版rename後、os.replaceでCURRENTを原子的に更新する。読込中のためWindowsで置換が拒否された場合は、短い間隔で有限回だけ再試行し、失敗したら一時ファイルを消して旧CURRENTを残す。 |
| data/loader/processed_data_loader.py | DataLoader公開API。Storageから選択パスを取得し、物理readerへ渡す。 |
| data/loader/race_version.py | ADR-037の`current_race_version_id`と`read_race_version`。レース別のCURRENTを一度だけ解決するか、指定のversionを読み、指定列だけを読み、nullable stringとレースキーを検査し、ファイルのSHA-256を返す。CURRENTがなければNone。 |
| data/loader/read_json.py / data/saver/write_json.py | UTF-8 JSON object読込と、NaNをnullへ変換する汎用JSON保存。 |

完全snapshotの全表を一つのSQLite読取取引内で処理する。バッチは最大65,536行、
目安1,000,000セルを列数で割った従来の上限を維持する。保存後のrow countとschemaを照合する。
列がrowidを隠す場合は_rowid_/oidへ順にフォールバックし、利用不能なら失敗する。

完全版は`data/processed/snapshots/<id>/`、ポインタは`data/processed/CURRENT`。
レース別は`data/processed/realtime/<race-id>/versions/<id>/`と同階層のCURRENTを使用する。
対象RaceKeyのO1/O2 archiveと、raw DBにあれば同じレースの`ARCHIVE_CAPTURE_LOG`の行を1つの読取取引でフィルタし、全表の生成・検証成功後にだけ切り替える。
変換や公開の失敗では旧CURRENTを維持する。公開されなかった完成版の保持も従来通りである。
DataLoader.iter_batchesは最初の反復までパスを解決せず、batch_sizeを先に検証する。

Reader/Converter/WriterはStorage生成処理へ依存しない。DataLoader・fixed_snapshot・race_versionだけが読込APIの組立として
SnapshotStoreへ依存する。各packageの__init__は下位から上位への暗黙依存を作らない。

## 取得・進捗・復旧

`jra_van_retriever/retriever.py`のJraVanRetrieverはhistorical-basic/historical-odds/latest/realtime/
race-day-oddsを構成する。既存のDataRetriever名も同じクラスを指す。workflowsはモードごとの処理順序を所有する。
acquisitionはshellを使わないJVLinkToSQLite subprocess、raw DBのOSロック、O1/O2 archiveとXML生成を所有する。
credentialsをリポジトリへ読み込まず、ローカルのJV-Link環境を利用する。

historical-basicはbase profileだけを取得して完全版を公開する。
workflows/historical_basic.pyはbase専用とし、旧の非週次オッズ取得・skip-existingは
historical_odds_legacy.pyへ分離した。既存HistoricalRetrieverとretrieve_historicalの統合入口だけを
retriever.pyへ残し、元と同じ一時ディレクトリ内のbase→DB存在確認→odds順序を維持する。
latestは初回にseedからruntime XMLを作り、以降はruntime XMLを再利用し、seedを変更しない。
ADR-040により、latestはRACEに加えて調教（SLOP・WOOD）と競走馬マスタ（DIFN）も差分取得する。acquisition/setting_xml.pyは、`[latest.normal_start_floors]`の種別について、normalの節の読込位置を`max(保存された位置, 下限)`へ上げてからXMLを書く（位置が読めなければ書く前に拒否する）。
realtimeはhistoryの0B41/0B42を取得・archive後にcurrentの0B31/0B32を取得・archiveし、
一時XMLとskip-last-modified-updateを使用する。archiveは原列・順序を維持し、全行による重複排除を行う。

週次historical-oddsは次の所有者をCompositionで利用する。

| モジュール | 責務 |
| --- | --- |
| workflows/historical_odds.py | 共通ロックと年単位batchの順序・metrics・外部API互換委譲。 |
| historical_odds_plan.py | committed台帳の参照、純粋な年・レース選択、書込を行わない計画。 |
| historical_odds_request.py | request intent確定、XML/実行/archive、結果分類、要求結果確定。 |
| historical_odds_recovery.py | runner停止確認、staging隔離証拠の記録後のreset。 |
| historical_odds_publication.py | 同じロック内で完全性を再照合し、callback後に公開状態と派生報告を更新。 |
| progress/ledger.py | 台帳取引、対象年の延長と旧版移行、所有権、取得証拠とAPI return codeの永続化。 |
| progress/state.py | 値型と純粋な突合。 |
| progress/raw_observation.py | raw観測と接続を閉じた結果。 |
| progress/output.py | 台帳確定後の派生JSON/TOML。取得・復旧の判断元にはしない。 |
| contracts/odds.py / parsing/race_key.py | オッズ表・キー列の契約と、raw行から共有RaceKeyへの純粋変換。 |

ロックbind → 必要時runner停止確認 → raw観測 → 対象年の延長 → 旧台帳移行 → staging隔離証拠記録 → reset →
復旧確定 → 再観測 → bootstrap/reconcile → 要求開始確定 → 実行/archive →
失敗隔離/成功reset → 要求結果確定 → run確定 → 派生報告の順序を維持する。
未解決要求は全取得モードでfail-closedとし、復旧なしの書込を拒否する。

ADR-032のrace-day-oddsは、指定日の`NL_RA_RACE`の`HassoTime`から`[race_day_odds]`の各分前に
0B31〜0B36を1回のJVLinkToSQLite実行で取得し、既存O1/O2 archiveとは別の`ARCHIVE_CAPTURE_*`表へ保存する。
実行は`execution_timeout_seconds`をタイムアウトとするrace-day-odds専用のrunnerで行い、タイムアウトは`failed/jvlink_error`とする。
runnerは標準出力がTTYかどうかによらず同じ経路で実行し、どの例外でも子プロセスをkillして終了を確かめる（ADR-059）。
ADR-032 Amendment 2（ADR-037）により、`prediction_offset_minutes`があるときは各レースに予測用の取得を1件加える。発走のその分前（リポジトリの値5＝freeze）に`[realtime_history]`の0B41/0B42を取得し、同じ予定時刻の0B31〜0B36の取得より先に実行する。時系列はレースキーを確かめて`ARCHIVE_O1`/`ARCHIVE_O2`へ全行の重複除去で保存し、終了状態になるたびにロックを持ったまま、CLIから受け取ったpublisher（`SnapshotBuilder.update_race`）でレース別のParquetを公開する。公開の失敗は取得記録のreasonへ追記し、その日の取得は続ける。
`JVOpen`/`JVRTOpen`が`-211`または`-303`を返した取得は記録した後に残りの取得を実行せず終了し、stderrへ`race-day-odds stopped: <stop_reason>; see docs/race-day-operation.md`を出し、要約のJSONと終了コード1を返す（`--date`で起動し直したとき、予定時刻を過ぎた取得は`skipped_late`になる）。

| モジュール | 責務 |
| --- | --- |
| workflows/race_day_odds_plan.py | 取得予定の純粋な計画（種類`capture`/`prediction`）、発走時刻変更のTC行からの変更後の発走時刻・繰上げ・採用の記録の計算と`capture`の再計画（ADR-049）、遅延判定、ADR-013と同じ規則の結果分類、`JVOpen`/`JVRTOpen`の`-211`・`-303`（`JVLinkAgent`の停止）の判定。 |
| workflows/race_day_odds.py | 起動時復旧（`--recover`も使う公開の`recover`）、実行XMLの起動時検証、未処理の予定から最も早い時点を選ぶ待機、各時点の前のTC確認（`0B14`）と未完了のオッズ取得の再計画、繰上げのレースの予測用の取得の`held`、ロック内の1件ずつの取得の組立（XMLの生成は`running`の確定より前）、`-211`・`-303`の取得を記録した後の停止と停止理由の返却。時計とsleepは注入可能。 |
| acquisition/odds_archive.py | 取得用stagingの検証付き退避・初期化（0B31/0B41が共有する`RT_O1`などは1回だけ）、取得記録`ARCHIVE_CAPTURE_LOG`（24列の表への`effective_start_at`の追加）、TC確認の記録`ARCHIVE_TC_CHECK_LOG`と変更の蓄積`ARCHIVE_TC_INFO`、`0B14`の受け皿の表の削除、DataSpec別SAVEPOINTでのarchive（予測用の0B41/0B42は複数行の時系列として`ARCHIVE_O1`/`O2`へ）、種類ごとの終了済みの判定。 |
| acquisition/acquisition_lock.py | 取得記録の`running`行がある間、全取得モードを拒否する。race-day-oddsの起動時復旧と`--recover`だけが解除する。1日を通した`RaceDayRunLock`（ADR-059）をrace-day-oddsが持つ間、ほかの取得と完全なParquet出力を拒否する。`publication_lock`は`preprocess rebuild`のロックで、JV-Linkの設定も台帳も使わない。 |
| acquisition/setting_xml.py | 実行XMLの生成と、生成した実時間XMLが対象のDataSpecとレースキー（TC確認では日付のキー）を有効にしていることの検証。 |
| progress/raw_observation.py | 指定日の`NL_RA_RACE`のキー・区分・発走時刻の読取。 |
| workflows/race_day_automation.py | ADR-059の`race-day run`の1回の実行。復旧、出馬表の更新、開催日の判定、`JVLinkAgent.exe`を待つこと、停止と再開、完了の判定、通知の種類と再送。取得・時計・待機・通知は引数で受け取る。 |
| progress/race_day_state.py | 1日の状態と最後に成功した更新（`refresh.json`）のJSONの原子的な保存と読込。読めないファイルは`.invalid`へ退避する。 |
| workflows/race_day_payouts.py | ADR-066の速報の払戻（`0B12`）を、日付のキーで一時フォルダーのDBへ取り、払戻の行と取りやめのレースを`race-day/payouts-<YYYYMMDD>.json`へ保存して読む。raw DBは変えない。 |
| acquisition/windows_process.py | `tasklist`による、イメージ名のプロセスの有無の確認。わからない場合は例外とする。 |

ADR-059の自動の実行は、`scripts/race-day/`のタスクの定義に従ってWindowsのタスクスケジューラが5分ごとに起動する。
`race-day run`は`RaceDayRunLock`を持って1日を受け持ち、予定したすべての取得に終了状態の記録があるときだけ完了とする。

3連複・3連単の子表のarchiveは、親表の`headDataKubun`/`HappyoTime`を列として加え、全列`TEXT`とする。
同じ`HappyoTime`で行集合が異なる取得は`happyo_conflict`として退避する。`running`の確定後の書込み失敗では
`running`とstagingを残して停止し、次回起動時にstagingを退避・初期化して`interrupted`とする。
発走時刻の変更は、各時点の前のTC確認で読み、まだ行っていないオッズの取得だけを変更後の発走時刻で計画し直す。
予測用の取得・特徴量のfreeze・予測・購入案は出馬表の予定のままとし、繰上げのレースは予測用の取得を`held`にする（ADR-049）。

台帳は完全RaceKeyとDataSpecをキーとし、初期archive欠損をpendingとする。
captured JVOpen/JVRTOpen=-1だけを自動provider_missingとし、証拠なし空応答はfailedで停止する。
旧状態移行、API名/コード列追加、明示確認も従来通り。raw完了年を順に取得し、全管理年の完了後に
一度の完全Parquet公開を行う。callback失敗ではfailedを確定し、raw/台帳を次回へ残す。

## 特徴量とDatamart

make_featuresの個別モジュールは入力型、計算、固有検証・正規化を所有する。
既存のFeatureBuilder/RegisteredFeatureBuilder、共通FeatureTableRow、F01〜F21の計算と監査順序を維持する。
catalogは定義と登録、contractsは型、generationは共通手順、serializationは純粋JSON変換、
validationは漏洩・時点・値・表の監査、tablesはArrow構築と保存metadataの契約を所有する。
ADR-028で各21ファイルにcalculate APIを追加し、正規化観測からの数値計算を所有する。
contracts/observations.pyが出典・版・hash・実際の発表/受信/事象時計、完全出馬表/通常結果、
距離付き調教/ラップ、正規化父/母父、発売集合とオッズ、coverageと必須パラメータを定義する。
validation/observations.pyが時点・改訂競合・完全集合・測定距離を検証し、generation/observations.pyと
statistics.pyがas-of版、馬/担当者index、窓・共通統計を提供する。個別計算とgraph fitはcontext内で共有する。
generation/calculate.pyは既存registryのcalculateを呼び、既存FeatureBatchInput/監査/中間行へ投影する。
混合依存・欠損理由・診断・パラメータをserialization/observations.pyが純粋JSON変換する。
原本とのhash/受信証拠照合やrawコードの解釈は追加していない。現存Parquetを厳格時点入力へ変換しない。

元のprevious_race_result/odds_ratio/pedigreeの固定列・metadataを維持する。
その他の表は明示registered_namesとscalar column_types、保存metadataの整合性を要求する。
データの物理Parquet読書きは共通reader/writerに委譲し、各機能が保存前・読込後の検証を続ける。

make_datamart/builder.pyは入力tableの純粋な順序付き左結合だけを実装する。
先頭表のキーと順序、欠損、feature別available_at、freeze_at、重複と列衝突の規則は変えない。
tables/schema.pyが列・metadata、validation/table.pyが表固有検証、tables/parquet.pyが
ファイルからの構築APIと保存・読込契約を所有する。packageの5公開名は維持する。
旧builderのファイルAPIはtables/parquetへ移し、循環importや互換Facadeを残さない。

ADR-034の参考datamartは、特徴量中間表の結合とは別の種類のdatamartである。固定snapshotから対象期間の
中央全レースについて、ADR-030と同じ参考規則・同じ21群の計算器で特徴量を時系列順に一度だけ計算し、
年ごとのParquetへ保存する。

| 所有者 | 責務 |
| --- | --- |
| make_features/generation/chronological.py | 開始順の1本の履歴配列、JST日付ごとの接頭辞の見方、基準集合の統計、調教の日付索引、対象ごとの共有context、時点の不変条件。I/Oなし。 |
| make_features/generation/observations.py | `CalculationContext`の取得口（窓・騎手・調教師・親・調教・基準集合・事前率・日付で共有する値）。既定の実装は対象ごとの参考経路と同じ値を返す。 |
| make_features/reference_snapshot.py | 対象1レースの正規化`normalize_reference_target`、履歴・血統・ラベルの正規化。既存の`normalize_reference_input`と共有する。出馬表の馬番の順の射影と馬番の対応（`card_entrants`）は、ADR-039の当日の予測と共有する。 |
| make_features/reference_rules.py | 参考規則の全項目の検証と、その保証区分（`reference_assurance`・`REFERENCE_LABEL_ASSURANCE`）。I/Oなし。 |
| make_features/calculation_contract.py | 閉じた数値列の一覧（`closed_numeric_columns`）と、計算の設定・版・列の順序をSHA-256で固定する計算契約（`CalculationContract`）。datamart・prepared JSON・モデル入力が共有する（ADR-029、ADR-058）。I/Oなし。 |
| make_datamart/reference_builder.py | 年ごとに履歴を進め、開催日ごとに対象を計算し、閉じた数値列の全列・群ごとの`available_at`・ラベルへ投影し、manifestの内容を作る。ADR-036の`labeled=False`では、対象日1日について、対象日より前の行だけを履歴とし、対象には出馬表の列だけを渡し、市場の完全性を要求し、ラベルを読まない。ADR-037の`prepare_targets`は対象年を市場の前まで準備し、`PreparedTargets.calculate`が1レースずつ（任意の順序・一部）計算する。市場の完全性は、完全snapshotではfreezeより後の発表、当日の取得では開始時刻がfreeze以上であること（`observed_through`）。ラベルなしの一括の`add_year`も同じ経路を通る。鮮度（`freshness`）を集計する。対象期間の行のまとめ（`target_rows`）と予定（`target_manifest`）を、ADR-039の`label_free_target_cards`（対象日の予定・馬番の対応・出馬表の保留）と共有する。I/Oなし。 |
| make_datamart/tables/reference.py | 年ごとの`part-0.parquet`・`races.parquet`、`held_races.json`、`manifest.json`の書込みと、hash・schema・時点・ラベルの読込検証。ADR-036のラベルなしの形式`reference_prediction_features`も、形式ごとの違い（ADR-037で形式番号2と必須の`market_source`）を`_Layout`にまとめて同じ検証で書込み・読込む（`read_reference_prediction_features`。取得の開始時刻がfreeze以上であることと、出力のレースが`market_source`の1レースだけであることも検証し、形式番号1は拒否する）。manifestのSHA-256で固定して一部だけ読む読込口（`read_reference_datamart_race_ids`・`read_reference_datamart_manifest`・`read_reference_datamart_label_usable_through`）と、読んだmanifestから計算パラメータを取り出す`reference_calculation_parameters`。読込は検証済みの`held_races.json`の内容（`held`）も返す。21群の再計算はしない。`models`をimportしない。 |
| data/storage/directory_publisher.py | 出力先が新しいパスで親ディレクトリがあることの検査（`require_new_output`）。出力と同じ親のstagingへ書き、完成後にrenameで公開し、失敗時にstagingを削除する。 |
| data/loader/fixed_snapshot.py / reference_input.py | 表の事前のhash、年・日付の期間読込、O1/O2のfooterを1年の間使い回す読込口。ADR-042の`publication_reader`は、datasetを1回だけ開き、年ごとに中間発表のキー・区分・`HappyoTime`だけを読む`scan`と、選んだ（レース, `HappyoTime`）の行だけを返す`read_pairs`を持つ。freezeや最新の判断はしない。 |

同じJST日付の対象は同じ履歴の接頭辞を見るため、馬・騎手・調教師の索引、窓付き母集団、基準集合の統計、
半減期がnullのときのPageRankを共有する。freezeの時刻に依存する調教の窓・EWMA・市場は対象ごとに計算する。
依存は`available_at`と`event_at`の最大値を与えるevidenceに要約し、漏洩は見方ごとの不変条件で防ぐ。
計算器の`ValueError`はそのレースを`stage=calculation`、対象ごとのcontextの検証の`ValueError`は
`stage=target_pre_freeze`で保留し、履歴・調教・evidence登録表の不変条件の違反と、coverageの宣言の違反（未対応の種別・区間・範囲・母集団の同一性。ADR-034 Decision 6の「coverageの要求の不足」）では構築全体を失敗させる。
読込APIはhash・契約・列一覧・閉じた数値列の全群の`available_at`・行の時点・ラベル境界・着順の連続性を検証する。

ADR-060の着順別モデルの入力は、参考datamartと並ぶ別の経路である。固定snapshotから、中央の平地の全レースの450列、freezeの馬連のオッズ、ラベル、組合せの確定オッズと払戻を作る。
PL・補正・推定器・当日の常駐CLIは、この出力を読まない。式と照合の記録は[着順別モデルの入力](docs/asof-history-features.md)に置く。

| 所有者 | 責務 |
| --- | --- |
| make_features/asof_history/contract.py | 規則の版、固定の定数、評価・窓・調教の仕様、450列の順序付きの一覧と、その全体のSHA-256。 |
| make_features/asof_history/source.py | 生の文字列の列から、レース・出走・調教・発表の型付きの配列への変換。中央の確定レースと、指定した日の出馬表だけを残す。このパッケージの中で`pyarrow`を使うのはここだけ。 |
| make_features/asof_history/outcomes.py | 終わった出走の値（クラス、指数、着差、位置、市場との差）と、その当てはめ。 |
| make_features/asof_history/history.py | 結果を使える日の境界、過去走と窓の索引、レースごとの集計。 |
| make_features/asof_history/ratings.py / workouts.py / card.py | 逐次の評価、調教の集計、開催日より前に決まる251列の組立て（`calculate_base`）。 |
| make_features/asof_history/market.py / field.py | freeze以前の発表の選択、出走馬、保留の理由、市場の57列と、相対値の142列、freezeの発表の組ごとの馬連のオッズ（`calculate_race`）。 |
| make_features/asof_history/combinations.py | 頭数から決まる、2頭・3頭の組の並びと、その位置の表。組合せのlistを持つすべての形式とモデルが使う。 |
| make_datamart/combination_results.py | 確定オッズの4表と`NL_HR_PAY`から、単勝・馬連・ワイド・3連複の確定オッズと払戻、払戻を使えない理由への変換。結果なので、ラベルのファイルだけに渡す。I/Oなし。 |
| make_datamart/asof_builder.py | 対象のレースの選択、年ごとの特徴量・レース・ラベル・馬連のオッズ・組合せの結果の表、結果が確定していないレースを含む保留、manifestの内容。I/Oなし。 |
| make_datamart/tables/asof.py | 形式`asof_history_datamart`の5つのschemaと、書込み、列単位の検証付きの読込。freezeまでに分かる値（特徴量・馬連のオッズ）と結果（ラベル・組合せの結果）の読込口を分ける。 |

計算はnumpyだけを使い、I/Oを持たない。学習用の構築は、1レースずつ計算できる2つの関数を通す。当日の計算の経路はまだない。
`--quote-cutoff-minutes`で古い発表だけを使った表は、評価だけに使う（ADR-060 Amendment 1）。

## モデル

modelsのpackage公開名、学習値・既定値、score/rankだけを返す推論、保存形式を維持する。

| 所有者 | 責務 |
| --- | --- |
| dataset/rows.py | 数値値型、FeatureInput、FeatureRow、RankingRow。 |
| dataset/schema.py | FeatureSpec/FeatureSchemaと承認済みallow-list、結果由来名の拒否、metadata。 |
| dataset/validation.py | 値・ラベル・行キー・連続race・groupの検証と行の正規化。 |
| dataset/dataset.py | 検証済みRankingDatasetの不変条件、from_rowsと行列API。 |
| dataset/availability.py | freeze/available時刻、timezone、欠損保持の監査と違反型。 |
| dataset/builder.py | 明示入力の投影、行生成、学習dataset構築。 |
| ranking/ranker.py / rules.py | 有限scoreとrace内順位、同点規則と固定学習契約。 |
| training/train.py | 検証済みdatasetからのLambdaRank学習。 |
| backends/lightgbm.py | LightGBMの遅延import、native接続、学習adapter。 |
| evaluation/metrics.py / walk_forward.py | NDCG@3・Top1・Top3、race単位の時系列分割と評価。 |
| artifacts/native_model.py | native model/JSON metadataの保存・検証・原子的公開・復旧。 |
| serialization/inputs.py / outputs.py | model専用の純粋JSON契約変換。 |
| experiments/inputs.py / provenance.py | 明示JSONとhashの読込・監査、最大freeze日選択、ソース・lock・依存の識別記録。 |
| experiments/tracking.py / runner.py | 明示したローカルMLflow SQLiteのrun/registry/native artifact管理と学習・予測の組立。tracking.pyはパス指定のclientと実験の取得・作成も持つ。 |
| experiments/report_tracking.py | ADR-050の、PLの評価（v1）とバックテスト（v2）の`report.json`の検査と、親run・variantごとの子runのtags・params・metrics・artifactの組立。PLの評価の段ごとの温度（ADR-055）は`fold/stage_temperature/1`〜`/3`、variantの`score_mode`（ADR-056）は子runのparamとして記録する。I/Oなし。 |

ラベルは1着3/2着2/3着1/他0、gainは0/1/3/7、groupはrace内行数とする。
旧allow-listはability/historical_oddsを維持する。make_features/calculation_contract.py（ADR-029、ADR-058）が追加の閉じた数値列と計算契約を所有し、
型・単位・生成規則・順序付き列と意味上設定のhashを再検証する。欠損値やNaNを保持し、最終オッズで補完しない。
RankingModel.save/loadは利用中のAPIとしてNativeModelArtifactへ委譲し、成果物処理を複製しない。
既存models/predict_model.pyは元からある互換入口として新rankerの2名を再公開する。
feature/model serializationはI/O・Typerへ依存しない。

ADR-027の`model train`は末尾の設定レース数をholdoutへ分離し、厳密な時系列順とレース境界を
検証してtrainだけを学習する。NDCG@3、Top1精度、Top3一致割合とholdout予測、設定、実効学習値、
入力hash、schema、時点監査、期間・件数、ソース集合hashと依存versionをMLflowへ保存する。
学習ごとに登録名の新versionを作り、既存native一式と学習時点を示すtraining.jsonを記録する。
run作成後の失敗はFAILEDとし、各実行は新run IDディレクトリを所有する。

`model predict`は登録名と厳密なversionを指定し、FINISHED学習run、READY版、ローカルsource、
hashと既存RankingModel.loadでnative一式を検証する。schema一致と学習末時点より後のレースを要求し、
score/rankだけを返す。latest_dateは入力JSONのfreeze_atを設定timezoneへ変換した最大日付であり、
OS更新時刻や提供元の最新公開状態を意味しない。rawからの業務加工、入力時刻推定、取得は行わない。

ADR-029のserialization/projection.pyは計算結果から明示した承認数値列だけを投影し、別の完全通常結果を
計算後に結合する。全計算payloadと出典manifestをprepared JSONへ保持する。実験層はlabel_sourcesを
検証し、学習結果available_atの最大label_known_throughが最初のholdout freezeより前であることを要求する。
training.jsonとMLflowへその値と学習結果出典・保証区分を保存し、予測は学習末freezeと結果known時刻の
両方より後を要求する。旧入力/成果物はラベル時点未保証を明示する。新列もnative形式番号3を維持するが旧コードでは読めない。

ADR-035のtop-3 Plackett–Luce（PL）の評価経路は、参考datamartから年単位の拡大型foldで着順確率を学習・校正し、
同時点の市場確率と比較する。固定snapshotの`NL_RA_RACE`から、GradeCD A/B/CかつTrackCD 10〜24の
`jra_flat_graded_stakes_v1`部分集合も判定し、foldごと・pooledで別集計する。既存のLambdaRankの学習・予測・
保存形式とは独立である。評価はPLモデルを永続化しない。ADR-038の`model train-pl`が、同じ手順で最終モデルを学習し、成果物として保存する。
ADR-039の`model predict-pl-live`が、保存したモデルで当日の重賞のレースごとの確率を公開する。

| 所有者 | 責務 |
| --- | --- |
| probability/plackett_luce.py | padded配置、top-3 PLのNLL・勾配・厳密なHessian対角項、勝率・2着以内・3着以内の周辺確率、単勝・馬単・馬連・3連単・3連複の実際の組合せの対数確率、ADR-039の1レースの全組合せの確率（馬単・3連単・馬連・ワイド・3連複）。温度は1つ、またはADR-055の段ごとの温度`StageTemperatures`（全組合せの確率は1つの温度だけ）。スコアは1頭1つ、またはADR-056の段ごとのスコア`StageScores`（全組合せの確率を除く3関数。勾配とHessian対角項は段ごとの列）で、共通のスコアと1着・3着の段の追加スコアについての総NLLの微分`stage_offset_derivatives`も返す。numpyだけ、I/Oなし。 |
| probability/calibration.py | validのtop-3 PLのレース平均NLLを最小にする単一の温度と、各段のレース平均NLLを最小にする段ごとの温度（ADR-055）（どちらも黄金分割。スコアは1頭1つか`StageScores`）。 |
| probability/market_blend.py | ADR-044のPLと市場の合成（`α·log p_win + β·log q`）の、勝者のレース平均の対数尤度を最大にするNewton法の当てはめと、合成した強さの勝率・2着以内・3着以内。numpyだけ、I/Oなし。 |
| evaluation/probability_metrics.py | レース単位の確率指標、市場完全レースの$q_i$、確率帯・オッズ帯の校正表（馬の等重み）、レース単位の対応ありbootstrap。 |
| dataset/race_arrays.py / serialization/race_arrays.py | numpyの`RaceArrays`の不変条件と部分集合、datamartの`pa.Table`からの列単位の変換。 |
| serialization/race_subsets.py | 固定snapshotの`NL_RA_RACE`のGradeCD・TrackCDから評価部分集合のrace_id集合を作る純粋な分類。 |
| evaluation/yearly_folds.py | train〜Y−2・valid Y−1・test Yのfold、次のsplitの最初のfreeze以後に結果が使えるレースの除外と監査。ADR-038の`plan_final_fit`はtestのない最終学習の分割（train〜V−1・valid V）と、モデルのラベルの利用境界を作る。ADR-068の`plan_upcoming_year`は、レースがまだない年を、渡した最初のfreezeでfoldと同じに分ける。 |
| backends/lightgbm.py | `fit_native_pl_booster`: callable objectiveとvalidのfeval・early stoppingによる`lightgbm.train`。`score_mode`が`shared`なら1出力、ADR-056の`first_stage_offset`・`first_third_stage_offsets`なら共通のスコアと段の追加スコアの2・3出力（`num_class`）で学習し、`PLBoosterFit`は方式に合う予測のメソッドだけを受け付ける。予約parameters（評価と最終学習で共通。`use_missing`・`zero_as_missing`・`num_class`・`num_classes`を含む）と`gbdt`以外を拒否する。`load_pl_booster`: hashを確かめたnativeのテキストから、列名を照合してPLのboosterを読む。`split_missing_types`: boosterのdumpから、列ごとの分岐の欠損の扱いを返す。 |
| experiments/pl_evaluation.py | variant×foldの学習・温度推定（variantの`temperature_mode`で単一か段ごと、ADR-055。`score_mode`で1頭1スコアか段の追加スコア、ADR-056）・testの確率と指標、市場（連勝式はHarville展開）との比較、report・予測表の組立。I/Oなし。 |
| experiments/pl_comparison.py | 保存済みPL予測のvariant間の正規化、score・temperature（段ごとの温度の3列があればそれ、ADR-052 Amendment 1。段の追加スコアの2列とreportの`score_mode`があれば`StageScores`、Amendment 2）からの確率再計算、全testレース・`jra_flat_graded_stakes_v1`のpooled・test年ごとの9指標の対応ありbootstrap比較、`pl_residual_segments_v1`の区分別残差と`pl_variant_comparison` report本文の組立。I/Oなし。 |
| serialization/residual_segments.py | `pl_residual_segments_v1`の固定された区分名・定義と、TrackCD・距離・馬番・頭数・馬齢・前走値からの馬ごとの所属判定。前走着差列が全体にない場合の区分の`unavailable`も扱う。I/Oなし。 |
| experiments/pl_training.py | ADR-038の最終学習（foldと同じ学習と温度の関数。1つの温度と1頭1スコアだけ）、variantの列、trainの列ごとの欠損の有無、成果物の記録の組立。I/Oなし。 |
| artifacts/pl_model.py | 成果物`pl_top3_model`（`model.txt`と`manifest.json`）の書込みと厳密な検証付きの読込。書込みと読込で、学習で欠損のあった列のすべての分岐が欠損の枝（missing type `NaN`）を持つことを照合し、なければ拒否する（対処はADR-038 Amendment 1）。ラベルなしの予測（列の照合、±infの拒否、学習で欠損のなかった列の欠損の拒否、温度付きの確率）、予測の特徴量との結び付きとラベルの境界の検査。成果物の小さなバイトI/Oを自分で持ち、`data`・CLIをimportしない。 |
| experiments/pl_prediction.py | ADR-039の1レースの予測の組立。モデルと特徴量の結び付き・予定・ラベルの境界・馬番の対応・頭数の検査（失敗は理由付きの保留）、馬番の順の行列、確率、`pl_race_prediction`のpayloadとJSON。I/Oなし。 |

testの着順は採点だけに使い、学習・early stopping・温度推定・確率の生成には使わない。

ADR-062の着順別の確率モデルは、ADR-060の入力から1着・2着・3着を順に予測し、1つの同時確率にまとめる。PLの経路とは独立で、運用の成果物と
当日の常駐CLIはこの出力を読まない。年ごとの学習の木は保存せず、1つの購入年の木はADR-068の成果物が持つ。式・設定・結果は[着順別の確率モデル](docs/stage-probability-models.md)に置く。

| 所有者 | 責務 |
| --- | --- |
| dataset/stage_arrays.py / serialization/stage_arrays.py | 入力（特徴量float32・識別・freeze）とラベル（着順・確定オッズ・使えない理由）を分けた配列、予測の配列、datamartの表からの変換と`(race_id, horse_number)`への並べ替え。 |
| probability/conditional_logit.py | レース内のsoftmax、選ばれた馬の損失、1〜3列の条件付きロジットのNewton法（解が1つに決まらなければ失敗）。numpyだけ、I/Oなし。 |
| probability/ordered_top3.py | 勝率・2着のスコア・3着のスコアから、1〜3着の同時確率と全券種の確率（`OrderProbabilities`）、勝率・2着以内・3着以内。1頭1つの強さからの展開と、完成した同時確率からの変換も持つ。numpyだけ、I/Oなし。 |
| backends/lightgbm_stages.py | 出発点のスコアとレース内softmaxの損失による学習、確定オッズの回帰（行の重みは省略できる）。使う側へ渡すのは木と本数で、早期停止の損失は公開しない（LightGBMの木の内部には残る）。使う本数だけのテキストへの保存と読込、欠損の枝のない分岐がある列の一覧も持つ（ADR-068）。 |
| experiments/stage_models.py | 1つの購入年の、1着・単勝の確定オッズ・勝率の合成・2着・3着の当てはめと予測。予測の関数は結果を受け取らない。 |
| experiments/stage_walk_forward.py | 購入年ごとの学習と、学習に使っていない予測の組立て。ラベルの境界は`plan_yearly_folds`を使う。I/Oなし。 |
| serialization/stage_predictions.py | 形式`stage_yearly_predictions`のschemaとmanifest、読込の検査。着順と損失の列はない。I/Oなし。 |
| evaluation/stage_metrics.py / experiments/stage_evaluation.py | 1着・2着・3着・馬連・3連複の損失、確率の帯ごとの校正、比較の相手との差の区間、10分前のオッズとの比較、`stage_probability_evaluation`の内容の組立て。損失・差の区間・帯の集計は`stage_metrics.py`が持ち、ADR-064の採点も使う。I/Oなし。 |

ADR-064の組合せの確定オッズの予測は、上の確率の予測と、freezeの馬連のオッズから、馬連・ワイド・3連複の全組合せの確定オッズを年ごとに予測する。前年の的中の払戻との比で補正し、
予測した3連複の市場を同時確率と合成する。運用の成果物と当日の常駐CLIは、この出力を読まない。年ごとの学習の木は保存しない。
式・設定・結果は[組合せの確定オッズの予測](docs/combination-final-odds.md)に置く。

| 所有者 | 責務 |
| --- | --- |
| dataset/combination_arrays.py / serialization/combination_arrays.py | freezeの馬連のオッズ（入力）と、確定オッズ・払戻（結果）を分けた型、datamartの表からの変換と`race_id`の順への並べ替え。 |
| market/payout_ratio.py | 的中した組合せの、予測オッズの帯ごとの払戻との比の当てはめと適用。numpyだけ、I/Oなし。 |
| probability/trio_market_blend.py | 同時確率と予測した3連複の市場の合成と、2つの係数の当てはめ。numpyだけ、I/Oなし。 |
| experiments/combination_odds.py | 基準の割合、券種ごとの特徴量と行の並び、1つの購入年の回帰の当てはめと予測、市場・着順別のモデル・合成の後の同時確率。予測の関数は結果を受け取らない。 |
| experiments/combination_odds_walk_forward.py | 購入年ごとの学習、学習に使っていない予測、合成の当てはめ。ラベルの境界は`plan_yearly_folds`を使う。I/Oなし。 |
| serialization/combination_odds_predictions.py | 形式`combination_odds_yearly_predictions`のschemaとmanifest、読込の検査。I/Oなし。 |
| experiments/odds_source.py | 保存した予測から、1レースの全買い目の合成の後の確率と、的中したときの払戻の予測`Ô`を作る。採点と、ADR-068の買い方が共用する。結果を受け取らない。 |
| experiments/combination_odds_evaluation.py | 4券種のオッズの誤差、的中した組合せの払戻との比、合成の前と後の損失と校正、10分前のオッズとの比較、`combination_odds_evaluation`の内容の組立て。I/Oなし。 |

ADR-068の買い方の規則は、上の2つの予測から、ADR-061とADR-063の規則で、レースごとの買い目と金額を決める。値の計算、2026年の確認、最終学習の成果物を持つ。
運用の成果物と当日の常駐CLIは、これらの出力を読まない。定義・形式・結果は[買い方の値と2026年の確認](docs/betting-rule-2026-check.md)に置く。

| 所有者 | 責務 |
| --- | --- |
| betting/race_tickets.py / betting/ticket_returns.py | 1レースの全買い目の並び（払戻のlistと同じ）、馬の役割、買い目の側、払戻が同じ順序のまとめ、確定の払戻と返還による精算。numpyだけ、I/Oなし。 |
| betting/value_correction.py | 期待値の補正`S = exp(a + b·log R)`の当てはめと適用。 |
| betting/race_rule.py | ADRが固定した値、2つの規則に共通の手順（候補、同時ケリーによる配分、丸め、1レースと暦年の上限、見送りの理由）。値の計算と確認が使う。当日の予測を作るときも、この関数を使う。 |
| betting/rule_scale.py / betting/fitted_rules.py | 過去の配分からの金額の倍率`c`とレースの強さの下限`θ`、当てはめた値の型。払戻を受け取らない。 |
| experiments/betting_rule_fit.py | 購入年より前の結果だけからの、2つの規則の値の計算。使える時点の境界を持つ。回収率は計算しない。 |
| experiments/betting_rule_evaluation.py / evaluation/rule_metrics.py | シードごとの合否の計算、2つの規則の購入の再現と成績、シードの間のばらつき。 |
| experiments/stage_final_fit.py / artifacts/stage_model.py | 保存済みの予測を履歴にした、1つの購入年の7つの木と係数の当てはめと、その成果物`stage_model_artifact`の書込み・検査付きの読込。成果物の読み書きは`pl_model.py`と同じく自分で行う。 |
| serialization/betting_rule.py | 形式`betting_rule_values`と`betting_rule_evaluation`、固定値の一致の検査、10個のシードの定義の比較に使う設定の取出し。I/Oなし。 |

ADR-042の確定オッズの補正の評価経路は、固定snapshotの中間発表（O1・O2）と確定の払戻（`NL_HR_PAY`）から、freezeの時点の
単勝・複勝・馬連のオッズに対する、的中したときの確定オッズを券種ごとの帯の倍率で予測し、年単位の拡大型foldで評価する。
PLの評価・学習・予測とは独立で、この評価の経路は補正の成果物を保存しない（当日の年の成果物はADR-045）。

| 所有者 | 責務 |
| --- | --- |
| serialization/final_odds_observations.py | freeze（保存した`HassoTime`−300秒）、pass 2で読む（レース, 発表時刻）の選択（全行の`latest_o1`と同じ結果になる）、1レースの的中の観測（`O_z`と払戻÷100）・保留・除外の組立。I/Oなし。 |
| market/final_odds_correction.py | 帯ごとの比の平均と`log O_z`の節点、薄い帯の統合、重賞の全レースへの縮小、補間による`Ô`と帯の経験分位点。市場オッズそのものを対象とする純粋な推定で、標準ライブラリだけを使い、I/O・CLI・`data`をimportしない。 |
| market/place_width_correction.py | ADR-044の複勝の幅（`OddsHigh/OddsLow`を0.1刻みの整数の比で扱う）、`OddsHigh`の復元、幅の帯の割当てと統合、帯ごとのADR-042の`graded`補正。標準ライブラリだけ、I/Oなし。 |
| evaluation/final_odds_metrics.py | 的中の指標（`payout_ratio`・`mean_payout_ratio`など）、帯ごとの集計、レース単位のbootstrapと対応ありの差。 |
| experiments/final_odds_evaluation.py | test年ごとの当てはめ（`all`・`graded`）と`none`の採点、全test年と2016〜2020年のpooled、採否の規則、`report.json`の内容の組立。I/Oなし。 |

testの払戻は採点だけに使い、当てはめには`train_start_year`〜test年−1の的中だけを使う。

ADR-043の購入方策のバックテストは、ADR-035のPLの評価の予測（test年ごとのfoldの確率）と、同じ固定snapshotのfreezeのO1・
出走表・確定の払戻から、平地重賞の単勝・複勝の買い目を計測の前に固定した方策（期待受取倍率`P×Ô≥1.10`、1/4ケリー、
1レース5,000円・暦年10万円、100円単位）で時刻順に買い、確定の払戻で精算して暦年ごとに報告する。複勝の`Ô`はADR-042の
`place_mid`の`graded`の補正をtest年−1までの的中で当てはめる。購入は実行しない。ADR-044により、確率（PLのまま、またはPLと
市場の合成）と複勝の`Ô`（`place_mid`の補正、または幅の帯ごとの補正）の4通りの方法を、年ごとにその年より前のデータだけで
当てはめて評価し、test年ごとに前の年の重賞の定額の回収率で方法を選ぶ。

| 所有者 | 責務 |
| --- | --- |
| betting/policy.py | 買い目の候補、期待受取倍率、ケリーの比と要求額、レースと暦年の上限（呼出し側が渡すレースと年の使用額を差し引く。ADR-046）による比例の縮小と100円単位の切り捨て、freeze・`race_id`の順の処理とレースごとの結果（購入・候補なし・枠の不足）、頭数による複勝の確率の選択、`sizing`による独立・同時ケリーの選択と`race_id`ごとの`RaceOutcomeDistribution`の取得・候補確率の照合。I/Oなし。 |
| betting/settlement.py | 1レースの買い目を、確定の払戻（同着は行どおり）と返還馬の返還で精算する。ADR-066の`settle_purchase`は、台帳の購入1点を8券種で精算し、特払い・不成立・払戻のない券種では失敗する。 |
| evaluation/betting_metrics.py | 暦年と全test年の購入額・受取額・回収率・収支・的中率・最大ドローダウン・最大連敗・レースごとの累積収支、購入レースを単位とするbootstrapの回収率の区間、券種別の集計。 |
| serialization/betting_inputs.py | PLの予測の検査（候補用の投影は`finish_position`を読まない、確率の範囲・順序・レース内の和）、ADR-044の合成の当てはめ用の投影と年ごとのレース・除外の数への整形、`card_entrants`による馬番の対応、ADR-042と同じ規則のfreezeのO1の単勝・`place_mid`・`OddsLow`・`OddsHigh`の気配。 |
| betting/methods.py | ADR-044の4方法の名前と順序、ADR-044決定4の方法の選択（比較の年、定額の回収率の整数での比較、同点・0円・使えない方法の規則）。標準ライブラリだけ、I/Oなし。 |
| betting/joint_kelly.py | ADR-053の1レースの同時ケリーの割合、現金を含む資産の期待対数資産、`RaceOutcomeDistribution`の入力検査とKKTの検査、確率の正規化、Coverの乗法更新と資産ごとの安全な低重みの除外、未収束時の除外しない有効集合Newton精密化（単体上の縮約座標、実際の進捗、KKT残差の低下、または勾配が1未満の資産だけを外す移動を確認する歩幅探索、移転方向）、`1 − Σ f`の丸めの範囲で現金を探すKKT検査。ADR-068の`solve_outcome_kelly`は、券種によらない結果の表を受け取り、少ない乗法更新と精密化を繰り返して同じ条件で解く。I/Oなし。NumPyだけを使う。 |
| experiments/betting_backtest.py | test年ごとに、その年より前のデータだけで複勝の補正（`place_mid`と幅の帯ごと）とPLと市場の合成を当てはめ（当てはめ・確率・候補は公開名の関数で、ADR-045の成果物と購入案が共有する）、4方法の候補・定額の評価・方策の適用と精算、前の年の重賞の定額の回収率による方法の選択、予測・出走表・O1の馬の集合と単勝オッズの一致の検査（違反は保留）、`joint`で最終勝率からPLの3着までの分布を作り候補確率と周辺確率の一貫性を検査、件数、`report.json`（version 2）の内容と`bets.parquet`・`races.parquet`のschema。I/Oなし。 |

datamartの保留の理由は、make_datamart/tables/reference.pyの`read_reference_datamart_target_holds`が、manifestと`held_races.json`の
hash・形式を検査して`role="target"`の項目だけを返す。

ADR-045は、バックテストのreport（format_version 2）から、最後のtest年の翌年`T`の推定器（`place_mid`と幅の帯の補正、合成、
ADR-044の規則で選んだ方法、ADR-043の方策）を成果物として保存し、当日の重賞の予測に単勝・複勝の期待受取倍率と方策の参考額を
付ける。提示する購入額は常に0円で、購入は実行しない。ADR-046は、人が記録した実購入額の台帳から、参考額の上限をレース内・暦年の残りの枠で決め、台帳の確認がないレースを保留する。

ADR-053は、バックテストの設定とreportの任意の`sizing`（省略時は`independent`）で、候補の金額配分に同時ケリーを選べるようにする。
当日の購入案は独立の方策を使い、`model fit-betting-estimator`は`config.sizing`が`joint`のreportを出力なしで拒否する。

| 所有者 | 責務 |
| --- | --- |
| artifacts/betting_estimator.py | 成果物`ev_betting_estimator`（`manifest.json`だけ）の書込みと厳密な読込（キー・型・帯の分割・幅の帯・年の順序・方策、`selection`から計算し直した方法との一致）。小さなバイトI/Oを自分で持ち、`data`・CLIをimportしない。 |
| experiments/betting_estimator.py | reportの方法・年ごとの定額の検査と、記録された選択の再計算による照合、`T`の当てはめ（バックテストの`fit_year_estimators`）と方法の選択、成果物の記録の組立、書いた成果物の推定値の照合。I/Oなし。 |
| experiments/bet_proposal.py | 公開された`prediction.json`の検査、freezeのO1の気配とバックテストと同じ照合・確率・候補、台帳の確認時刻の検査とレース・年の実購入額を差し引いた方策の参考額（0円に縮小した買い目も残す）、`ev_race_proposal`（format_version 2、台帳の識別と残りの枠を含む）のpayloadとJSON。I/Oなし。 |
| betting/purchase_ledger.py | ADR-046の台帳`purchase_ledger`の厳密な解析（見出し・購入と確認の行・`race_id`・券種ごとの組合せ・100円単位・時刻の順）、追記のバイト列、`--bet`の解析、レースと開催日の年の使用額、確認の要求時刻。標準ライブラリだけ、I/Oなし。 |
| serialization/ticket_payouts.py | 確定か速報の払戻の1行から、台帳の8券種の払戻（100円あたりの円）、返還の馬・枠・同枠、特払いと不成立の券種への変換（ADR-066）。I/Oなし。 |
| betting/profit.py | 台帳の購入と払戻から、1日とその年の購入額・受取額・レース数の集計。確定を速報より優先し、未確定と精算できないレースを除いて別に数える（ADR-066）。I/Oなし。 |

## CLI

main.pyはTyperの組立・登録・起動だけを行う。cli/options.py・cli/json_io.py・cli/notification.py・cli/stage_inputs.pyは共通option、JSON境界、構造化エラー、外部への通知、着順別の経路の読込と終了コード、
各機能CLIは対応機能の引数検証、実行、表示と終了を所有する。下位機能はCLIやTyperをimportしない。
importとhelpは設定や入力を読まず、取得資源を作らない。
model prepare-inputはcli/model_projection.pyがHydra必須parameters/selected_columnsと正規化観測を読み、
全21群の計算と明示列投影、任意の別結果入力結合、新規JSON保存を組み立てる。configuration/model_projection.pyは
Hydra合成だけを行う。
model calculate-featuresはcli/make_features.pyが正規化JSONとHydra必須パラメータを読み、
全21群の値・依存manifestを新規JSONへ保存する。configuration/feature_calculation.pyは
Hydraの合成だけを行い、特徴量型への変換・監査を下位のserialization/validationへ委譲する。
入力・既存成果物の上書きは拒否し、保存は共通write_jsonの排他的作成を使う。

既存の取得flags、preprocess/modelコマンド、引数・文言・stdout/stderr・終了コードを維持する。
main.register_feature_commandsは既存の公開登録APIとしてmainで実装する。
cli/options.pyがDataConfigOption/JVLinkConfigOption、cli/json_io.pyが公開のread_json_object/
parse_json_inputs/input_error_payload/exit_input_errorを所有する。CLI固有スキーマは各機能に残す。
取得・前処理CLIはSnapshotBuilder.from_tomlを直接呼び、他CLIのprivate factoryを参照しない。
機能CLIはjra_van_retriever.py/preprocessor.py/make_features.py/make_datamart.py/models.py/model_projection.pyとし、
機能同士を登録のためにimportしない。Typer登録は全てmainが所有する。
新規datamart buildはrepeatable --input、--output、既定configs/features.tomlの--features-configを受け、
定義名のみを読み、既存のファイル構築・保存APIへ渡す。失敗はstderr/終了1、成功は行数をstdoutへ出す。
CLIは出力先がいずれかの入力と同じファイルを指す場合、相対パス表記やリンクが異なっても保存前に拒否する。
`datamart build-reference`はcli/reference_datamart.pyが、configuration/reference_datamart.pyで合成した
`configs/reference_datamart/`の設定と固定snapshotを読み、年ごとに読込・計算・書込みを繰り返す。
`--output`は存在しない新しいパスで、親が存在し、processed rootの外にあることを要求する。進捗はstderr、
公開後の要約1行はstdoutへ出す。失敗は終了コード1、Ctrl+Cは130とし、どちらでもstagingを残さない。
`datamart build-reference-prediction`は同じcli/reference_datamart.pyが、学習用datamartのmanifestをSHA-256で固定して読み、`preparation_config`の設定をconfiguration/reference_datamart.pyで検証し、計算契約と特徴量定義の一致をsnapshotの読込前に確かめる。対象日1日をラベルなしで構築し、年ごとの読込は`build-reference`と共有する。出力・進捗・終了コードの規則は`build-reference`と同じである。
ADR-037の`datamart build-reference-prediction-live`も同じモジュールが、同じ検証の後に完全snapshotのRA/SE/HC/WC/UMだけを固定し、対象日を朝に一度だけ準備する。その後、freezeの早い順に`--poll-interval-seconds`ごとにレース別のversionを`read_race_version`で読み、同じ`capture_id`の0B41・0B42がともに`archived`で開始がfreeze以上の取得があれば、そのレースを計算して`<output>/<race_id>/`へ公開する。取得の失敗は即座に、freezeから`--deadline-seconds`（180以下）を過ぎても取得が公開されないレースと、発売締切（freezeの180秒後）より後に初めて取得を見つけたレースは計算せずに保留する。レースごとの結果はstdoutへ1行のJSON、進捗と要約はstderrへ出す。準備・計算・公開の失敗は終了コード1、Ctrl+Cは130で、公開済みのレースは残し、作成中のstagingは残さない。JV-Linkの実行とraw DBへのアクセスはしない。
ADR-060の`datamart build-asof`はcli/asof_datamart.pyが、固定snapshotの12表（450列のための7表、確定オッズの4表、`NL_HR_PAY`）を固定し、`FixedSnapshot.read_table`と`PublicationReader`の`scan_table`・`read_pairs_table`でArrowの表のまま読み、年ごとに発表を選んで計算・保存する。調整する値がないので設定を読まない。出力・進捗・終了コードの規則は`build-reference`と同じである。importとhelpは計算のモジュールを読まない。
`--retrieve --mode=race-day-odds`は、予測用の取得の公開のために`SnapshotBuilder.update_race`をpublisherとして渡す。
`race-day run`（cli/race_day.py、ADR-059）も同じpublisherを渡し、出力を`<jvlink_runtime_dir>/race-day/logs/`の日ごとのログへ書く。
通知はcli/notification.pyが、リポジトリの外のファイルにあるDiscordのWebhookへ送る。URLは画面・ログ・例外に出さない。
ADR-066の収支の通知は、`race-day run`がその日の取得の処理を終えた後に、cli/profit_report.pyが行う。raw DBの払戻、保存した速報、台帳を読み、
その日とその年の合計だけを、取得の通知とは別のWebhookへ送る。送った値を`race-day/profit.json`に置き、変わったときだけ更新を送る。
失敗しても`race-day run`の終了コードは変えない。`[profit_report]`は`ProfitReportProfile.from_toml`だけが読み、`JVLinkConfig`は読まない。`race-day report-profit`は、同じ文面を標準出力へ出すだけである。
ADR-062の`model predict-stages-yearly`と`model evaluate-stages`はcli/stage_models.pyが、configuration/stage_models.pyで合成した`configs/stage_models/`の設定を読む。前者は、SHA-256で固定したdatamartの特徴量と、最後の購入年より前のラベルだけを読み、`predictions.parquet`（と、古いオッズの版の`delayed_predictions.parquet`）・`manifest.json`を公開する。後者は、予測とdatamartをSHA-256で照合し、`score_years`のラベルだけを開いて`report.json`を公開する。どちらも損失を標準出力・進捗に出さない。出力・進捗・終了コードの規則は`build-reference`と同じである。importとhelpは、設定・計算のモジュールとLightGBMを読まない。
ADR-064の`model predict-combination-odds-yearly`と`model evaluate-combination-odds`はcli/combination_odds.pyが、configuration/combination_odds.pyで合成した`configs/combination_odds/`の設定を読む。前者は、確率の予測と、それを作ったdatamartをSHA-256で照合し、最後の購入年より前の結果だけを読んで、`predictions.parquet`（と`delayed_predictions.parquet`）・`manifest.json`を公開する。後者は`score_years`の結果だけを開いて`report.json`を公開する。どちらも、誤差・払戻との比・合成の係数を標準出力・進捗に出さない。固定した読込・進捗・終了コードの処理はcli/stage_inputs.pyが持ち、着順別の経路の4つのCLIが共用する。
ADR-068の`model fit-betting-rule`と`model evaluate-betting-rule`はcli/betting_rule.pyが、configuration/betting_rule.pyで合成した`configs/betting_rule/`の設定を読む。前者は購入年より前の結果だけを読み、`manifest.json`を公開する。回収率は計算しない。後者は、渡されたすべてのシードの値・予測・datamartがつながり、定義が同じであることを確かめた後に、購入年の結果を開き、`report.json`・`bets.parquet`・`tickets.parquet`を公開する。
`model train-stage-models`はcli/stage_artifact.pyが、`configs/stage_models/final.yaml`で固定した入力から1つの購入年のモデルを学習し、書いた成果物を読み直して予測が一致することを確かめてから公開する。購入年の結果は開かず、損失を出さない。
`model evaluate-pl`はcli/pl_evaluation.pyが、configuration/pl_evaluation.pyで合成した`configs/pl_evaluation/`の
設定と`processed_root`を読み、datamart manifestの`snapshot_id`で固定snapshotの`NL_RA_RACE`を期間・venue限定で
読み、表hashを照合する。設定・fold年・variantを検査した後、make_datamart/tables/reference.pyの
`read_reference_datamart_race_ids`でtest年の`races.parquet`をmanifestのSHA-256で照合して`race_id`列だけを先に読み、
snapshotに無いtestレースを拒否し、datamartに無い平地重賞の件数をtest年ごとに記録する。その後、manifestのSHA-256で固定した参考datamartを`read_reference_datamart`で検証して読み、
ADR-035の評価を実行する。`report.json`と`predictions.parquet`を`publish_directory`で新しいディレクトリへ公開する。
helpとimportは設定・datamart・snapshot・LightGBMを読まない。進捗・要約・終了コードは`datamart build-reference`と同じ規則である。
`model compare-pl-variants`はcli/pl_comparison.pyが、configuration/pl_comparison.pyで合成した
`configs/pl_comparison/`の`evaluation_path`・評価2ファイルのSHA-256・`processed_root`・比較の組を検査し、
評価reportをSHA-256で照合し、形式と比較対象variantを検査してdatamartと固定snapshotを決める。予測の
SHA-256を表の読込前に照合し、datamart manifestから閉じた数値列、区分に必須の列、test年の期間・会場を
検査する。次に`NL_RA_RACE`・`NL_SE_RACE_UMA`のhashを固定してdatamart manifestと評価reportの出典に
照合する。予測を読み、uniqueなvariant・test年、variant・test年・race・馬の対応、評価reportのvariantごとの`score_mode`と予測表の
段の追加スコアの2列の照合、保存確率の再計算、
評価reportのtest年と平均を検査し、SHA-256をもう一度照合する。その後にdatamartの全行と、snapshotのtest年の期間・会場の行を読み、
全予測行をdatamartと出走表のキーへ結合してから、
experiments/pl_comparison.pyで9指標の対応ありbootstrap比較と`pl_residual_segments_v1`の残差を組み立て、
`pl_variant_comparison` v1の`report.json`を`publish_directory`で新しいディレクトリへ公開する。
出力は評価・datamart・`processed_root`の中を拒否する。進捗はstderr、公開後の要約1行はstdoutへ出し、
失敗は終了コード1、Ctrl+Cは130とし、どちらでもstagingを残さない。importとhelpは
configuration/pl_comparison.pyとmodels/experiments/pl_comparison.pyを読み込まない。
ADR-038の`model train-pl`はcli/pl_training.pyが、configuration/pl_training.pyで合成した`configs/pl_training/`の設定を読む。出力・設定・固定したdatamartのmanifest・列とvariant・年・LightGBMの予約キーを全体の読込より先に検査し、出典を記録してからdatamartを読み、最終学習を行う。stagingに書いた成果物を読み直してvalidのスコアの一致を確かめてから、`publish_directory`で公開する。stdoutには要約1行（manifestのSHA-256を含む）を出す。helpとimportは設定・学習・成果物のモジュールとLightGBMを読まない。
ADR-039の`model predict-pl-live`はcli/pl_prediction.pyが、`read_pl_model`でモデルを読み、固定snapshotの`NL_RA_RACE`・`NL_SE_RACE_UMA`を固定して対象日の出馬表を`label_free_target_cards`で正規化し、`jra_flat_graded_stakes_v1`の重賞を決める。`--output`を作る前に、出力・SHA-256・モデル・snapshot・最も早いfreezeとラベルの境界を検査する。その後、freezeの早い順に`--poll-interval-seconds`ごとに`<features-root>/<race_id>/`の出現を見て、`read_reference_prediction_features`で読み、snapshotの一致と特徴量の保留を確かめ、experiments/pl_prediction.pyで予測を組み立て、`<output>/<race_id>/prediction.json`を`publish_directory`で公開する。1レースの読込・検査の失敗はそのレースの保留とし、発売締切（発走2分前）より後になっても公開されない特徴量は保留する。レースごとの結果はstdoutへ1行のJSON、要約はstderrへ出す。致命的な失敗は終了コード1、Ctrl+Cは130で、公開済みのレースは残す。helpとimportは成果物・予測の組立のモジュールとLightGBMを読まない。
ADR-042の`model evaluate-final-odds`はcli/final_odds_evaluation.pyが、configuration/final_odds_evaluation.pyで合成した`configs/final_odds_evaluation/`の設定を、出力の検査の後、どの表も読む前に検査する。固定snapshotの`NL_RA_RACE`・`NL_HR_PAY`・O1・O2のhashを先に取り、`NL_RA_RACE`・`NL_HR_PAY`を期間・venue限定で読み、`jra_flat_graded_stakes_v1`を判定する。年ごとにO1・O2を`publication_reader`の`scan`→`select_publication_pairs`→`read_pairs`で読み、`build_race_observations`で観測を組み立てる。最後に`manifest()`でhashを再確認し、評価を実行して`report.json`だけを`publish_directory`で公開する。進捗は表と年ごとにstderrへ、要約1行はstdoutへ出す。失敗は終了コード1、Ctrl+Cは130で、stagingを残さない。helpとimportは設定・評価・補正・指標のモジュールを読まない。
ADR-043の`model backtest-betting`はcli/betting_backtest.pyが、configuration/betting_backtest.pyで合成した`configs/betting_backtest/`の設定を、出力の検査の後に検査する。出力が`processed_root`・PLの評価のディレクトリと同じかその中なら拒否し、PLの評価の`report.json`・`predictions.parquet`のSHA-256を照合して、reportから固定snapshotとdatamartを決める。`sizing: joint`で、選んだvariantの`score_mode`・`temperature_mode`が既定（`shared`・`single`）でなければ、ここで拒否する（ADR-053 Amendment 1）。出力がdatamart・固定snapshotの中でも、`predictions.parquet`とsnapshotの表を読む前に拒否する。固定snapshotの`NL_RA_RACE`・`NL_SE_RACE_UMA`・`NL_HR_PAY`・O1のhashを先に取り、`NL_RA_RACE`がPLの評価の重賞の出典と一致することを確かめる。datamartの保留の理由を読み、予測を`finish_position`なしの候補用の投影と、ADR-044の合成の当てはめ用の投影（`finish_position`を含む7列）で、`predictions.parquet`の2回のhashの照合の間に読む。`NL_RA_RACE`・`NL_HR_PAY`を期間・venue限定で、`NL_SE_RACE_UMA`をtest年の重賞だけ読み、年ごとにO1をADR-042と同じ2 passで読んで、全レースの`place_mid`・`place_low`の的中を組み立てる（O2は読まない）。バックテストを実行し、`report.json`・`bets.parquet`・`races.parquet`を`publish_directory`で公開する。進捗はstderrへ、要約1行はstdoutへ出す。失敗は終了コード1、Ctrl+Cは130で、stagingを残さない。importは設定・方策・指標・入力の整形のモジュールと重い外部ライブラリを読まず、helpは設定・方策・指標・入力の整形のモジュールを読まない。
ADR-045の`model fit-betting-estimator`はcli/betting_backtest.pyが、バックテストの`report.json`をSHA-256で照合し、その`config`を`configuration/betting_backtest.py`と同じ規則で検査して設定とする（設定ファイルを持たず、reportの絶対パスは使わない）。出力が`--backtest`・`--processed-root`・`--pl-evaluation`・固定snapshotと同じかその中なら拒否する。PLの評価の2ファイルのSHA-256と、固定snapshotの`NL_RA_RACE`・`NL_HR_PAY`・O1のhashをreportの記録と照合してから、合成の当てはめ用の予測と、バックテストと同じ関数で最後のtest年までの的中と重賞の集合を読む。成果物をstagingに書いて読み直し、全的中の推定値と係数が一致することを確かめてから`publish_directory`で公開する。stdoutには要約1行（manifestのSHA-256・`target_year`・方法）を出す。失敗は終了コード1、Ctrl+Cは130で、stagingを残さない。
ADR-045の`model propose-bets-live`はcli/pl_prediction.pyが、成果物の`target_year`が`--date`の年と一致することとPLのモデル、推定器を計測したPLの評価のvariantとPLモデルのvariantの名前が一致すること（ADR-051）を起動時に確かめ、`predict-pl-live`と同じ出馬表の重賞を同じ監視のループ（未公開の保留を引数で受け取る）で見る。起動時に`--ledger`の台帳を検査し、`plan_race_day`が返す発走時刻のわかる重賞から、各重賞の確認の要求時刻（先に発走する重賞の発売締切か当日0時（JST））を決める。予測が公開され、台帳を1回読んで検査に通り確認が要求時刻に届いたときだけ計算し、その読込の台帳を購入案に使う。届かなければ発売締切まで待ち、締切で`ledger_unavailable`・`ledger_invalid`・`ledger_unconfirmed`として保留する。`<predictions-root>/<race_id>/prediction.json`を1回だけ読んでhashと解析を同じバイト列で行い、特徴量を予測が記録するmanifestのSHA-256で読み、レース別の取得のversionを`read_race_version`でO1だけ読んで、experiments/bet_proposal.pyで購入案を組み立て、`<output>/<race_id>/proposal.json`を公開する。1レースの読込・検査・公開の失敗（`OSError`・`ValueError`を含む。公開の失敗は`publish_failed`）はそのレースの保留とし、発売締切までに公開されない予測は`prediction_not_published`で保留する。helpとimportは成果物・購入案・台帳のモジュールとLightGBMを読まない。
ADR-046の`model record-purchases`はcli/purchase_ledger.pyが、時計を1回読んで`--bet`の購入と確認の行を台帳へ追記する。台帳は`--create`のときだけ排他的に作り、既存の台帳は読んだ内容のまま変わっていないときだけdata/storage/file_replacer.pyで原子的に置き換える。stdoutに要約1行、上限を超えた累計の警告をstderrへ出す。失敗は終了コード1で台帳を変えない。Ctrl+Cは130で、置換の後に割り込まれた場合は台帳を書いたことを、それ以外は台帳が変わっていないことをstderrに出す。台帳を書くのはこのCLIだけで、`propose-bets-live`は読むだけである。helpとimportは台帳と置換のモジュールを読まない。
ADR-050の`model track-report`はcli/experiment_tracking.pyが、`--database`・`--artifact-root`をcwdの`output/`の下の、互いに異なり`--report-dir`と重ならないパスに限り、`--report-dir`直下の各ファイルのSHA-256と`report.json`をmodels/experiments/report_tracking.pyで検査してから、MLflowの親runと子runを作る。同じ`report_sha256`の`FINISHED`の親runがあれば記録せず終了コード0、途中の失敗では作ったrunを`FAILED`にして終了コード1（Ctrl+Cは130）とする。子runを先に、親runを最後に`FINISHED`にする。出力ディレクトリは読むだけで、MLflowは`--help`では読み込まない。

## 進化時の制約

ADR-030の参考経路では`data/loader/fixed_snapshot.py`がCURRENTを一度だけ固定し、
`reference_input.py`が必要列・レース・期間・馬IDでArrow読込を限定する。
`make_features/reference_raw.py`と`reference_snapshot.py`は純粋な原列換算・集合検証・
通常結果の全レース保留・KettoNum対応・前日調教・父/母父・同期O1/O2を所有する。
`ReferenceEvidence`はnullable実発表時計、null受信時計、宣言利用境界と根拠を区別する。
旧SourceEvidenceと厳格入口は維持し、参考専用入口が同じ21群計算を共有する。
`models/serialization/reference.py`は固定原投影から再計算し、出典・依存集合catalogで重複を抑える。
`snapshot_reference_21_groups_v1`の設定と参考規則をschemaへ固定し、結果利用境界をrunnerへ接続する。
Hydra設定は`configs/reference_input/`、組立CLIは`prepare-reference-input`である。
MLflowへprepared一式と参考保証を保存し、最新予測も厳密版・schema・ラベル利用境界を検証する。
これは固定snapshot内の採用母集団についての参考実験で、過去の受信・訂正時計の証明ではない。

import時のI/O、循環依存、不要なFacade、将来用の空設定・依存は追加しない。
公開API・保存形式・セキュリティ境界の変更は影響を整理し、長期判断をADRに残す。
実装されていないrawからの履歴集計・nested選定と、購入の実行・0円より大きい購入案を現行機能としない（当日の購入案は0円の提示だけ、ADR-045）。
