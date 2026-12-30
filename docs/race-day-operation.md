# 当日の運用手順

## 目的と範囲

開催日の各レースの参考特徴量とJRA平地重賞のPL確率、重賞の0円の購入案を、発走前に公開するための手順である（ADR-041、ADR-045、ADR-046）。実行順序は、前日の夜の`latest`、当日のrace-day-odds、特徴量の常駐CLI、予測の常駐CLI、購入案の常駐CLIとする。

race-day-oddsは、登録したタスクが自動で起動する（[ADR-059](decisions/ADR-059-run-race-day-captures-automatically-and-recover-from-stops.md)、「取得の自動化」の節）。特徴量・予測・購入案の常駐CLI、前日の夜の`latest`、購入の記録（`model record-purchases`）は自動化せず、人が別々の端末から順に起動する。購入案の提示額は常に0円で、参考額（`reference_stake_yen`）を購入の根拠にしない。freezeは発走5分前、提示期限は発売締切（発走2分前）である。発売締切の後に計算した予測は`after_sales_close: true`として記録されるが、購入の判断には使わない。

## 前提

特徴量の常駐CLIには、学習用datamartのパスと、その`manifest.json`のSHA-256を渡す。予測の常駐CLIには、保存済みPLモデルのパスと、その`manifest.json`のSHA-256を渡す。SHA-256は次のように確認する。CLIは小文字の16進だけを受け付け、`Get-FileHash`は大文字を出すので、`.Hash.ToLower()`で小文字にする。

```powershell
(Get-FileHash <学習用datamart>\manifest.json -Algorithm SHA256).Hash.ToLower()
(Get-FileHash <PLモデル>\manifest.json -Algorithm SHA256).Hash.ToLower()
(Get-FileHash <推定器>\manifest.json -Algorithm SHA256).Hash.ToLower()
```

学習用datamartのmanifestの値は`--reference-datamart-manifest-sha256`へ、PLモデルのmanifestの値は`--pl-model-manifest-sha256`へ渡す。購入案の常駐CLIには、その年の推定器（`model fit-betting-estimator`の出力）のパスと、その`manifest.json`のSHA-256（`--estimator-manifest-sha256`）も渡す。推定器は年に1回、開催日より前に作る（[年次の再学習手順](retraining-operation.md)、README「当日の購入案の推定器を年ごとに保存する」）。年の違う推定器では起動しない。推定器を計測したPLの評価のvariantとPLモデルのvariantの名前が違う組み合わせでも起動しない（[ADR-051](decisions/ADR-051-add-calculated-card-and-history-columns-as-the-default-inputs.md)）。購入案の常駐CLIには、実購入額の台帳（`model record-purchases`が書くJSON Lines）のパスも`--ledger`で渡す。台帳は個人の購入履歴なので、git対象外の`data/`の下（例: `data/purchases/ledger.jsonl`）かリポジトリの外に置く。特徴量と予測のCLIには、前日の夜に`latest`が公開して控えた同じsnapshotのIDを、それぞれ`--snapshot-id`で渡す。race-day-oddsは`--snapshot-id`を受け取らない。

## 取得の自動化

### 最初に1回だけ行う準備

運用に使うcheckoutで、人が行う。

1. DiscordのWebhookのURLだけを、`configs/jvlink.toml`の`webhook_url_file`のファイル（既定は`~/.keiba-ai/discord-webhook-url`）に書く。URLは送信の権限そのものなので、リポジトリ、ログ、チャットに書かない。
2. 通知が届くことを確かめる。

```powershell
uv run python src/main.py race-day test-notification
```

収支の通知（[ADR-066](decisions/ADR-066-send-the-profit-of-recorded-purchases-as-totals-to-discord.md)）のために、収支専用のチャンネルのWebhookも作り、URLを`[profit_report]`の`webhook_url_file`のファイル（既定は`~/.keiba-ai/discord-profit-webhook-url`）に書いて、届くことを確かめる。次の書き方なら、URLが画面にもコマンドの履歴にも残らない（PowerShell 7）。

