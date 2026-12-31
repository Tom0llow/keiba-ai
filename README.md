# keiba-ai

ローカルでのJRA-VANレースデータ取得、rawからParquetへの前処理、processedデータの読込、
AI駆動開発の基盤を備えたPython 3.12のプロジェクトである。

## 現状

このリポジトリは、Claude Code + Codexの開発workflow、JVLinkToSQLiteを通じたローカルの
JRA-VANデータ取得境界、版管理されたParquet公開、Parquet専用のローダー境界を含む。引き続き、
配布しないPythonプロジェクトである。

```text
configs/                        # 既存3 TOMLとHydra実験YAML
src/
├─ main.py                      # CLI組立・登録・起動
├─ cli/                         # options/json_ioと機能別CLI
├─ configuration/               # TOML・共通パス・DataPaths・Hydra実験設定
├─ data/                        # 共通データ基盤
│  ├─ loader/                   # JSON・Parquet・SQLite物理読込
│  ├─ preprocessor/             # SQLite値からArrowへの純粋変換
│  ├─ saver/                    # JSON・Parquet物理保存
│  └─ storage/                  # snapshot生成・構造・CURRENT・原子的公開
├─ jra_van_retriever/            # 取得とロック・台帳・復旧
├─ make_features/               # 特徴量契約・生成・監査・テーブル
├─ make_datamart/                # 純粋結合・参考datamartと着順別モデルの入力の組立て・検証・保存契約
├─ models/                      # dataset・ranking・training・backends・evaluation・artifacts・experiments・probability
├─ purchasing/                  # 投票サイトでの購入（ADR-065）
├─ domain/                      # 共有RaceKey
└─ tests/
   ├─ unit/                     # 純粋処理と外部境界mockの分離テスト
   ├─ integration/              # 実ファイル・DB・process・機能接続のテスト
   └─ test_project_environment.py # 既存環境契約の確認
```

プロジェクトにはビルドシステムがない。`uv sync`は、このリポジトリをPythonの配布物として
インストールせずに、ロックされた依存関係をインストールする。