```powershell
Set-Content -NoNewline -Encoding ascii "$HOME\.keiba-ai\discord-profit-webhook-url" (Read-Host 'Webhook URL' -MaskInput)
uv run python src/main.py race-day test-notification --profit
```

3. PCが自動でスリープしないようにする（`powercfg /change standby-timeout-ac 0`）。タスクは06:00にPCを起こすが、その後のスリープは防がない。
4. 管理者として起動したPowerShellで、サービスの回復設定を入れ、タスクを登録する。

```powershell
sc.exe failure JVLinkAgent reset= 86400 actions= restart/5000/restart/15000/restart/60000
pwsh -NoProfile -File scripts/race-day/register-task.ps1
```

`-PrintOnly`を付けると、登録せずに定義を表示する。登録の後に、checkoutの場所や`.venv`を変えたら登録し直す。

### 開催日の動き

- 毎日06:00から5分ごとに起動する。出馬表を更新し、今日のレースがあれば取得を始める。土日に今日のレースがなければ、そのことを通知する。開催のない日も、判定のために出馬表の更新は行う。
- 今日の出馬表があり、**前日17:00以後に開始した**`latest`が成功していれば、出馬表は更新しない。17:00より前に開始した`latest`は数えないので、朝の更新で発走時刻が変わると、前日夜のsnapshotと食い違うことがある。
- 開始・終了・停止・再開が通知される。**開催日の朝に開始の通知が来なければ異常である。** PCの電源、タスクの状態、ログを確かめる。
- PCが別の理由で再起動しても、サインインを待たずに残りから続ける。このセッションでJV-Linkが動くかは、開催のない日に確かめておく。動かなければ、`-LogonType Interactive`で登録し直す（この場合、再起動の後はサインインするまで止まる）。
- 最後のレースの後は、収支の通知が、収支のチャンネルへ届く（「収支の通知」の節）。
- 取得の間は、`latest`、`preprocess rebuild`、ほかの取得モード、手動のrace-day-oddsは始まらない。

| 通知 | 対応 |
| --- | --- |
| 停止 | サービス`JVLinkAgent`を確かめる。直らなければPCを再起動する。再起動の後は、数分で残りから再開する。特徴量・予測・購入案の常駐CLIは自動では戻らないので、「失敗時の対応」の手順で新しい`--output`を指定して起動し直す |
| 出馬表を更新できず、開催日か判定できない | 開催日なら、JV-Linkの設定画面が開くことを確かめる。5分ごとに再試行する |
| ほかの取得かParquetの出力が動いているか、historical-oddsの復旧が必要 | 動いている処理が終われば自動で始まる。何も動いていなければ、`--retrieve --mode=historical-odds --recover`で復旧する。このコマンドは、復旧の後も残りの過去のオッズの取得と完全なParquet出力を続け、その間は当日の取得が始まらない。`Starting complete Parquet rebuild`と表示されたら、Ctrl+Cで止めてよい（出力は開催の後にやり直す）。その前に止めると、もう一度復旧が要る |
| 土日なのに、出馬表に今日のレースがない | 開催日でなければ何もしない。開催日なら、出馬表の更新が失敗している。JV-Linkの設定画面が開くことを確かめて原因を直し、その日の状態のファイル（下の`<YYYYMMDD>.json`）を削除する。5分以内の次の起動が、更新と判定をやり直す |
| 前の取得の後始末ができない | JVLinkToSQLiteが動いたままなら終了させる |
| 取得の設定に誤りがある | ログの`race-day setup failed`の行を見て、`configs/jvlink.toml`とseedの設定ファイルを直す |
| 想定外のエラー | ログのtracebackを見る。`FileNotFoundError`なら、JVLinkToSQLiteとraw DBの場所を確かめる |

ログは`data/runtime/jvlink/race-day/logs/run-<YYYYMMDD>.log`、その日の状態は`data/runtime/jvlink/race-day/<YYYYMMDD>.json`にある。

### 止める・戻す

タスクを無効にしても、すでに動いている取得は止まらない。止めるだけでは、次の起動で再び始まる。管理者のPowerShellで、無効にしてから止め、何も残っていないこと（最後の行が何も出さないこと）を確かめる。

```powershell
Disable-ScheduledTask -TaskPath '\keiba-ai\' -TaskName race-day-run
Stop-ScheduledTask -TaskPath '\keiba-ai\' -TaskName race-day-run
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'main\.py race-day' -or $_.Name -eq 'JVLinkToSQLite.exe' }
```

プロセスが表示されたら、`Stop-Process -Id <ProcessId>`で終了させ、最後の行をもう一度実行する。

再び自動にするときは`Enable-ScheduledTask`を同じ引数で実行する。登録を消すときは、止めた後に`pwsh -NoProfile -File scripts/race-day/register-task.ps1 -Unregister`を実行する。消した後は、次の節からの手順でrace-day-oddsを手で起動する。運用のcheckoutを更新・切り戻しするときも、先にこの手順で止める。

## 前日の夜

当日の取得の終了の通知（手で起動した場合は、race-day-oddsの最後の要約）を確かめてから、翌日の開催日のために`latest`を実行する。その日に開催がなければ、この確認は不要である。当日の朝の更新を省くため、17:00より後に始める。収支の通知を使う場合は、最後のレースの発走から20分以上たってから始める。それより早いと、`latest`がJV-Linkを使い、最後のレースの速報の払戻を取れないことがある（夏は、最後のレースが18:20〜18:30の日がある）。収支の通知が届くのを待つ必要はない。取得が終わる前に実行すると、何も変えずに終了コード1で終わる。開始・終了時刻と、新しく公開されたCURRENTのIDを控える。

```powershell
$t0 = Get-Date; uv run python src/main.py --retrieve --mode=latest; $t1 = Get-Date; "$t0 -> $t1 ($(($t1 - $t0).TotalSeconds) s)"
Get-Content data/processed/CURRENT
```

台帳がまだなければ、開催日より前に作る（作るときの時刻が最初の確認になる）。台帳は年をまたいで1つでよい。年の途中で作る場合は、その年に既に買った馬券もすべて`--bet`で同時に記録する（記録しないと年間の残りの枠が実際より多くなる）。

```powershell
uv run python src/main.py model record-purchases --ledger data/purchases/ledger.jsonl --create
```

翌朝に`latest`や`preprocess rebuild`を実行しない。前日の夜に控えたCURRENTのIDを、当日の特徴量と予測のCLIで`--snapshot-id`に指定して固定して使う。race-day-oddsには指定しない。

## 当日の朝

最初の発走の30分前より前に、次を確認する。

```powershell
w32tm /query /status
w32tm /stripchart /computer:time.windows.com /samples:3 /dataonly
Get-Process JVLinkToSQLite -ErrorAction SilentlyContinue
Get-Content data/processed/CURRENT
```

時計のずれを控え、JVLinkToSQLiteが動いていないこと、CURRENTが前日の夜に控えたIDであることを確かめる。JV-Linkの設定画面が開くことも確認する。設定画面に表示されるサービスキーは記録しない。

## 起動

### 端末1: race-day-odds

自動化していれば、この端末は使わない。開始の通知を確かめて、端末2へ進む。手で起動する場合は、「止める・戻す」の手順でタスクを止めてから、最初の取得より前に次を実行する。起動が遅れると、それより前の取得は`skipped_late`になる。

```powershell
uv run python src/main.py --retrieve --mode=race-day-odds --date <開催日>
```

`setup failed`が出た場合は取得を続けず、stderrとstdoutの出力を控える。

race-day-oddsは、各時点の40秒前に`0B14`で発走時刻の変更を確認し、まだ行っていないオッズの取得を変更後の発走時刻へ
動かす（ADR-049）。予測用の取得と特徴量・予測・購入案は出馬表の予定のままである。繰上げが分かると、stderrに
`race-day-odds start moved earlier for race <race_id>: ...`が出る。予測用の取得の前なら、そのレースの特徴量・予測・購入案は
保留される。予測用の取得の後なら、公開済みの予測と購入案は取り消されないので、当日の発表で発走時刻を確かめてから購入を
判断する。確認の失敗はstderrに`race-day-odds TC check failed: ...`と出て、取得はそのまま続く。

### 端末2: 特徴量の常駐CLI