データ契約はADR-005〜008、特徴量登録はADR-020に従う。
[ADR-024](docs/decisions/ADR-024-separate-functional-responsibilities.md)が
ADR-008とADR-021〜023の配置判断を置き換えた責務分離を継承する。
[ADR-025](docs/decisions/ADR-025-group-data-and-separate-cli-contracts.md)によりデータ基盤をdataへ集約し、CLI共通契約と登録の依存を整理した。
全ファイルの最終構成、旧配置の対応表、責務と互換性は
[PR #21リファクタリング記録](docs/refactoring-pr21.md)と
[データ基盤・CLI移行記録](docs/refactoring-pr21-data-cli.md)を参照する。
[ADR-026](docs/decisions/ADR-026-rename-configs-and-classify-tests.md)に従うconfigsへの改名とsrc/tests内の分類、
全テストの分類・旧新対応は[設定・テスト移行記録](docs/refactoring-pr21-configs-tests.md)に記録する。

## データの流れ

すべてのデータ経路は、保存に関する一つの依存方向にそろう。

```text
JV-Link
  -> JVLinkToSQLite
  -> data/raw/race.db
  -> DataPreprocesser
  -> Parquet
  -> DataLoader
  -> training / analysis / prediction
```

`race.db`は、変更可能なrawの取得データの保存先である。モデル向けのコードは、これを直接
読まない。SQLiteの読取取引は`src/data/loader/read_sqlite.py`、純粋変換は
`src/data/preprocessor/sqlite_to_arrow.py`、生成と公開は`src/data/storage/`が所有する。

`src/data/loader/read_parquet.py`は、processedのParquetだけを読む。別の`read_json.py`は、
特徴量やモデルの検証を行わずに、明示されたJSON入力を読む。

保存先のパスは`configs/data.toml`で設定する。

```toml
[paths]
raw_db = "../data/raw/race.db"
processed_dir = "../data/processed"
jvlink_runtime_dir = "../data/runtime/jvlink"
```

## レースデータの取得

レースデータは、ローカルにインストールしたJVLinkToSQLiteの実行ファイルを通じて取得する。
JV-LinkとJVLinkToSQLiteは、Windowsにインストールと設定を済ませておく必要がある。
PythonのコードはJV-Link COMを直接呼び出さず、JRA-VANのサービスキーも保存しない。

ユーザーが所有する`C:\JVLinkToSQLite\setting.xml`はseedとして扱う。取得の動作は
`configs/jvlink.toml`で宣言し、Pythonがhistorical-basic、historical-odds、latest、realtime、
race-day-oddsの各モードの実行用XMLを生成する。

主なprofileは次のとおり。

```toml
[historical_odds]
realtime_data_specs = ["0B41", "0B42"]
race_start_date = 2003-10-04
skip_existing = true

[realtime_history]
realtime_data_specs = ["0B41", "0B42"]

[realtime_current]
realtime_data_specs = ["0B31", "0B32"]
```

`historical-odds`は`[historical_odds].skip_existing = true`を必須とし、`NL_RA_RACE`の完全な
レースキーごとに、不足しているO1/O2のDataSpecだけを要求する。そのレースの行が
`ARCHIVE_O1_ODDS_TANFUKUWAKU`にある場合は`0B41`を、`ARCHIVE_O2_ODDS_UMAREN`にある場合は
`0B42`を省略する。archive表が存在しない場合や空の場合は取得する。行があっても、時系列の
すべての観測を取得したことの証明にはならないため、このworkflowは、archive済みの
レースとspecの組の再取得を意図的にサポートしない。このオプションはrealtimeの取得を変えない。

リポジトリに登録済みの`[historical]` profileは`setup_update`を有効にしているため、
`historical-basic`コマンドは、完全なParquet snapshotを公開する前に、設定された基本データの
DataSpecを取得する。更新フラグを`false`にするのは、対応する基本データの取得を意図的に
無効にする場合だけとする。データベースがない場合は、それでも取得の前に失敗する。

realtime取得の対象レースは、`configs/jvlink.toml`でも設定できる。

```toml
[realtime]
date = 2026-10-04
jyo = "05"
kaiji = "04"
nichiji = "08"
race = "11"
```

`[realtime]`を設定した場合は、CLIで対象レースのオプションを省略できる。CLIで5つのオプションを
すべて指定すると、設定した対象レースより優先される。

JVLinkToSQLiteのrealtimeのO1/O2表は、一時的なstaging表である。これらは直ちに累積のraw表へ
コピーされる。

```text
ARCHIVE_O1_ODDS_TANFUKUWAKU
ARCHIVE_O2_ODDS_UMAREN
```

同一の行の繰り返しは重複除去し、`HappyoTime`が異なる観測は保持する。

開催日の発走前オッズは、`[race_day_odds]`で取得時点を設定する（[ADR-032](docs/decisions/ADR-032-capture-race-day-odds-for-all-bet-types.md)）。

```toml
[race_day_odds]
normal_update = false
setup_update = false
realtime_update = true
normal_data_specs = []
setup_data_specs = []
realtime_data_specs = ["0B31", "0B32", "0B33", "0B34", "0B35", "0B36"]
offsets_minutes = [30, 10, 5, 2]
late_tolerance_seconds = 60
execution_timeout_seconds = 30
tc_check_timeout_seconds = 20
tc_check_lead_seconds = 40
prediction_offset_minutes = 5
```

`tc_check_timeout_seconds`と`tc_check_lead_seconds`は、発走時刻の変更の確認（TC確認）の上限の秒数と、各時点の何秒前に
確認するかで、どちらも必須である。`tc_check_lead_seconds`は`tc_check_timeout_seconds`より大きくする（[ADR-049](docs/decisions/ADR-049-handle-race-day-start-time-changes.md)）。

`execution_timeout_seconds`は、1回の取得でJVLinkToSQLiteを待つ上限の秒数で、必須である。超えた取得は
`failed/jvlink_error`と記録して次の取得へ進む。ただし、`JVOpen`/`JVRTOpen`が`-211`・`-303`を返した取得は、記録した後に
race-day-oddsを終了する（ADR-032 Amendment 3）。2026-11-14・15の計測では、通常の取得の最大は約7秒だった。上限の120秒に達したのはJV-Linkの停止中だけだったので、停止に早く気づくために30秒へ下げた（[ADR-059](docs/decisions/ADR-059-run-race-day-captures-automatically-and-recover-from-stops.md)）。詳細は[当日の運用の実測](docs/experiments/race-day-operation.md)を参照する。

`prediction_offset_minutes`（任意、3〜5）があると、各レースの発走のその分前に、当日の特徴量のための0B41/0B42の
時系列も取得する（ADR-032 Amendment 2、[ADR-037](docs/decisions/ADR-037-build-race-day-reference-features-after-freeze.md)）。
5は参考特徴量のfreeze（発走5分前）と同じ時刻である。3〜5以外の値は、設定の読込で拒否する。取得はfreeze以降に始まり、
発売締切（発走2分前）までに計算を終える必要があるためである。
この取得は`[realtime_history]`（0B41/0B42ちょうど）を使い、同じ予定時刻の0B31〜0B36の取得より先に実行する。
時系列は`ARCHIVE_O1_ODDS_TANFUKUWAKU`/`ARCHIVE_O2_ODDS_UMAREN`へ保存し、そのレースのO1/O2と取得記録を
レース別のParquetへ公開する。そのレースに確定の発表がないためhistorical-oddsは取得済みとせず、次のhistorical-oddsで確定までの時系列をbackfillする（ADR-013 Amendment 1、#66）。

race-day-oddsの実行中は、ほかの取得と、`latest`や`preprocess rebuild`による完全なParquet出力を始められない。
stderrに`... refused: race-day-odds is running for this raw database; retry after it ends`を出し、何も変えずに
終了コード1で終わる（ADR-059）。raw DBはロールバックジャーナル方式で、長い読取の間は取得の書込みが失敗するためである。
調教と競走馬マスタを含む前日の夜の`latest`（ADR-040）は、当日の取得が始まる前に済ませておく。

開催日の取得を自動で行うには、`[race_day_automation]`を設定する（ADR-059）。

```toml
[race_day_automation]
refresh_timeout_seconds = 5400
agent_wait_seconds = 180
retry_wait_seconds = [5, 30, 60]
webhook_url_file = "~/.keiba-ai/discord-webhook-url"
```

`refresh_timeout_seconds`は出馬表の更新の上限、`agent_wait_seconds`は`JVLinkAgent.exe`が動くのを待つ上限、
`retry_wait_seconds`は停止してから再開するまでの秒数で、データのない停止がこの数を超えて続くと通知して終わる。
`webhook_url_file`は、DiscordのWebhookのURLだけを書いたファイルで、リポジトリの外に置く。4つとも必須である。
sectionがなければ`race-day`コマンドだけが使えない。

記録した購入の収支の通知は、`[profit_report]`で設定する（[ADR-066](docs/decisions/ADR-066-send-the-profit-of-recorded-purchases-as-totals-to-discord.md)）。

```toml
[profit_report]
purchase_ledger = "../data/purchases/ledger.jsonl"
webhook_url_file = "~/.keiba-ai/discord-profit-webhook-url"
```

`purchase_ledger`は購入の台帳、`webhook_url_file`は収支を送るチャンネルのWebhookのURLだけを書いたファイルである。どちらも必須で、
取得の通知のWebhookは代わりに使わない。値の誤りは収支の通知だけを止める。止めたいときは、見出しから最後の行まで消す
（見出しだけを消すと、残った行が前のsectionの誤りになり、取得も始まらない）。

DataSpecは`0B31`〜`0B36`の6種ちょうどとする。取得した行は既存のO1/O2 archiveとは別の表へ保存し、
取得ごとの記録を`ARCHIVE_CAPTURE_LOG`へ残す。

```text
ARCHIVE_CAPTURE_O1_ODDS_TANFUKUWAKU
ARCHIVE_CAPTURE_O2_ODDS_UMAREN
ARCHIVE_CAPTURE_O3_ODDS_WIDE
ARCHIVE_CAPTURE_O4_ODDS_UMATAN
ARCHIVE_CAPTURE_O5_ODDS_SANREN
ARCHIVE_CAPTURE_O5_OddsSanrenInfo
ARCHIVE_CAPTURE_O6_ODDS_SANRENTAN
ARCHIVE_CAPTURE_O6_OddsSanrentanInfo
ARCHIVE_CAPTURE_LOG
```

## CLI

依存関係をインストールし、リポジトリのルートからコマンドを実行する。

```powershell
uv sync --locked

uv run python src/main.py --retrieve --mode=historical-basic
uv run python src/main.py --retrieve --mode=historical-odds
uv run python src/main.py --retrieve --mode=latest
uv run python src/main.py --retrieve --mode=realtime
uv run python src/main.py --retrieve --mode=race-day-odds --date 2026-11-15
uv run python src/main.py --retrieve --mode=race-day-odds --recover
uv run python src/main.py race-day run
uv run python src/main.py race-day test-notification
uv run python src/main.py race-day report-profit --date 2027-01-10
```

取得と完全なParquet公開は、workflowごとに分かれている。

- `--retrieve --mode=historical-basic`: 有効な基本データの更新を実行してから、完全なParquet
  snapshotを1つ公開する。このモードは過去のO1/O2オッズを取得しない。
- `--retrieve --mode=historical-odds`: 過去のO1/O2オッズのうち未完了の最も古い年を取得し、
  レースごとの進捗を記録して、1年ずつ続ける。完全なParquet公開は、管理対象のすべての年で
  rawがそろうまで延期し、その後に1回だけ行う。
  取得または公開に失敗しても、rawデータベースと進捗台帳は次回の手動実行で利用できる。
  このコマンドは、運用者が中断するか、対象の年がなくなると停止する。
  `--plan-only`を使うと、書き込みやJVLinkToSQLiteの起動をせずに次の年を確認できる。
  raw DBを長く読むため、race-day-oddsの実行中は始まらない（ADR-059）。
  既存の進捗台帳で`[historical_odds.batch].last_year`だけを大きくすると、台帳へ書き込む次の
  historical-oddsのコマンド（通常の実行、`--recover`、`--confirm-provider-missing`）が、延長前の方針で台帳全体を
  検証してから、延長した年を`pending`として台帳へ加え、`policy_hash`を新しい設定へ移す。`--plan-only`は台帳へ
  書き込まず、延長後の方針で予定を示す（表示する年は、延長した年を含めた中で未完了の最も古い年である）。
  `last_year`を下げる、`first_year`を変える、または他の取得方針も変える場合は、台帳を延長せず拒否する。
  延長の時期と手順は[年次の再学習手順](docs/retraining-operation.md)の「historical-oddsの対象年を延ばす」に従う。
  このコマンドは一つの継続したプロセスを開始する。Task Schedulerへのジョブ登録や、
  曜日の規則の適用は行わない。有効な空のrealtime表で成功した実行は、取得したJVOpen/JVRTOpenの
  戻り値が`-1`の場合に限り`provider_missing/jvopen_no_data`として記録し、再試行しない。
  APIのコードが得られない場合、結果は`failed/empty_response_unverified`のままとなる。
  表の欠落、不正なスキーマ、archiveの失敗、プロセスの失敗は`failed`のままとし、実行を
  停止する。JV-Link APIの公式なエラーコード一覧は[JRA-VAN](https://developer.jra-van.jp/t/topic/822)が公開している。
  進捗台帳は、プロセスの終了コードを、取得したDataSpec別のAPI名と戻り値とは別に保持する。
  管理対象のすべての年が完了すると、CLIは完全なParquetの再構築の前に英語のメッセージを
  表示し、その後、再構築が完了したか失敗したかを表示する。rawデータベースが大きい場合、
  再構築には長い時間がかかることがある。
  旧v1の台帳に、API列のない分類済みの`provider_missing/jvopen_no_data`行がある場合は、最初の
  書き込みでそれを`provider_missing/legacy_provider_missing`へ移行する。新しく自動で記録する
  `jvopen_no_data`行には、常に、取得した`JVOpen`/`JVRTOpen = -1`の証拠が必要となる。
  JRA-VAN側の欠落を確認した後、JVLinkToSQLiteを起動せずに、失敗したその特定のレースを
  確認する。

  ```powershell
  uv run python src/main.py --retrieve --mode=historical-odds `
    --confirm-provider-missing --date 2008-02-03 --jyo 05 --kaiji 01 --nichiji 02 --race 01
  ```

  既定ではO1/O2（`0B41`/`0B42`）の両方を確認する。一方だけを確認するには、`--data-spec 0B41`
  または`--data-spec 0B42`を使う。このコマンドは、失敗した`empty_response_unverified`の項目の
  うち、現在のarchiveに確定の行（`headDataKubun`の`4`・`5`）がないものだけを受け付ける。当日の予測用の取得の行だけがある
  項目も受け付ける（ADR-013 Amendment 1）。
- `--retrieve --mode=latest`: rawデータを更新してから、更新した完全なParquet snapshotを
  公開する。normalの差分だけを取得し、速報系は取得しない（ADR-040 Amendment 1）。RACEに加えて、当日の特徴量が読む坂路調教（SLOP→`NL_HC_HANRO`）・ウッドチップ調教
  （WOOD→`NL_WC_WOOD`）・競走馬マスタ（DIFN→`NL_UM_UMA`）も差分取得する（ADR-040）。BLDN・DIFFは取得しない（特徴量は
  `NL_UM_UMA`の親のIDだけを読み、DIFNがそれを更新するので、前日夜に実行する`latest`の取得を短く保つ）。
  これらの種別の読込位置は`data/runtime/jvlink/latest.xml`に保存され、`[latest.normal_start_floors]`より前の位置は
  下限まで上げてから取得する（まだ有効にしたことのない種別が、2015年からの差分を要求しないため）。下限は、その種別を
  最後に取得した`historical-basic`の収録の終わり以前に置く。初回は下限から当日までの差分を取るので、通常より長くかかる。
- `--retrieve --mode=realtime`: 対象レースの履歴/現在のオッズを取得してarchiveし、その同じ
  `RaceKey`についてレース単位のParquetを公開する。
- `--retrieve --mode=race-day-odds --date YYYY-MM-DD`: 指定日の中央01〜10場の全レースについて、
  `NL_RA_RACE.HassoTime`の`offsets_minutes`の各分前まで待ち、`0B31`〜`0B36`を取得して`ARCHIVE_CAPTURE_*`へ
  保存する。当日の`NL_RA_RACE`は、前日の夜の`latest`で取得しておく。取得ごとに
  `race-day-odds capture <capture_id> <race> -<offset>m <spec>=<status> ...`を出力し、最後の行に件数の要約を
  JSONで出す。失敗があれば終了コード1、Ctrl+Cでは130となる。予定時刻を`late_tolerance_seconds`より過ぎた取得は
  `skipped_late`とする。各時点の`tc_check_lead_seconds`前に`0B14`（その日の日付のキー）を要求して発走時刻の変更を
  読み（TC確認。結果は`ARCHIVE_TC_CHECK_LOG`、変更の行は`ARCHIVE_TC_INFO`に残し、`0B14`の受け皿の`RT_*`の表は削除する）、
  まだ行っていない`0B31`〜`0B36`の取得を、最も新しい発表の変更後の発走時刻で計画し直す（取得記録の`effective_start_at`）。
  予測用の取得（0B41/0B42）は出馬表の予定のままとする。確認の時間がないときは確認を省略して記録し、取得を遅らせない。
  予測用の取得の前に繰上げが分かったレースは、予測用の取得を行わずに`held`（`start_moved_earlier`）と記録して公開し、
  当日の特徴量・予測・購入案はそのレースを保留する。予測用の取得の後に分かった繰上げは、stderrに
  `race-day-odds start moved earlier for race <race_id>: ...`を出すだけで、公開済みの出力は取り消さない（ADR-049）。
  最初の取得の前に実行XMLを一度生成して検証し、設定に誤りが
  あれば取得を始めずに、stderrへ`race-day-odds setup failed: ...`、stdoutへ要約を出して終了コード1で終わる。
  seedのファイル自体がない場合は、従来どおり起動時に例外で終わる（`--recover`も同じ）。
  `JVOpen`または`JVRTOpen`が`-211`・`-303`を返した取得は記録した後に残りの取得を実行せず、stderrへ`race-day-odds stopped: <stop_reason>; see docs/race-day-operation.md`を出してstdoutへ要約JSONを出し、終了コード1で終わる。`--date`で起動し直すと、予定時刻を過ぎた取得は`skipped_late`となる。
  取得の途中で止まった場合は、取得記録の`running`が残り、他の取得モードは復旧するまで拒否される。
  `ARCHIVE_CAPTURE_*`は完全なParquetには公開しないので、`preprocess rebuild`などの完全な再構築で出力する。
  `prediction_offset_minutes`の予測用の取得は、終了するたびにそのレースのParquet（`data/processed/realtime/<race-id>/`）を
  公開し、行に`-<offset>m 0B41=<status> 0B42=<status>`を出す。公開に失敗しても取得は続け、取得記録のreasonに
  `publish_failed`を追記する。race-day-oddsの実行中は、対象日のレースに`--mode=realtime`を実行しない
  （0B31の行が`ARCHIVE_O1`に混ざり、当日の特徴量の市場が変わりうる）。
- `--retrieve --mode=race-day-odds --recover`: 取得はせず、`running`の取得のstagingを退避・初期化して
  `interrupted`にし、`{"interrupted":N}`を出力する。開催のない日でも使える。`--date`とは併用できない。
  常駐中のrace-day-oddsを止めてから実行する。ロックを取れない場合やJVLinkToSQLiteが動いている場合は、
  stderrへ`race-day-odds recovery failed: ...`を出して終了コード1で終わる。`--date`付きの起動でも、
  従来どおり最初に同じ復旧を行う。

- `race-day run`: 出馬表を更新し、今日（JST）のレースがあれば、`--mode=race-day-odds`と同じ取得を最後の予定まで行う。
  JV-Linkの停止や途中終了の後は、残りの取得から再開する。開始・終了・停止・再開をDiscordへ知らせる。
  開催のない日は、出馬表の更新だけを行う（JV-Linkを使い、raw DBを更新する）。土日に開催がないと判定したときは、それも知らせる。06:00〜19:00の外、開催のない日と判定した後、
  その日の取得が終わった後は、出馬表の更新も取得もせずに終了コード0で終わる。やり直しが必要なら
  終了コード1で終わる。出力は`<jvlink_runtime_dir>/race-day/logs/run-<YYYYMMDD>.log`へ書く。タスクスケジューラが
  5分ごとに起動する前提で、登録は[当日の運用手順](docs/race-day-operation.md)に記す（ADR-059）。
  `[profit_report]`があれば、その日の取得が終わった後の起動で、台帳に記録した購入の収支を、その日とその年の合計で送る。
  最後のレースの発走後に速報の払戻（`0B12`）を取り、払戻と台帳の確認がそろえば1通、18:50までにそろわなければ足りないことを書いて1通送る。
  その日の収支が後で変われば、更新を送る（ADR-066）。収支の処理の失敗は、終了コードを変えない。
- `race-day test-notification`: 設定したWebhookへ、確認用の通知を1件送る。`--profit`を付けると、収支のWebhookへ送る。
- `race-day report-profit --date YYYY-MM-DD`: その開催日の収支の通知の文面を、今の台帳と保存済みの払戻から作って標準出力へ出す。取得も送信もしない。今日より後の日付は受け付けない。
- `purchase ...`: 指定した買い目を即PATで購入する。「指定した買い目を即PATで購入する」の節に記す（ADR-065）。

手動の取得モードは、フラグ形式のインターフェースを使う。既存のrawデータからprocessedデータを
公開するための別の`preprocess`コマンドも、引き続き利用できる。

rawデータが既にある場合は、JRA-VANから新たに取得せずに、完全なprocessed snapshotを
再構築できる。

```powershell
uv run python src/main.py preprocess rebuild
```

該当するコマンドでは、`--data-config`と`--jvlink-config`で別の設定ファイルを指定できる。

## processed Parquetの配置

historical/latestの完全なデータセットは、不変のsnapshotである。

```text
data/processed/
├─ CURRENT
└─ snapshots/
   └─ <snapshot-id>/
      ├─ NL_RA_RACE.parquet
      ├─ ARCHIVE_O1_ODDS_TANFUKUWAKU.parquet
      ├─ ARCHIVE_O2_ODDS_UMAREN.parquet
      └─ ...
```

`CURRENT`は、新しいsnapshotのすべての表を書き込んで検証した後にだけ、原子的に置き換える。
そのため、再構築に失敗しても、以前のsnapshotが有効なまま残る。

予測時のrealtime Parquetは、レース単位である。

```text
data/processed/realtime/<race-id>/
├─ CURRENT
└─ versions/
   └─ <version-id>/
      ├─ ARCHIVE_O1_ODDS_TANFUKUWAKU.parquet
      ├─ ARCHIVE_O2_ODDS_UMAREN.parquet
      └─ ARCHIVE_CAPTURE_LOG.parquet   # raw DBに取得記録があるときだけ（ADR-037）
```

realtimeの前処理は、累積のraw archiveを対象のレースだけに絞り込み、O1/O2の2ファイル（raw DBに取得記録が
あれば、そのレースの`ARCHIVE_CAPTURE_LOG`も）を1つの版として公開してから、レースごとの`CURRENT`ポインタを
切り替える。推論の前に、過去の
Parquetをすべて再構築することはしない。

古いsnapshotとrealtimeの版は、別の保持方針を導入するまで、ロールバックと再現性のために
意図的に保持する。

## データローダー

`src/data/loader/processed_data_loader.py`は、公開の読込facadeである。
`src/data/loader/read_parquet.py`は、Parquetの物理読込を所有する。
`src/data/storage/snapshot_store.py`がCURRENTの版を選択し、readerは版を管理しない。

ローダーは次のことができる。

- 有効なsnapshotから完全な表を一覧表示し、読み込む。
- 大きなParquet表を、上限のあるArrowのrecord batchで反復処理する。
- 指定した`RaceKey`について、予測時のO1/O2 Parquetを読む。

汎用SQLite物理readerは`src/data/loader/read_sqlite.py`に置き、snapshot生成工程が利用する。
公開DataLoader APIは引き続きprocessed Parquetだけを読み、raw `race.db`を開かない。
Realtimeもレース別Parquet版を公開してから`read_parquet.py`で読む。

## 計画中の競馬AI

合意済みの製品要件は`docs/requirements.md`に、決定済みの動作は`docs/specification.md`にある。
設計案と未解決の問題は`docs/discussions/`に残っている。明示的で監査済みの数値入力によって、
LambdaRankの学習と予測ができる。rawから特徴量への業務計算と購入判断は、引き続き別の作業とする。

LambdaRank MVPの詳細な実装案は[実装設計](docs/implementation-design.md)にある。

現行の説明変数の契約は[説明変数一覧](docs/feature-list.md)に記載している。

## セットアップと検証

ロックされた開発環境をインストールする。

```bash
uv sync --locked
```

リポジトリのチェックを実行する。

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest
```

単体テストだけを実行する場合は`uv run pytest src/tests/unit`、結合テストは
`uv run pytest src/tests/integration`を使う。引数なしのpytestは両方を実行する。
型検査は`src`全体を対象とし、分類した全テストも含む。環境確認テストは従来の
`src/tests/test_project_environment.py`に置き、既定実行と`pytest src/tests`の両方で収集する。

エージェントのworkflowの結合テストには、PowerShell 7（`pwsh`）が必要である。Windowsでは、
`.claude/skills/`の共用スキルのリンクがシンボリックリンクとしてチェックアウトされるよう、
開発者モードと`git config core.symlinks true`を有効にする。

## 開発workflow

Claude CodeとCodexは、ADR-031とADR-067（`docs/rules/agent-collaboration.md`）に従い、着手からPR作成
までを一続きに行う。軽微でない変更は、Issueの番号か要件をClaude Codeに伝えて始める（`/cc-task`でも
始められる）。人間が関わるのは、次の1と4だけである。

1. Claude CodeがIssueとコードを調べ、大枠の方向性と曖昧な点を一度にまとめて示し、人間が答える。
2. Claude Codeが`.handoff/<task-id>/plan.md`を書く。Codexが`.worktrees/<task-id>/`で実装し、Claude Codeが
   結果を検証して、二系統の独立したレビュー（Claudeのサブエージェント + Codex）を行う。利用上限などで
   Codexが使えないときは、その部分をClaude Codeとサブエージェントが代わる。
3. Claude Codeがコミットし、`keiba-ai-agent` GitHub AppとしてpushしてPRを作成し、CIに対応する。
4. 人間がGitHub上でPRをレビュー・承認し、マージする。`main`のrulesetは、最新のpushに対する
   人間の承認を必須とし、Appによるマージを防ぐ。

エージェント識別の一度だけの設定は、`docs/rules/git-workflow.md`に記載している。

リポジトリの指示は`AGENTS.md`に、現行のアーキテクチャの事実は`ARCHITECTURE.md`にある。

## 特徴量の登録とPython APIの移行

`configs/features.toml`は、F01〜F21の群ID、名前、宣言順を所有する。これらは、モデルの数値
allow-listとは独立した、安定したJSON識別子である。各`[[features]]`項目は`id`と`name`だけを持つ。
catalogは実装済みのすべての群と一致しなければならず、ID・名前の重複、不正な形式の項目、
未知の名前、実装の欠落は拒否する。IDを変更するには、既存のJSONの利用者を考慮する必要がある。
モジュールのimportやCLIのヘルプの表示では、このファイルを読まない。

```bash
uv run python src/main.py model explanatory-variables --input inputs.json --output features.json --features-config configs/features.toml
```

`--features-config`の既定値は`configs/features.toml`である。その他のコマンドと、その既存の
引数、JSONキー、終了コードは、契約を維持する。

Pythonの呼出し側は、catalogを明示的に1回読み込み、同じregistryを再利用する。

```python
from make_features.catalog.loader import load_feature_definitions
from make_features.catalog.registry import create_feature_registry
from make_features.explanatory_variables import build_explanatory_variables
from make_features.jockey_combination import build_jockey_combination
from make_features.tables.parquet import read_feature_table, write_feature_table

registry = create_feature_registry(load_feature_definitions("configs/features.toml"))
result = build_explanatory_variables(batch_inputs, registry=registry)
definition = registry.by_name("jockey_combination").definition
table = build_jockey_combination(
    jockey_inputs, definition=definition, column_types=column_types
)
write_feature_table(table, "jockey.parquet", registered_names=registry.names)
restored = read_feature_table("jockey.parquet", registered_names=registry.names)
```

上の`batch_inputs`、`jockey_inputs`、`column_types`は、呼出し側が渡す検証済みの入力と、明示的な
Arrowのscalar型である。登録によって、新しい計算規則が承認されたり、モデル学習に列が追加されたり
することはない。

`make_features`パッケージは、実装を再exportしなくなった。個別のbuild APIは各特徴量モジュールから、
`FeatureTableRow`は`make_features.contracts.rows`から、入力・結果の型は
`make_features.contracts.types`から、表の構築は`make_features.tables.build`から、表の検証は
`make_features.validation.table`から、永続化は`make_features.tables.parquet`からimportする。
元からある前走結果、オッズ比、血統のbuild APIは、引数とmetadataを維持し、F識別子を持たない。
その他の個別のbuild APIは、現在は`definition`を必須とし、一括の生成・監査は`registry`を必須とする。
表とdatamartのAPIは、それらの群について`registered_names=registry.names`を必須とし、省略時は
元の3つについて固定の検証を維持する。

`DataRetriever`は`jra_van_retriever.retriever`から、`DataPreprocesser`は
`data.storage.snapshot_builder`から、`DataLoader`は`data.loader.processed_data_loader`から、
`DataPaths`は`configuration.data_paths`から、`RaceKey`は`domain.race_key`からimportする。
rawのレースキー行は`jra_van_retriever.parsing.race_key.race_key_from_row`で変換する。
datamartの純粋な結合は`make_datamart.builder`から、ファイルからの構築と永続化は
`make_datamart.tables.parquet`から、検証は`make_datamart.validation.table`からimportする。
既存の5つの公開名は、すべて引き続き`make_datamart`から利用できる。以前`make_datamart.builder`から
importしていたファイル系の名前は、`make_datamart.tables.parquet`へ移る。以前の統合データ
モジュール、`features/common/`、`features/make_features.py`、およびモジュールの`SPEC`定数は
削除された。現在の`src/data/`は、既に分離したデータの責務をまとめている。取得済みのデータと
既存のParquet成果物は、元の場所と形式のまま残る。`docs/GUARDED_WORKFLOW_REPAIR.md`は、
ADR-031によりguarded workflowと共に削除した。

## Datamart CLI

既存の中間Parquetを指定順に左結合し、検証済みDatamartを保存する。

```powershell
uv run python src/main.py datamart build --input previous.parquet --input odds.parquet --output datamart.parquet --features-config configs/features.toml
```

`--input`は結合順に繰り返す。`--features-config`は既定で`configs/features.toml`を使用し、
宣言された特徴量名を読込・結合・保存の検証へ渡す。元の3特徴量は従来の固定スキーマも使用できる。
F01〜F21と独自IDの登録では、既存APIと同じ列・metadata・時点検証を維持する。
`--output`がいずれかの`--input`と同じファイルを指す場合は、相対パス表記やリンクが異なっても拒否する。
入力や結合の失敗は標準エラーへ表示して終了コード1とし、保存処理へ進まない。
成功時は`datamart saved: N rows`を標準出力へ表示する。

共通設定の物理読込は`configuration.loader.load_toml`、パス解決は
`configuration.path_resolver.resolve_path`が所有する。機能設定がこの基盤へ依存し、
基盤から取得・特徴量・モデルへの依存はない。

## HydraとMLflowによる学習・予測

リポジトリのルートから実行する。入力は既存`model audit/features`と同じ明示JSONであり、
`schema_id`、順序付き`feature_names`、各馬の`race_id`/`horse_id`/timezone付き`freeze_at`、
`features`、特徴量別`available_at`を含む。学習入力には全行の`finish_position`も必要となる。
旧入力の数値allow-listは`ability`と`historical_odds`を維持する。計算した21群の数値列を使う場合は、
[model prepare-input](docs/model-input-preparation.md)で明示選択と計算契約・ラベル出典を持つ入力を作る。
欠損は保持し、最終オッズによる補完や、raw Parquetからの能力値・利用可能時刻の推測は行わない。
既存の入力検証・保存と、新しい正規化観測からの計算・モデル投影は別の入口である。

```powershell
uv run python src/main.py model train --override "data.input=output/inputs/training.json" --override "split.test_races=10" --override "model.parameters.n_estimators=50"
uv run python src/main.py model predict --override "data.input=output/inputs/prediction.json" --override "model.version=1" --override "data.selection=latest_date"
uv run mlflow ui --backend-store-uri sqlite:///output/mlflow/mlflow.db --host 127.0.0.1
```

`configs/experiments/train.yaml`と`predict.yaml`をHydra Compose APIで合成する。
`model/lambdarank.yaml`、`mlflow/local.yaml`の既定グループと反復`--override`で、
学習パラメータ、入力、holdoutレース数、出力、MLflowの実験名・登録名・保存先を管理する。
独自YAMLは`--config-dir`と`--config-name`で選ぶ。相対パスは実行時の作業ディレクトリから解決し、
出力・MLflowデータベース・artifactはその`output/`内に限定する。既存3 TOMLは変更しない。

学習は共通freeze_atを持つレースを厳密な時間順で受け取り、末尾の設定レース数をholdoutにする。
それより前の全レースだけで学習し、holdoutのNDCG@3・Top1精度・Top3一致割合とscore/rankを記録する。
各学習はMLflow登録名の新versionを作成する。予測は`mlflow.registered_model_name`と正整数の
`model.version`を固定し、schema、native成果物、学習末時点より後であることを検証する。
予測値はscore/rankであり、確率や購入案は生成しない。

`latest_date`は、入力JSON内のfreeze_atを`data.date_timezone`（既定Asia/Tokyo）へ変換した
最大日付の全レースを選ぶ。ローカル取得済みの最新日、提供元の最新公開日、未来のライブ予測とは
区別する。OSのファイル更新時刻は使わず、データの自動取得もしない。古い入力ならその入力の最新日となる。

各runは`output/experiments/<run_id>/`へ解決済み設定、監査と分割の件数・期間、予測、実効学習値、
入力hash、ソースhash一覧、uv.lock hash、依存versionを保存し、MLflow artifactへ記録する。
既定のSQLiteは`output/mlflow/mlflow.db`、artifactは`output/mlflow/artifacts`。
学習のnative一式は既存のmodel/metadata/ready形式を維持し、版に学習時点とhashを紐付ける。
失敗runはFAILEDとなり、入力と既存出力は置き換えない。SQLiteとartifactは一緒に保全する。
合成入力を使う統合テストの成功は、実データの学習結果として扱わない。
設計の理由と境界は[ADR-027](docs/decisions/ADR-027-manage-ranking-experiments-with-hydra-and-mlflow.md)を参照する。

## 正規化観測から全21群を計算する

既存21ファイルの`calculate_*`は、証跡付き正規化観測から履歴・条件補正・調教・市場・
対戦グラフ等を数値計算する。既存の計算済み値を受ける`build_*`と旧モデルallow-listは維持する。

```powershell
uv run python src/main.py model calculate-features --input output/inputs/normalized.json --output output/features/calculated.json --config-dir output/feature-config
```

`output/feature-config/calculate.yaml`には`configs/feature_calculation/calculate.yaml`の
全必須パラメータ（`???`）を、選定証跡と共に明示する。運用値の既定採用はない。
入力は`schema_version=1 / observations`を持つJSONであり、原観測の出典・版・hashと
実際の発表/受信/事象時計、完全な固定出馬表・過去通常結果、coverageを要求する。
対象と同日の履歴や当該結果は利用せず、各過去出走の基準もその出走より過去だけで求める。
出力は値・既存監査・全依存manifest・欠損理由を持つ新規JSONで、既存出力を上書きしない。

[入力・設定・時点・列契約](docs/feature-calculation.md)を参照する。
JSONの証跡宣言を検証できても、外部の原本・過去受信履歴を照合したことにはならない。
現存raw/Parquetの証跡不足を時刻の仮置きで補わず、厳格な実データ学習・最新予測は
必要な証拠がそろうまで開始しない。モデル列への自動写像・自動採用も行わない。

学習へ接続する場合は[計算結果のモデル入力準備](docs/model-input-preparation.md)に従う。
計算列の選定と意味上設定をHydraで明示し、計算契約のhashと学習ラベルの受信時刻を検証する。

## 現存Parquetから全21群で参考学習する

`model prepare-reference-input`は固定snapshotと明示manifestから全21群を計算する。
ユーザーが選択した保存発走時刻・発表時受信の仮定、過去訂正時点未検証を実測時計と区別し、
通常結果以外はレース全体を理由付きで保留する。対象の最終結果・馬場・馬体重・オッズを
特徴量へ流用せず、欠損も保持する。既存の厳格経路は引き続き実測証跡を要求する。

[設定、manifest例、加工影響、準備・MLflow学習・厳密版予測の手順](docs/experiments/reference-real-input.md)
と[ADR-030](docs/decisions/ADR-030-connect-pinned-snapshots-with-explicit-reference-assumptions.md)を参照する。
`configs/reference_input/trial.yaml`は全21群から各1列を選ぶ明示的な初期実験設定で、最適値ではない。

## 全期間の参考特徴量datamartを構築する

`datamart build-reference`は、固定snapshotから対象期間の中央全レースについて全21群を時系列順に
一度だけ計算し、閉じた数値列の全列・群ごとの利用可能時刻・ラベルを年ごとのParquetへ保存する。
参考規則と計算式は`model prepare-reference-input`と同じで、読込時に21群を再計算しない。

```powershell
uv run python src/main.py datamart build-reference --config-name measure --override processed_root=data/processed --override snapshot_id=098ce3f4b5d7480282269218d80cef05 --output output/reference-datamart-2025
```

`--output`は存在しない新しいパスで、processed rootの外に置く。`configs/reference_datamart/build.yaml`は
`snapshot_id`（nullなら最初の一度だけCURRENTを解決する）以外を必須値`???`とし、`measure.yaml`は計測用の明示値（対象2025年、履歴2005年から）である。
形式・検証・計測結果は[参考特徴量datamartの構築と計測](docs/experiments/reference-feature-datamart.md)と
[ADR-034](docs/decisions/ADR-034-build-full-period-reference-feature-datamart.md)を参照する。

## 着順別モデルの入力を構築する

`datamart build-asof`は、固定snapshotから、着順別の確率モデル（#142）の入力450列、freezeの馬連のオッズ、ラベル、組合せの確定オッズと払戻を、年ごとのParquetへ保存する。参考特徴量とは
別の経路で、運用中のPL・購入案はこの出力を読まない（[ADR-060](docs/decisions/ADR-060-build-the-stage-model-path-beside-the-pl-path.md)）。

```powershell
uv run python src/main.py datamart build-asof --processed-root data/processed --snapshot-id 098ce3f4b5d7480282269218d80cef05 --target-start 2005-01-01 --target-end 2025-12-31 --output output/asof-history-2005-2025
```

規則は固定で、設定ファイルはない。列の定義・時点の規則・保存形式・照合の記録は[着順別モデルの入力](docs/asof-history-features.md)を参照する。
`--quote-cutoff-minutes 10`を付けると、10分前より新しいオッズを使わない版を作る。評価だけに使う。

## 着順別の確率モデルを年ごとに学習し、採点する

`model predict-stages-yearly`は、購入年ごとに、その年より前の結果だけで1着・2着・3着のモデルを学習し、予測を保存する。着順と損失は出力しない。
`model evaluate-stages`は、保存した予測を、設定の年だけ採点する（[ADR-062](docs/decisions/ADR-062-evaluate-the-stage-probability-models-on-yearly-walk-forward-predictions.md)）。運用中のPL・購入案は、これらの出力を読まない。

```powershell
uv run python src/main.py model predict-stages-yearly --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --output output/stage-predictions
uv run python src/main.py model evaluate-stages --config-name develop --override predictions_path=output/stage-predictions --override predictions_manifest_sha256=<manifestのSHA-256> --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --output output/stage-evaluation
```

- 10分前のオッズでの採点は、`delayed_datamart_path`と`delayed_datamart_manifest_sha256`に`--quote-cutoff-minutes 10`の版を渡して学習する。
- `develop`は2010〜2020年、`confirm`は2021〜2025年を採点する。`confirm`は、コードを固定した後に1回だけ使う。
- 式・設定・保存形式・結果は[着順別の確率モデル](docs/stage-probability-models.md)を参照する。

## 組合せの確定オッズを年ごとに予測し、採点する

`model predict-combination-odds-yearly`は、5分前の情報から、馬連・ワイド・3連複の全組合せの確定オッズを購入年ごとに予測し、払戻との比と、3連複の市場との合成の係数とともに保存する。
`model evaluate-combination-odds`は、保存した予測を、設定の年だけ採点する（[ADR-064](docs/decisions/ADR-064-predict-combination-final-odds-yearly-and-correct-them-by-paid-returns.md)）。運用中のPL・購入案は、これらの出力を読まない。

```powershell
uv run python src/main.py model predict-combination-odds-yearly --override stage_predictions_path=output/stage-predictions --override stage_predictions_manifest_sha256=<manifestのSHA-256> --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --override last_year=2020 --output output/combination-odds
uv run python src/main.py model evaluate-combination-odds --config-name develop --override predictions_path=output/combination-odds --override predictions_manifest_sha256=<manifestのSHA-256> --override stage_predictions_path=output/stage-predictions --override stage_predictions_manifest_sha256=<manifestのSHA-256> --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --override delayed_datamart_path=null --override delayed_datamart_manifest_sha256=null --output output/combination-odds-evaluation
```

- 10分前のオッズでの採点には、両方のコマンドの`delayed_datamart_path`と`delayed_datamart_manifest_sha256`に、確率の予測に使った`--quote-cutoff-minutes 10`の版を渡す。採点で省くときは、上のように`null`を明示する。
- 開発では必ず`last_year=2020`を付ける。2025年までの予測は、2021〜2024年の結果の一部を含むので、コードを固定した後に1回だけ作る。`confirm`での採点も1回だけとする。
- 式・設定・保存形式・結果は[組合せの確定オッズの予測](docs/combination-final-odds.md)を参照する。

## 当日の未確定レースの参考特徴量を作る

`datamart build-reference-prediction`は、学習用の参考datamartにmanifestのSHA-256で固定し、同じ計算設定・
参考規則・計算器で、対象日1日の特徴量を結果を読まずに作る
（[ADR-036](docs/decisions/ADR-036-build-label-free-reference-features-for-unfinished-races.md)）。

```powershell
uv run python src/main.py datamart build-reference-prediction --reference-datamart <学習用datamart> --reference-datamart-manifest-sha256 <manifestのSHA-256> --date 2025-12-28 --processed-root data/processed --output output/reference-prediction-20251228
```

- 計算設定と参考規則は、学習用datamartのmanifestだけから取る。特徴量定義と計算契約が異なれば、snapshotを読む前に
  失敗する。
- `--processed-root`は必須とする。学習用datamartに記録されたパスは、構築時のcwdからの相対パスのことがあるためである。
- `--snapshot-id`を省略すると、CURRENTを最初の一度だけ解決する。snapshotに対象日のレースがなければ終了コード1になる。
- 出力の形式は`reference_prediction_features`で、ラベルの列を持たない。manifestの`source_datamart`は、学習用datamartとの
  結び付き（ラベルの利用境界を含む）を記録する。`freshness`は、調教と血統の鮮度を記録する。
- freezeより後のO1の発表がsnapshotにない対象は、`market_not_observed_after_freeze`で保留される。対象が全件保留でも、
  行数0の出力を公開して終了コード0とする。
- freeze以前のO1で取消が示された出走馬がいるレースは、学習と同じく`target_pre_freeze`で保留される（#46）。
  当日は取消が起きやすいため、対象から外れるレースが多くなりうる。
- 出力のmanifestの`market_source`は`{"kind": "complete_snapshot"}`である（format_version 2）。format_version 1の出力は
  読込APIが拒否するので、このコマンドで作り直す。
- 当日の発走前の予測には、次の`build-reference-prediction-live`を使う。調教・血統の当日の取得（#61）はまだない。
- 実データでは1日分で約3.5分・約4.6GBかかる。race-day-oddsの常駐と同じ機械で重ねると、取得が遅れることがある。

`datamart build-reference-prediction-live`は、[当日の運用手順](docs/race-day-operation.md)に従い、前日の夜に固定したsnapshotで
対象日を一度だけ準備する。race-day-oddsの予測用の取得（`prediction_offset_minutes`）がレース別のParquetを公開するのを待って、
レースごとに特徴量を公開する（ADR-037）。

```powershell
uv run python src/main.py datamart build-reference-prediction-live `
  --reference-datamart <学習用datamart> `
  --reference-datamart-manifest-sha256 <manifestのSHA-256> `
  --date 2026-11-15 --processed-root data/processed `
  --snapshot-id <CURRENTのID> `
  --output output/race-day-20261115
```

- 前日の夜に`latest`（完全snapshotの公開を含む）を済ませてそのsnapshotのIDを控え、当日の朝にrace-day-oddsを起動した後に、そのIDを`--snapshot-id`に指定して実行する。
  完全snapshotは`NL_RA_RACE`・`NL_SE_RACE_UMA`・`NL_HC_HANRO`・`NL_WC_WOOD`・`NL_UM_UMA`だけを固定する。
- freezeの早い順に、`--poll-interval-seconds`（既定5秒）ごとにレース別のParquetを読む。同じ`capture_id`の0B41・0B42が
  ともに`archived`で、開始がfreeze以降の取得があれば、そのレースを計算して`<output>/<race_id>/`へ公開する。
  各レースの出力は`reference_prediction_features`（format_version 2）の1レース分で、`market_source`に取得と読んだファイルの
  SHA-256を記録する。
- 予測用の取得が失敗・`skipped_late`などで終わったレースはすぐに、freezeから`--deadline-seconds`（既定150秒、180以下）を
  過ぎても取得が公開されないレースは計算せずに保留する。これらは出力を公開しない。締切を過ぎた後でも、発売締切
  （freezeの180秒後）までの読込で取得が見つかれば、そのレースは計算する。発売締切より後に初めて見つかった取得は
  計算しない（起動が遅れた場合・再起動した場合も同じ）。
- 出力を公開しない保留の`reason`は次のとおりで、`stage`は`target_pre_freeze`である。
  - `race_day_fetch_<status>: <取得記録のreason>`: 予測用の取得が`archived`以外で終わった（例: `race_day_fetch_failed: jvlink_error`）。
  - `race_day_fetch_not_published`: 締切までに条件を満たす取得が公開されなかった。
  - `ambiguous_race_day_fetch`: 条件を満たす取得が2つ以上あった。
  - `race_day_sales_closed`: 条件を満たす取得を、発売締切（freezeの180秒後）より後に初めて見つけた。
  - 市場の前に保留した対象は、ビルダーの保留の`stage`と`reason`をそのまま出す。
- stdoutには、レースごとに1行のJSON（`race_id`・`status`（`published`/`held`）・`stage`・`reason`・`output`・
  `manifest_sha256`・`rows`）を出す。計算で保留になったレースも出力を公開し、`status`は`published`、`stage`と`reason`に
  保留の内容が入る。stderrには、準備の進捗・レースごとの所要秒数・最後の要約（stdoutの行数と同じ`targets`・`published`・`held`）を出す。
- 準備・計算・公開の失敗は終了コード1、Ctrl+Cは130とする。公開済みのレースの出力は残る。`--output`は新しいパスなので、
  途中で再起動すると出力先が分かれる。
- 既定値は2026-11-14・15に確認した。特徴量はfreezeの約5〜6秒後に公開され、16レース中約3レースではfreeze時の`0B41`が発走10〜11分前の発表だった。詳細は[当日の運用の実測](docs/experiments/race-day-operation.md)を参照する。

結果と計測は[当日の未確定レースの参考特徴量の構築と計測](docs/experiments/reference-prediction-features.md)を参照する。

## 年単位foldでtop-3 PLの着順確率を評価する

`model evaluate-pl`は、全期間の参考datamartから年単位の拡大型fold（train〜Y−2・valid Y−1・test Y）で
top-3 Plackett–Luceの着順確率をLightGBMで学習し、validでearly stoppingと温度の校正を行い、testで同時点の
市場確率と比較する。モデルは保存せず、`report.json`と`predictions.parquet`だけを新しいディレクトリへ公開する。

```powershell
uv run python src/main.py model evaluate-pl --config-name measure --override processed_root=data/processed --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --output output/pl-evaluation-2016-2025
```

`configs/pl_evaluation/evaluate.yaml`はすべて必須値`???`で、`measure.yaml`が実データ用の明示値
（train 2006年から、test 2016〜2025年、7 variant）を持つ。variantは、閉じた数値列の全44列（`all_columns`）、市場の単勝オッズ列を
除く列（`without_market`）、ADR-051で加えた8列を除く元の36列（`without_added_columns`）、加えた列の群を1つずつ除く4つ
（`without_post_position`・`without_horse_age`・`without_signed_gap`・`without_top3_rate`）である
（[ADR-051](docs/decisions/ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)）。processed root、datamartの
パス、`datamart build-reference`が出したmanifestのSHA-256は`--override`で渡す。手順・出力形式・結果は
[着順確率モデルの評価](docs/experiments/pl-probability-model.md)と
[ADR-035](docs/decisions/ADR-035-evaluate-top3-plackett-luce-probabilities-on-yearly-folds.md)を参照する。
設定の`lightgbm`では、objective・metric・反復数・early stopping・verbosity・`use_missing`・`zero_as_missing`・
`num_class`・`num_classes`を指定できず、boostingは`gbdt`だけを許す（反復数とearly stoppingは`num_boost_round`・
`early_stopping_rounds`で指定する。最終学習の`model train-pl`と共通の予約キー。ADR-035 Amendment 2・4。
出力の数は`score_mode`で決まる）。

variantには任意のキー`temperature_mode`を書ける。値は`single`（省略時と同じ。1つの温度）か`per_stage`
（1〜3着の段ごとの温度、[ADR-055](docs/decisions/ADR-055-compare-per-stage-pl-temperatures-in-evaluation.md)）である。
`per_stage`では、校正後の指標と予測表の確率に段ごとの温度を使う。reportの`folds[].variants.<name>.stage_temperatures`と、
予測表の`stage1_temperature`〜`stage3_temperature`に、その温度を記録する。`temperature`は、どちらでも1つの温度である。
`model train-pl`はこのキーを受け付けない。

variantには任意のキー`score_mode`も書ける。値は`shared`（省略時と同じ。1頭に1つのスコア）、`first_stage_offset`
（共通のスコア`s`と1着の段の追加スコア`d₁`の2出力で、段のスコアは`(s+d₁, s, s)`）、`first_third_stage_offsets`
（さらに3着の段の追加スコア`d₃`を持つ3出力で、`(s+d₁, s, s+d₃)`）である
（[ADR-056](docs/decisions/ADR-056-compare-pl-stage-offset-scores.md)）。`temperature_mode`とは独立に組み合わせられる。
reportの`variants[]`に`score_mode`を記録し、予測表の`score`の直後に`first_stage_offset`・`third_stage_offset`の2列を出す
（`shared`では0.0）。`score`はどの方式でも共通のスコア`s`である。`model train-pl`はこのキーを受け付けない。

段階3の精度改善は、test 2021〜2025年でseed 0と1の2回比べて選ぶ
（[ADR-054](docs/decisions/ADR-054-select-stage-3-improvements-on-2021-2025-and-confirm-on-2026.md)）。
段ごとの温度の比較は`stage_temperatures` profile、段の追加スコアの比較（ADR-054 Amendment 1の探索的Stage A）は
`stage_offsets` profileで行う。seed 1は`--override lightgbm.seed=1`で指定する。
2026年のStage B（ADR-054決定5）は`stage_offsets_stage_b` profileで行う。test年は2026年で、variantは`all_columns`と`all_columns_first_stage_offset`の2つである。手順は[段の追加スコアの比較](docs/experiments/pl-stage-offsets.md)にある。

```powershell
uv run python src/main.py model evaluate-pl --config-name stage_temperatures --override processed_root=data/processed --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --output output/pl-stage-temperatures-2021-2025-seed0
uv run python src/main.py model evaluate-pl --config-name stage_temperatures --override processed_root=data/processed --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --override lightgbm.seed=1 --output output/pl-stage-temperatures-2021-2025-seed1
uv run python src/main.py model evaluate-pl --config-name stage_offsets --override processed_root=data/processed --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --output output/pl-stage-offsets-2021-2025-seed0
uv run python src/main.py model evaluate-pl --config-name stage_offsets --override processed_root=data/processed --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --override lightgbm.seed=1 --output output/pl-stage-offsets-2021-2025-seed1
```

### 公開済みPL評価のvariantを比較する

`model compare-pl-variants`は、公開済みのPL評価を再実行せず、`report.json`と`predictions.parquet`を
SHA-256で固定してvariant同士の比較と区分別残差を求める。比較の組は`candidate`（候補）と`baseline`（基準）の
リストで指定する。評価のdatamartは閉じた数値列（ADR-051の後は44列）と照合するので、36列の評価（2026-12-23の切替まで
運用の評価だった`output/pl-evaluation-2016-2025-graded-final3`と、ADR-055・ADR-056のStage A）は拒否される。
それらはADR-051の前のcommit（`d950cab`）で比べる。
下の例は、2027年向けの作り直しの44列の評価を比べる。

```powershell
uv run python src/main.py model compare-pl-variants `
  --override evaluation_path=output/pl-evaluation-2016-2026 `
  --override pl_report_sha256=<report.jsonのSHA-256> `
  --override pl_predictions_sha256=<predictions.parquetのSHA-256> `
  --override processed_root=data/processed `
  --override 'comparisons=[{candidate:all_columns,baseline:without_market}]' `
  --output output/pl-variant-comparison-2016-2026
```

出力は`pl_variant_comparison` v1の`report.json`である。評価2ファイル、datamart manifest、固定snapshotの
hashと識別、設定、provenance、test年、variantごとの指標、候補・基準の対応ありbootstrap比較、
`jra_flat_graded_stakes_v1`部分集合、`pl_residual_segments_v1`の定義とvariantごとの勝ち・3着以内の
`actual`・`expected`・`ratio`・`z`を含む。比較指標は`winner_log_loss`、`multiclass_brier`、
`exacta_log_loss`、`quinella_log_loss`、`trifecta_log_loss`、`trio_log_loss`、`stage1_nll`、
`stage2_nll`、`stage3_nll`の9つである。`z`は馬の事象を独立Bernoulliとみなす近似の標準化残差であり、
検定の統計量や自動的な採否判定ではない。variantの採否はreportを確認した人間が行う。
予測表に`stage1_temperature`〜`stage3_temperature`の3列があれば、その温度で確率と指標を計算し直し、
無ければ`temperature`を全段に使う（ADR-052 Amendment 1）。段ごとの温度の評価は、`stage_temperatures` profile
（`configs/pl_comparison/stage_temperatures.yaml`。候補`all_columns_stage_temperatures`、基準`all_columns`）で
`--config-name stage_temperatures`を付けて比べる。
予測表に`first_stage_offset`・`third_stage_offset`の2列があれば、評価reportのvariantごとの`score_mode`と照合し、
`shared`以外では段のスコアで確率と指標を計算し直す（ADR-052 Amendment 2）。2列が無い既存の予測表と、
`score_mode`が無い既存のreportは`shared`として読む。段の追加スコアの評価は、`stage_offsets` profile
（`configs/pl_comparison/stage_offsets.yaml`。候補`all_columns_first_stage_offset`と
`all_columns_first_third_stage_offsets`、基準`all_columns`）で`--config-name stage_offsets`を付けて比べる。
Stage Bは`--config-name stage_offsets_stage_b`を付け、候補`all_columns_first_stage_offset`と基準`all_columns`を比べる。
比較の各scopeは`pooled`と`by_test_year`を持ち、空でない値では`race_count`を9指標と同じ階層に
1回だけ記録する。各指標には`candidate_mean`、`baseline_mean`、`mean_difference`、
`confidence_interval_lower`、`confidence_interval_upper`、`conclusion`を記録する。
`variants`はvariant名をキーとするobjectで、各variantは`all_test_races`と
`jra_flat_graded_stakes_v1`を持つ。各scopeは`pooled`と`by_test_year`からなり、空でない値には
`race_count`と9指標のレース平均を記録する。`segments`は`definition_version`、固定の
`residual_definition`、各区分名を同じ階層のキーとして持つ。`residual_definition`は`ratio`の
`actual / expected`（expectedが1頭あたり1e-12以下なら0としてnull）と、`z`の式・`sum(p * (1 - p))`が1頭あたり1e-12以下ならnull・独立Bernoulli近似で
検定統計量ではないことを記録する。利用可能な区分には`definition`、`available: true`、
`variants`を、利用できない区分には`definition`、`available: false`、`reason`を記録する。

ADR-051の前のコードによる、当時の運用の評価`output/pl-evaluation-2016-2025-graded-final3`（36列、`all_columns`と`without_market`）での
確認では、両variantのpooled calibrated平均と29,754レースが保存済み予測から再現された。ダート4区分と
馬齢3・6・7歳以上の残差はPR #119の試行値と一致し、符号付き着差を使う2区分は36列のdatamartに列がないため
`unavailable`となった。`output/pl-comparison-2016-2025-graded-final3/report.json`の生成は約75秒、
ピークcommitは3.1 GBだった。

## top-3 PLの最終モデルを学習して保存する

`model train-pl`は、評価と同じ手順（validでearly stoppingと温度を決める）で最終モデルを学習し、成果物
`pl_top3_model`として新しいディレクトリへ公開する（[ADR-038](docs/decisions/ADR-038-train-and-persist-the-final-top3-pl-model.md)）。
年1回の作り直しと切替の手順は[年次の再学習手順](docs/retraining-operation.md)を参照する。

```powershell
uv run python src/main.py model train-pl --config-name final --override datamart_path=<datamart> --override datamart_manifest_sha256=<manifestのSHA-256> --output output/pl-final-model-2006-2025
```

- `configs/pl_training/train.yaml`はすべて必須値`???`で、`final.yaml`が運用の値を持つ。train 2006〜2024年・valid 2025年・
  variant`all_columns`（市場の単勝オッズ列を含む44列。評価の同名のvariantと同じ）で、LightGBMの引数などは評価の
  `measure.yaml`と同じである。ADR-038の元の36列の最終モデルの入力は、現在の`without_added_columns`と同じである。
- 成果物は`model.txt`と`manifest.json`の2ファイルで、stdoutの要約のmanifestのSHA-256で識別する。読込は、hash・形式・列・
  反復数・温度・ラベルの境界・LightGBMのversionを検証する。LightGBMを更新したら、モデルを学習し直す。
- 書込みと読込は、学習で欠損のあった列のすべての分岐が、欠損の枝を持つことを確かめ、なければ拒否する。LightGBMは欠損の扱いを
  ビンを作る標本（`bin_construct_sample_cnt`、既定20万行）から決めるためである。拒否されたら、`final.yaml`と評価の
  `measure.yaml`の両方に同じ`bin_construct_sample_cnt`（学習の行数以上）を入れ、評価・バックテスト・推定器を計測し直してから
  学習し直す（[ADR-038](docs/decisions/ADR-038-train-and-persist-the-final-top3-pl-model.md) Amendment 1）。元の36列のモデルでは、この拒否は事実上起きなかった。
  既定の`all_columns`（44列）でも、試行の学習（2006〜2025年）は書込みと読戻しの照合を通った。ただし、枠番・頭数・馬齢は
  学習で欠損がないため、当日にこれらが欠けたレースは予測できず保留になる（[計算済みの列の追加の試行](docs/experiments/pl-added-columns.md)）。
- 予測は、ラベルなしの行列と列名から行う。学習で欠損のなかった列（市場の単勝オッズ列など）に欠損があれば、呼出し全体を拒否する（欠けたレースを除くか保留にするのは呼出し側）。
  予測の特徴量は、モデルと同じ学習用datamartから作られ、freezeがモデルのラベルの境界より後でなければならない。
- PLのモデルはMLflowで管理しない（ADR-027に対する例外）。結果は[最終モデルの学習](docs/experiments/pl-final-model.md)を参照する。

## 当日の重賞のPL確率を公開する

`model predict-pl-live`は、[当日の運用手順](docs/race-day-operation.md)に従って朝に1回起動し、`datamart build-reference-prediction-live`の出力を監視する。JRA平地重賞
（`jra_flat_graded_stakes_v1`）の各レースについて、特徴量が公開されるたびに、保存したPLモデルの確率を計算して公開する
（[ADR-039](docs/decisions/ADR-039-publish-race-day-pl-probabilities-for-graded-races.md)）。

```powershell
uv run python src/main.py model predict-pl-live `
  --features-root output/race-day-20261115 `
  --pl-model <PLモデル> `
  --pl-model-manifest-sha256 <manifestのSHA-256> `
  --date 2026-11-15 --processed-root data/processed `
  --snapshot-id <CURRENTのID> `
  --output output/pl-race-day-20261115
```

- `--features-root`は特徴量の常駐CLIの`--output`、`--pl-model-manifest-sha256`は`model train-pl`の要約のSHA-256である。
  特徴量の常駐CLIと同じ完全snapshot（`--snapshot-id`、省略時はCURRENT）を使う。
- 起動時に、固定snapshotの対象日の出馬表から、重賞・予定・馬番の対応を決める（特徴量の構築と同じ正規化）。重賞でないレースは
  `out_of_scope`の行だけを出す。
- freezeの早い順に、`--poll-interval-seconds`（既定2秒）ごとに`<features-root>/<race_id>/`を見る（その時点で`--features-root`が
  なければ、stderrへ警告を1回出す）。公開されていれば読んで検査し、
  `<output>/<race_id>/prediction.json`（`pl_race_prediction` format_version 1）を公開する。中身は、馬番の昇順の馬ごとのスコア・
  勝率・2着以内・3着以内と、馬単・馬連・ワイド・3連複・3連単の全組合せの確率、モデル・特徴量・snapshotの識別である。
  確率はPLのモデルそのままで、2・3着の偏り（#49）とオッズ変動は補正しない。単勝・複勝の期待値と0円の購入案は、`model propose-bets-live`が付ける（ADR-045）。
- 発売締切（発走2分前）より後になっても特徴量が公開されない重賞は、`features_not_published`で保留する。発売締切の後に初めて
  見つかった特徴量は計算して公開し、`after_sales_close: true`を記録する。
- 予測できない重賞は、出力を作らずに保留する。主な`reason`は次のとおりである。
  - `features_invalid`（特徴量の読込が拒否した）・`snapshot_mismatch`（特徴量のsnapshotが監視の固定と異なる）
  - 特徴量の`held_races.json`にあるレースは、その`stage`と`reason`
  - `schedule_mismatch`（特徴量の予定がsnapshotと異なる）・`horse_mapping_mismatch`・`horse_set_mismatch`・`unsupported_field_size`・
    `features_rejected`（学習で欠損のなかった列の欠損など）・`model_features_mismatch`・`freeze_before_model_boundary`
  - `schedule_ambiguous`（`stage`は`card`）: 同じレースのRAの行で`GradeCD`か`TrackCD`が食い違い、そのどれかが重賞に当たる
  - 出馬表の段階の保留は、特徴量の構築と同じ`stage`（`target_pre_freeze`）。`reason`もふつうは構築と同じだが、出走馬の行の
    不備（馬番・`horse_id`の重複など）は、構築では市場の検査の後に判定されるので、市場の理由と異なることがある
- stdoutには、レースごとに1行のJSON（`race_id`・`status`（`predicted`/`held`/`out_of_scope`）・`stage`・`reason`・`detail`・`output`・
  `after_sales_close`・`win`）を出す。stderrには最後に要約を出す。
- 前日夜のsnapshotの後の発走時刻の変更は検出しない。予測と`after_sales_close`は変更前の予定による（繰下げなら変更後の発売締切より前に出る）。
  予測用の取得の前に繰上げが分かったレースは、特徴量が`race_day_fetch_held: start_moved_earlier`で保留されるため、
  `features_not_published`で保留する。購入案は、そのレースを`prediction_not_published`で保留する（ADR-049）。
- モデル・snapshot（対象日のレースがない場合を含む）・最も早いfreezeとモデルのラベルの境界の検査に失敗すると、`--output`を作らずに終了コード1で終わる。
  監視中の致命的な失敗は1、Ctrl+Cは130で、公開済みのレースは残る。再起動では新しい`--output`を指定する。

## 締切時点のオッズを確定オッズへ補正して評価する

`model evaluate-final-odds`は、固定snapshotのfreeze（発走5分前）の時点の単勝・複勝・馬連のオッズから、その組合せが的中したときの
確定オッズ（払戻÷100）を券種ごとの帯の倍率で予測し、年単位の拡大型fold（train 2004〜Y−1・test Y）で評価する
（[ADR-042](docs/decisions/ADR-042-correct-closing-odds-to-hit-conditional-final-odds.md)）。この評価の経路は補正の成果物を保存せず、
`report.json`だけを新しいディレクトリへ公開する（当日用の成果物は`model fit-betting-estimator`）。

```powershell
uv run python src/main.py model evaluate-final-odds --config-name measure --override processed_root=data/processed --output output/final-odds-evaluation-2016-2025
```

- `configs/final_odds_evaluation/evaluate.yaml`はすべて必須値`???`で、`measure.yaml`が計測の前に固定した値（帯、分位点、
  `min_hits`、縮小の強さ、bootstrap）を持つ。`snapshot_id: null`はCURRENTを一度だけ固定し、使ったIDを`report.json`に記録する。
- 進捗は表と年ごとにstderrへ、公開後の要約1行（券種ごとの採否を含む）はstdoutへ出る。失敗（Ctrl+Cを含む）では出力もstagingも残らない。
- 採否は、重賞の全test年で`payout_ratio`と`mean_payout_ratio`の95%区間がともに1を含むかで決める（計測の前に固定）。
  手順・出力・結果は[確定オッズへの補正](docs/experiments/final-odds-correction.md)を参照する。

## 期待値による単勝・複勝の購入方策を過去の重賞で評価する

`model backtest-betting`は、PLの評価（`model evaluate-pl`）のtest年ごとの確率と、同じ固定snapshotのfreeze（発走5分前）の
単勝・複勝のオッズから、計測の前に固定した方策で平地重賞の単勝・複勝を仮想購入し、確定の払戻で精算して暦年ごとに報告する
（[ADR-043](docs/decisions/ADR-043-fix-an-expected-value-win-and-place-policy-and-backtest-graded-races.md)）。複勝のオッズはADR-042の補正を当てる。このコマンドは購入を実行しない。
確率とオッズの推定は、PLのまま・PLと市場の合成と、`place_mid`の補正・幅の帯ごとの補正の4通りを年ごとに評価し、test年ごとに
その年より前の重賞の定額の回収率で方法を選ぶ（[ADR-044](docs/decisions/ADR-044-select-a-selection-bias-estimate-each-year-from-earlier-graded-flat-results.md)）。金額配分は
省略時は独立ケリーで、`--override +sizing=joint`を指定すると同じレースの候補を同時ケリーで配分する（[ADR-053](docs/decisions/ADR-053-add-joint-kelly-sizing-to-betting-backtests.md)）。
`model fit-betting-estimator`は`joint`のreportを拒否し、当日の購入案は独立ケリーのままとする。
`joint`では、PLの評価で選んだvariantの`score_mode`が`shared`、`temperature_mode`が`single`でなければ、予測表を読む前に拒否する
（[ADR-053](docs/decisions/ADR-053-add-joint-kelly-sizing-to-betting-backtests.md) Amendment 1）。独立ケリーは、どの方式の予測も受け付ける。

```powershell
uv run python src/main.py model backtest-betting --config-name measure --override processed_root=data/processed --override pl_evaluation_path=<PLの評価の出力> --override pl_predictions_sha256=<SHA-256> --override pl_report_sha256=<SHA-256> --output output/ev-betting-backtest-2016-2025
```

- `configs/betting_backtest/evaluate.yaml`はすべて必須値`???`で、`measure.yaml`が計測の前に固定した方策（期待受取倍率1.10以上、
  1/4ケリー、基準資金・年間の枠10万円、1レース5,000円、100円単位）、ADR-042の複勝の補正の値、ADR-044の推定の値
  （合成の最少レース数1,000・許容1e-10・最大100回、幅の帯`[1.0, 1.5, 2.0, 3.0, 5.0]`）を持つ。PLの評価のvariantは
  `all_columns`（44列。最終学習のvariantと同じ）である。ADR-043が`all_columns`として計測した元の36列の入力は、現在の
  `without_added_columns`と同じ列・同じ順である（ADR-051）。
- PLの評価の`report.json`・`predictions.parquet`はSHA-256で固定し、reportが記録する重賞の出典のsnapshotとdatamartを使う。
- `report.json`（format_version 2。年ごとに選んだ方法、各方法の定額・方策の結果を含む）・`bets.parquet`（買い目ごと）・
  `races.parquet`（購入レースごとの資金推移）だけを新しいディレクトリへ公開する。2つの表は選んだ方法の経路で、`method`列を持つ。
  進捗はstderrへ、要約1行はstdoutへ出る。失敗（Ctrl+Cを含む）では出力もstagingも残らない。
- 収支は手数料を含まない。PLの予測がない重賞は購入せず、件数と理由を数える。手順・結果は
  [期待値による購入方策のバックテスト](docs/experiments/ev-betting-backtest.md)を参照する。

## 当日の購入案の推定器を年ごとに保存する

`model fit-betting-estimator`は、`model backtest-betting`の出力から、最後のtest年の翌年（2016〜2025年の計測なら2026年）に使う
推定器を成果物として保存する（[ADR-045](docs/decisions/ADR-045-save-the-betting-estimator-yearly-and-attach-zero-yen-proposals-on-race-day.md)）。
複勝の補正（`place_mid`と幅の帯ごと）は最後のtest年までの全レースの的中で、PLと市場の合成はPLの評価の全test年の予測で当てはめ、
推定の方法はADR-044の規則（前の年の重賞の定額の回収率）をその年へ延長して選ぶ。値はすべてバックテストのreportから取る。
年1回の作り直しと切替の手順は[年次の再学習手順](docs/retraining-operation.md)を参照する。

```powershell
uv run python src/main.py model fit-betting-estimator `
  --backtest output/ev-betting-backtest-2016-2025-r5 --backtest-report-sha256 <report.jsonのSHA-256> `
  --pl-evaluation output/pl-evaluation-2016-2025-r2 --processed-root data/processed `
  --output output/ev-betting-estimator-2026-r2
```

- 成果物は`manifest.json`だけで、stdoutの要約のmanifestのSHA-256で識別する。読込は、形式・帯・年の順序・方策と、記録した
  選択から計算し直した方法との一致を検証する。stagingの成果物を読み直し、全的中の推定値が当てはめと一致してから公開する。
- reportの`config`の検査・PLの評価の2ファイルとsnapshotの3表のhashの照合に失敗すると、何も読まずに・何も残さずに終了コード1で終わる。
  実データでは約3〜3.5分かかる。年が変わったら、その年のバックテストから作り直す。

## 評価とバックテストの結果をMLflowに記録する

`model track-report`は、公開済みの`model evaluate-pl`または`model backtest-betting`の出力ディレクトリの`report.json`を読み、
ローカルのMLflowにrunとして記録する（[ADR-050](docs/decisions/ADR-050-record-evaluation-and-backtest-reports-in-mlflow.md)）。
設定・datamart・variantの違いによる結果を、MLflowのUIで並べて比べるために使う。出力ディレクトリが正本で、MLflowは派生の索引である。
年1回の作り直しでは、[年次の再学習手順](docs/retraining-operation.md)の手順7で、その年の評価とバックテストを記録する。

```powershell
uv run python src/main.py model track-report --report-dir output/pl-evaluation-2016-2025-r2
uv run python src/main.py model track-report --report-dir output/ev-betting-backtest-2016-2025-r5
uv run mlflow ui --backend-store-uri sqlite:///output/mlflow/mlflow.db
```

- 対象は`pl_probability_evaluation` v1と`ev_betting_backtest` v2だけで、ほかの形式・版は何も記録せずに終了コード1で拒否する。
  v1のPLの評価でも、重賞の集合（`race_subsets`）を持たない初期の出力（`pl-evaluation-2016-2025`・`-final`・`-pilot`）は拒否する。
  出力ディレクトリにMLflowのキーにできない名前のファイル（`:`や`(`を含むものなど）があるときも、記録の前に拒否する。
  実験はそれぞれ`pl-evaluation`・`betting-backtest`である。
- PLの評価は親runとvariantごとの子runになり、子runに市場との比較（pooled・重賞）、段階別NLL、test年をstepとしたfoldごとの値が入る。
  バックテストは1つのrunで、全test年・共通の年・年ごと・方法ごとの回収率などが入る。tag `pl_report_sha256`で元のPLの評価のrun
  （tag `report_sha256`）をたどれる。
- 同じreportをもう一度記録すると、何もせずに`already recorded`を出す。途中で失敗したrunは`FAILED`になり（終了コード1、Ctrl+Cは130）、
  記録し直せる。
- 既定の保存先は`output/mlflow/mlflow.db`と`output/mlflow/artifacts`で、`--database`・`--artifact-root`で変えられる（cwdの`output/`の下で、`--report-dir`と重ならないパスに限る）。
  `--report-dir`のファイルは変えず、Parquetは複製しない。runのtagには出力ディレクトリの絶対パスが入るので、MLflowの内容は外へ共有しない。

## 実購入額を台帳に記録する

`model record-purchases`は、人が実際に買った馬券を、提案額と区別して台帳（`purchase_ledger`、ASCIIのJSON Lines）へ追記する
（[ADR-046](docs/decisions/ADR-046-record-actual-purchases-and-cap-proposals-by-them.md)）。実行のたびに最後に確認の行
（「この時刻までの購入はすべて台帳にある」）を足し、`--bet`なしの実行は確認の行だけを足す。台帳は個人の購入履歴なので、
git対象外の`data/`の下かリポジトリの外に置く。

```powershell
uv run python src/main.py model record-purchases --ledger data/purchases/ledger.jsonl --create
uv run python src/main.py model record-purchases --ledger data/purchases/ledger.jsonl `
  --bet 2026111505050811:place:07:1000 --bet 2026111505050811:trifecta:07-03-12:300
```

- `--bet`は`<race_id>:<bet_type>:<selection>:<stake_yen>`である。`race_id`は開催年月日（8桁）・競馬場コード（`01`〜`10`）・回次・日次・
  レース番号（`01`〜`12`）の16桁で、購入案・予測の`race_id`と同じである。
- `bet_type`は`win`（単勝）・`place`（複勝）・`bracket_quinella`（枠連）・`quinella`（馬連）・`quinella_place`（ワイド）・`exacta`（馬単）・
  `trio`（3連複）・`trifecta`（3連単）。`selection`は2桁の馬番（`01`〜`18`、枠連は枠番`01`〜`08`）を`-`でつなぎ、馬連・ワイド・3連複は
  昇順、枠連は同枠を含む昇順、馬単・3連単は着順の順に書く。`stake_yen`は100円単位の額面である。
- 重賞以外のレースやシステムが提案していないレースの購入も、年間100,000円の枠に数えるため記録する。払戻・返還は記録しない。
- 台帳は`--create`のときだけ作る。年の途中で作る場合は、その年に既に買った馬券もすべて`--create`と同時に`--bet`で記録する
  （作るときの確認は「それまでの購入はすべて台帳にある」という宣言になる）。台帳は年をまたいで1つでよい（年は`race_id`の開催日で数える）。
- 台帳を書くのは同時に1つのコマンドだけである。台帳の横の`<台帳>.lock`を使い、ほかの`record-purchases`や`purchase run`の実行中は、何も書かずに終了コード1で終わる。既存の台帳は、読んだ内容のまま変わって
  いないときだけ原子的に置き換える。不正な台帳・入力、
  シンボリックリンク、時計の巻戻りでは何も書かずに終了コード1で終わる（Ctrl+Cは130）。
- 誤記は台帳を手で直す。各行は`{"bet_type": "place", "kind": "purchase", …}`のように、キーを辞書順に並べ、区切りを`, `と`: `
  （後に空白1つ）とした1行のJSONで、それ以外の空白を入れない。数値は`1000`のように既定の形（`1e3`・`1000.0`は不可）、文字列は
  ASCIIでエスケープしない。改行はLFだけで最後の行も改行で終わり、BOMを付けない。1行目の見出しは変えず、`recorded_at`は行の順に
  減らない。正確な規則はADR-046の決定1である。値だけを書き換えるか行を消し、JSONの整形機能を使わない。
  直した後に`--bet`なしで実行すると、台帳を検査して確認を足す（書式が違えば何も書かずに行番号と規則を出す）。
- stdoutには1行のJSON（`appended`・`confirmed_at`・`ledger_sha256`・`races`（今回のレースの累計）・`years`（年の累計））を出す。
  レースの累計が5,000円、年の累計が100,000円を超えると、stderrに`warning:`を出す（記録はする）。

## 指定した買い目を即PATで購入する

`purchase run`は、指定した1レースの買い目を、即PATのPC版の投票サイトへChromeで入力する
（[ADR-065](docs/decisions/ADR-065-buy-decided-bets-on-soku-pat-from-this-pc.md)）。`auto`では送信まで自動で行い、途中で人に確かめない。初期値は無効である。
準備と当日の手順、結果が不明なときの対応は、[当日の運用手順](docs/race-day-operation.md)の「即PATでの購入」に従う。

```powershell
uv run python src/main.py purchase register-credentials
uv run python src/main.py purchase check-credentials
uv run python src/main.py purchase run --mode dry-run --ledger <台帳の絶対パス> `
  --race <race_id> --sales-close 15:38 --bet win:03:100 --bet quinella:03-07:200
uv run python src/main.py purchase enable
uv run python src/main.py purchase run --mode auto --ledger <台帳の絶対パス> `
  --race <race_id> --sales-close 15:38 --bet win:03:100 --bet quinella:03-07:200
uv run python src/main.py purchase resolve --ledger <台帳の絶対パス> --race <race_id> --outcome accepted
uv run python src/main.py purchase stop
```

- `--bet`は`<bet_type>:<selection>:<stake_yen>`で、書き方は台帳と同じである。`win`・`quinella`・`quinella_place`・`trio`だけを受け付ける。
  `--sales-close`は、そのレースの発売締切（JST）である。
- `--mode dry-run`は、リストに入れて照合し、送らずに消す。`--mode auto`は、そのまま購入する。`dry-run`には`purchase enable`は要らない。`--show-window`を付けると、ブラウザーの画面を表示する。
- 有効、停止の印なし、不明のレースなし、当日の台帳の確認、締切、1レース5,000円・1日1,000円・暦年100,000円の上限を、サイトを開く前、送信の記録を作る直前、最後のボタンの直前に確かめる。
  1つでも満たさなければ、減額せずに見送る。1日の上限と締切の余裕は`configs/purchase.toml`で決める。
- 終了コードは、0が試験の完了か台帳への記録まで済んだ購入、1が買っていないこと、3が人の対応が要ることを示す。送る前のCtrl+Cは130である。3のときは、買い直さない。
- Claude Codeの端末（環境変数`CLAUDECODE`がある端末。エディターの中の端末も含む）では、`stop`と`disable`のほかは、本物のサイトに対して動かない。`.claude/settings.json`でも拒否する。自分のPowerShellで実行する。
- 結果まで進んだ実行では、stdoutに1行のJSON（`outcome`・`reason`・`recorded`・`notice_shown`・`seconds`など）を出す。条件による見送り、サイトの失敗、Ctrl+Cでは出ないので、終了コードで判断する。番号・残高・受付番号は、出力にもファイルにも出さない（`--show-window`で開いた画面には、残高と受付番号が出る）。
- `enable`・`disable`・`stop`・`resume`の状態と、送ったレースの記録は、`~/.keiba-ai/purchase/`にPCに1つ置く。別のcheckoutからでも同じレースを二度買わない。

## 当日の重賞に0円の購入案を付ける

`model propose-bets-live`は、[当日の運用手順](docs/race-day-operation.md)に従って`model predict-pl-live`の後に起動し、その出力を監視する。
重賞の予測が公開されるたびに、freezeの単勝・複勝のオッズと推定器から期待受取倍率`R = P × Ô`を計算し、ADR-043の方策
（`R ≥ 1.10`・1/4ケリー・1レース5,000円）の参考額を付けて公開する（[ADR-045](docs/decisions/ADR-045-save-the-betting-estimator-yearly-and-attach-zero-yen-proposals-on-race-day.md)）。
参考額の上限は、台帳の実購入額を差し引いたレース内・暦年の残りの枠である（[ADR-046](docs/decisions/ADR-046-record-actual-purchases-and-cap-proposals-by-them.md)）。
**提示する購入額は常に0円である**。バックテストは損失を示しており、参考額を購入の根拠にしない。

```powershell
uv run python src/main.py model propose-bets-live `
  --predictions-root output/pl-race-day-20261115 --features-root output/race-day-20261115 `
  --estimator <推定器> --estimator-manifest-sha256 <manifestのSHA-256> `
  --pl-model <PLモデル> --pl-model-manifest-sha256 <manifestのSHA-256> `
  --date 2026-11-15 --processed-root data/processed --snapshot-id <CURRENTのID> `
  --output output/ev-proposal-20261115 --ledger data/purchases/ledger.jsonl
```

- `--predictions-root`は`predict-pl-live`の`--output`で、`--features-root`・`--pl-model`・`--snapshot-id`は`predict-pl-live`と同じ値を渡す。
  推定器の`target_year`が`--date`の年と違えば、`--output`を作らずに終了コード1で終わる。推定器を計測したPLの評価のvariant
  （`sources.pl_evaluation.variant`）とPLモデルのvariant（`features.variant`）の名前が違う場合も同じである（ADR-051）。`--ledger`の台帳がない・不正・シンボリック
  リンク・他の入出力の中にある場合も同じである。
- 各重賞は、台帳の最新の確認が、そのレースより前に発走する当日の重賞の発売締切以後（最初の重賞は当日0時（JST）以後）になるまで
  待つ。発売締切までに届かなければ`ledger_unconfirmed`、台帳が読めない・不正なら`ledger_unavailable`・`ledger_invalid`で保留する。
- `<output>/<race_id>/proposal.json`（`ev_race_proposal` format_version 2）には、馬ごとの確率・単勝と複勝のfreezeのオッズ・`Ô`・`R`、
  `R ≥ 1.10`の買い目の要求額と残りの枠で縮小した参考額（`reference_stake_yen`）、`stake_yen`（常に0）、推定器・予測・取得の識別と
  発表の古さ（`publication_age_seconds`）、台帳の識別（`ledger`）とレース・年の使用額と残り（`budget`）を記録する。`decision.outcome`は
  `reference_bets`・`no_eligible_bet`・`budget_exhausted`（残りの枠で参考額がすべて0円）のいずれかである。
- 発売締切までに予測が公開されない重賞は`prediction_not_published`で保留する（本当の理由は`predict-pl-live`のstdoutにある）。
  その他の保留の理由は`prediction_invalid`・`prediction_mismatch`・`features_invalid`・`market_source_unsupported`・
  `market_source_unavailable`・`market_source_mismatch`・`stale_publication`などのfreezeの気配の保留・`market_invalid`・
  `entrant_mismatch`・`market_odds_mismatch`・`blend_market_incomplete`・`blend_zero_probability`・`publish_failed`（公開の失敗）である。
- stdoutには、レースごとに1行のJSON（`race_id`・`status`（`proposed`/`held`/`out_of_scope`）・`stage`・`reason`・`detail`・`output`・
  `after_sales_close`・`bets`・`reference_stake_yen`・`race_remaining_yen`・`annual_remaining_yen`）を出す。終了コードと再起動の規則は
  `predict-pl-live`と同じである。