端末1を起動した後、時刻付きのログを残して起動する。`<CURRENTのID>`には前日の夜に控えた値を入れる。

```powershell
$env:PYTHONUNBUFFERED = "1"
uv run python src/main.py datamart build-reference-prediction-live `
  --reference-datamart <学習用datamart> `
  --reference-datamart-manifest-sha256 <manifestのSHA-256> `
  --date <開催日> --processed-root data/processed --snapshot-id <CURRENTのID> `
  --output <特徴量の出力先> 2>&1 |
  ForEach-Object { "{0:o} {1}" -f (Get-Date), $_ } | Tee-Object -Append -FilePath <特徴量のログ>
```

### 端末3: 予測の常駐CLI

端末2の準備が終わった後に起動する。特徴量の出力先と同じsnapshotのIDを指定する。

```powershell
$env:PYTHONUNBUFFERED = "1"
uv run python src/main.py model predict-pl-live `
  --features-root <特徴量の出力先> `
  --pl-model <PLモデル> `
  --pl-model-manifest-sha256 <manifestのSHA-256> `
  --date <開催日> --processed-root data/processed --snapshot-id <CURRENTのID> `
  --output <予測の出力先> 2>&1 |
  ForEach-Object { "{0:o} {1}" -f (Get-Date), $_ } | Tee-Object -Append -FilePath <予測のログ>
```

常駐CLIを同じ`--output`で起動し直すと直ちに失敗する。新しい`--output`（例えば末尾に`-r2`を付けたもの）を指定する。特徴量の常駐CLIに新しい`--output`を指定した場合は、予測と購入案の常駐CLIも新しい`--features-root`を指定して再起動する（予測の常駐CLIを新しい`--output`で再起動するため、購入案の常駐CLIは新しい`--predictions-root`も指定する）。`-Append`を付けると、それまでのログを残せる。

### 端末4: 購入案の常駐CLI

端末3を起動した後に起動する。`--features-root`・`--pl-model`・`--snapshot-id`には端末3と同じ値、`--predictions-root`には端末3の`--output`を指定する。

```powershell
$env:PYTHONUNBUFFERED = "1"
uv run python src/main.py model propose-bets-live `
  --predictions-root <予測の出力先> --features-root <特徴量の出力先> `
  --estimator <推定器> --estimator-manifest-sha256 <manifestのSHA-256> `
  --pl-model <PLモデル> --pl-model-manifest-sha256 <manifestのSHA-256> `
  --date <開催日> --processed-root data/processed --snapshot-id <CURRENTのID> `
  --output <購入案の出力先> --ledger data/purchases/ledger.jsonl 2>&1 |
  ForEach-Object { "{0:o} {1}" -f (Get-Date), $_ } | Tee-Object -Append -FilePath <購入案のログ>
```

予測の常駐CLIを新しい`--output`で再起動した場合は、購入案の常駐CLIも新しい`--predictions-root`と新しい`--output`で再起動する。
購入案のCLIの`prediction_not_published`の本当の理由（特徴量の保留など）は、同じ`race_id`の予測のログの行で確かめる。

### 購入の記録と確認

購入案の常駐CLIは、各重賞の台帳の最新の確認が「そのレースより前に発走する当日の重賞の発売締切」以後（最初の重賞は当日0時（JST）以後）になるまで待ち、発売締切までに確認されなければ`ledger_unconfirmed`で保留する。台帳が読めない・不正なら`ledger_unavailable`・`ledger_invalid`で保留する。参考額の上限は、5,000円からそのレースの実購入額、100,000円からその年（開催日の年）の実購入額を引いた残りの小さい方である。提示額は0円のままである。

- 当日の最初の重賞の前に（遅くともその発売締切までに）、まだ記録していない購入（当日の購入を含む）を記録する。なければ確認だけを足す（`--bet`なし）。
- 各重賞の発売締切の後、次の重賞の発売締切までに、その間に買った馬券をすべて記録する（買わなければ確認だけを足す）。重賞以外のレースやシステム外の購入も年間の枠に数えるため、同じく記録する。

```powershell
uv run python src/main.py model record-purchases --ledger data/purchases/ledger.jsonl `
  --bet <race_id>:place:07:1000 --bet <race_id>:win:07:500
uv run python src/main.py model record-purchases --ledger data/purchases/ledger.jsonl
```

`race_id`は開催年月日（8桁）・競馬場コード・回次・日次・レース番号（各2桁）の16桁である（購入案・予測のログの`race_id`と同じ）。券種と組合せの書き方はREADME「実購入額を台帳に記録する」に従う。誤記は台帳を手で直し、検査に通ることを確かめる（直した後に確認だけを足すと`record-purchases`が検査する）。台帳を書く`record-purchases`は同時に1つだけ実行する。手で直すときは値だけを書き換えるか行を消し、キーの順序と区切り（`, `と`: `）、数値の書き方（`1000`）、改行（LF）を変えない（正確な規則はADR-046の決定1）。JSONの整形機能を使うと、台帳が`ledger_invalid`になり、以後の重賞が保留される。

### 収支の通知

`race-day run`が、開催日の取得の後に、台帳に記録した購入の収支を、その日とその年の合計で送る（ADR-066）。購入していない開催日も「購入なし」と届く。

- **最終レースの発売締切の後に、`record-purchases`を1回実行する**（買っていなければ`--bet`なし）。払戻の速報がそろっていれば、5分以内に届く。
- 記録や払戻がそろわなければ、18:50以後に「未確認」や「未確定」と書いて届く。その後に記録するか払戻が届き、その日の収支が変われば、「更新」が届く。19:00より後に記録した分は、翌朝06:00からの起動で届く。翌日が開催日なら、その日の最後のレースの後に届く。
- 収支は手数料を含まない。未確定と精算できないレースは、件数と購入額だけを示し、収支に入れない。

| 届いた内容・状態 | 対応 |
| --- | --- |
| 台帳の記録が未確認 | 買った馬券を記録する。買っていなければ`--bet`なしで確認だけを足す（この場合、更新は届かない） |
| 未確定 | 待つ。確定の払戻は、開催の翌日以降の朝の更新で取り込まれ、更新が届く。土曜の分は、ふつう月曜の朝になる。その後も残るなら、台帳の`race_id`（競馬場・回次・日次・レース番号）の書き間違いを疑い、台帳を手で直して確認だけを足す |
| 精算できない | 特払い・不成立か、発売のない券種の誤記である。JRAの発表と台帳を見比べ、手で計算する |
| 台帳を読めない | `record-purchases`を`--bet`なしで実行し、表示された行を直す。直すと更新が届く |
| 開催日の19:00までに届かない | ログの`profit report:`の行を見る。`not accepted`はWebhook（`test-notification --profit`で確かめる）、`state not saved`・`state not read`は`profit.json`かディスクの空き、`failed`はその下のtraceback（raw DBが使用中、`[profit_report]`の誤りなど）、`skipped`は別の`race-day run`が原因である。直れば、次の起動が送る。`payouts not retrieved`は送らない原因ではない（18:50以後に「未確定」と書いて届く） |

収支の通知を止めるには、`configs/jvlink.toml`の`[profit_report]`を、見出しから最後の行まで消す。見出しだけを消すと、残った行が前のsectionの誤りになり、取得も始まらない。

届いた値を確かめるときは、同じ計算の結果を画面に出す（送信はしない）。

```powershell
uv run python src/main.py race-day report-profit --date <開催日>
```

夏の、最後のレースが18:20〜18:30の日は、18:50までの間に`record-purchases`を実行する。過ぎると「未確認」と書いて届く。

## 当日の流れと所要時間の目安

前日の夜に`latest`を完了してsnapshotのIDを控え、当日は次の順序で進める。

```text
前日の夜のlatest（台帳がなければ作る）
  -> 当日のrace-day-odds
  -> 特徴量の常駐CLI
  -> 予測の常駐CLI
  -> 購入案の常駐CLI
  -> 最初の重賞の前に（遅くとも発売締切までに）購入の記録または確認（record-purchases。未記録の購入がなければ--betなし）
  -> 各重賞の発売締切の後、次の重賞の発売締切までに購入の記録または確認
  -> 最終レースの発売締切の後に購入の記録または確認（収支の通知のため）
```

台帳の最新の確認が当日0時（JST）より前なら（前日に作った場合や、前の開催日に最後に確認した場合を含む）、当日の確認がないと最初の重賞から`ledger_unconfirmed`で保留される。詳細は「購入の記録と確認」に記す。

2026-11-14・15の計測では、予測用の取得は約1秒、特徴量の準備は64〜85秒、freezeの5〜6秒後に特徴量を公開した。重賞の予測は、2026-11-15にfreezeの約6秒後、発売締切の約174秒前に公開した。前日夜の`latest`は全体で約76分だった。詳細は[当日の運用の実測](experiments/race-day-operation.md)に記録する。

race-day-oddsの実行中は、`latest`、`preprocess rebuild`、ほかの取得モードを始めようとしても、何も変えずに終了コード1で終わる（ADR-059）。反対に、これらが動いている間は取得を始められないので、当日の朝までに終わらせる。`--mode=historical-odds --plan-only`も実行中は始まらない。先に始めた`--plan-only`は取得の開始を止めないが、読み終わるまで取得の記録を妨げるので、同じく当日の朝までに終わらせる。

## 終わり方

- race-day-oddsは、対象日の取得を終えると、最後に件数の要約をJSONで出す。`JVOpen`/`JVRTOpen`の`-211`・`-303`では途中で終了し、失敗があれば終了コード1、Ctrl+Cは130である。
- 特徴量の常駐CLIは、対象レースごとに`published`または`held`を決めると終了し、stderrに`targets`・`published`・`held`を含む要約を出す。
- 予測の常駐CLIは、重賞を`predicted`または`held`、重賞でないレースを`out_of_scope`として決めると終了し、stderrに`graded`・`predicted`・`held`・`out_of_scope`を含む要約を出す。
- 購入案の常駐CLIは、重賞を`proposed`または`held`、重賞でないレースを`out_of_scope`として決めると終了し、stderrに`graded`・`proposed`・`held`・`out_of_scope`を含む要約を出す。

予測の常駐CLIは、発売締切までに特徴量が公開されない重賞を`features_not_published`で保留する。発売締切後に特徴量が見つかった場合は予測を公開して`after_sales_close: true`を記録する。

## 失敗時の対応

- 自動化している場合、取得は自動で再開する。通知への対応は「取得の自動化」の節に従い、以下のうちrace-day-oddsを起動し直す手順は行わない。PCを再起動した後の常駐CLIの起動と、`features_not_published`の調べ方は、自動化していても同じである。
- race-day-oddsが途中で止まった場合は、`--recover`で`running`の取得を`interrupted`にしてから、`--date <開催日>`で再起動する。常駐CLIを再起動する場合は、新しい`--output`を指定し、後に続く常駐CLIの`--features-root`・`--predictions-root`を端末3・4の節のとおりに付け替える。
- `JVOpen`/`JVRTOpen`が`-211`や`-303`を返す場合: race-day-oddsはその取得を記録した後、残りの取得を実行せずに終了し、stderrに`race-day-odds stopped: <stop_reason>; see docs/race-day-operation.md`の1行を出してstdoutに要約のJSONを出す。終了コードは1であり、人がrace-day-oddsを止める必要はない。停止を検知した取得そのものは、`execution_timeout_seconds`の上限（30秒）まで待つことがある。2026-11-14・15の原因は、JV-Linkのサービス`JVLinkAgent`の異常終了だった。JV-Link側の不具合であり、JRA-VANも同じ事象を確認している。サービス停止後は`JVOpen -211`が返り、その後の取得で`-303`が続く。`Get-Service JVLinkAgent`が`Stopped`を示すことと、WindowsのApplicationログに`JVLinkAgent.exe`のApplication Errorがあることを確認する。JV-Linkを使うのはrace-day-oddsだけで、特徴量・予測・購入案の常駐CLIはJV-Linkを使わない。特徴量・予測・購入案の常駐CLIは動かしたままにする。管理者として起動したPowerShellで`Start-Service JVLinkAgent`を試す（実機の運用PCではまだ試していない）。JV-Linkの設定画面が開くことを確認し、開かない場合またはサービスが起動しない場合はPCを再起動する。PCを再起動しない場合は、race-day-oddsだけを`--date <開催日>`で起動し直す。PCを再起動した場合は、race-day-oddsと特徴量・予測・購入案の常駐CLIを起動し直す。常駐CLIは新しい`--output`を指定し、予測CLIと購入案CLIの`--features-root`には特徴量CLIの新しい出力先、購入案CLIの`--predictions-root`には予測CLIの新しい出力先を指定する。購入案CLIの`--ledger`は同じ台帳のパスのまま使う。race-day-oddsは`--date <開催日>`で起動すると、開始時に`running`の取得を復旧する。サービスキーは記録しない。エラーコード、最後の取得、停止・復旧の時刻を残す。
- `features_not_published`は、特徴量の計算が遅れた場合だけでなく、予測用の取得が`jvlink_error`などで失敗した場合や、繰上げで`held`になった場合（特徴量のログの`race_day_fetch_held: start_moved_earlier`）にも起きる。予測のログだけで判断せず、特徴量のログの保留理由（`race_day_fetch_failed: ...`など）と取得記録を照合する。

## 発走時刻の変更への追従を切り戻すとき

ADR-049の実装の前のコードへ戻すときは、取得記録の追加の列を削除してから戻す。古いコードは`ARCHIVE_CAPTURE_LOG`の列の並び
（24列）を厳密に検査するため、列が残っていると取得を拒否する。raw DBの複製を戻すと、その後の開催日の取得（発走の後には
取り直せない）を失うので戻さない。

1. 「止める・戻す」の手順で自動の取得を止め、race-day-odds、`latest`、historical-odds、`--mode=realtime`、`preprocess rebuild`が動いていないことを確かめる。
2. `uv run python -c "import sqlite3; print(sqlite3.sqlite_version)"`が3.35以上であることを確かめる。
3. `data/raw/race.db`を複製する。
4. 次を実行し、列の並びが24列に戻ったことと、行数が変わらないことを確かめる。

```powershell
uv run python -c "import sqlite3; c=sqlite3.connect('data/raw/race.db'); n=c.execute('SELECT COUNT(*) FROM ARCHIVE_CAPTURE_LOG').fetchone()[0]; c.execute('ALTER TABLE ARCHIVE_CAPTURE_LOG DROP COLUMN effective_start_at'); c.commit(); print(len(c.execute('PRAGMA table_info(ARCHIVE_CAPTURE_LOG)').fetchall()), n, c.execute('SELECT COUNT(*) FROM ARCHIVE_CAPTURE_LOG').fetchone()[0])"
```

5. 古いコードへ戻す。`ARCHIVE_TC_INFO`・`ARCHIVE_TC_CHECK_LOG`は古いコードが読まないので残してよい。

## 記録として残すもの

- 時計のずれ、前日の夜の`latest`の開始・終了時刻、公開したsnapshotのCURRENTのID。
- race-day-oddsの端末出力、各取得の記録（`ARCHIVE_CAPTURE_LOG`と`data/processed/realtime/<開催日のレースディレクトリ>/`）、失敗時の隔離先。
- 特徴量・予測・購入案の時刻付きログ（`<特徴量のログ>`、`<予測のログ>`、`<購入案のログ>`）、各CLIの最後の要約、公開・保留されたレースの出力。購入案の`publication_age_seconds`（古い発表、#78）。`record-purchases`の出力と、`ledger_*`の保留の有無。
- 予測用の取得の`HappyoTime`、`features_not_published`や`race_day_fetch_failed: jvlink_error`などの保留理由、`after_sales_close`の有無。
- [ADR-047](decisions/ADR-047-connect-wide-and-exacta-race-day-odds-to-expected-value-decisions.md)の評価のため、特徴量の常駐CLIの出力（全レースの参考特徴量）とrace-day-oddsの取得記録を消さずに残す。

取得記録やログにサービスキーを含めない。

## 自動化しないこと

前日の夜の`latest`、特徴量の常駐CLI、予測の常駐CLI、購入案の常駐CLIは、人が別々の端末から順に起動する。購入、購入の記録と確認、PCの再起動も人が行う。
