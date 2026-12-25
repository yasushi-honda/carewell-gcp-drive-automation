# 常時稼働機での課題ファイル収集(運用手順)

## 1. なぜここで動かすか

2026-12-25 14:15 JST から、提出元ポータルが Cloud Run からのアクセスを 403 で拒否した。
自宅回線の常時稼働機からは同じ収集コードでログインできたため、収集だけを移した。
拒否の理由は未確認。運営への確認は、この拒否より前に行ったもの(利用者の判断で再連絡はしない)。
ポータルが拒否したら**自動で停止する**。接続元や名乗りを変えて通すことはしない。

名簿同期と Dashboard は Cloud Run のまま。Cloud Scheduler の収集ジョブは PAUSED にする。

## 2. 構成

| 項目 | 内容 |
|---|---|
| 実行ユーザー | 管理者でない専用ユーザー(同じ機械の CI ランナーから鍵と提出ファイルを隔てる) |
| 起動 | LaunchDaemon `local.carewell.collector`、30分ごと。実行中は重ねて起動しない |
| 対象 | Scheduler の body を読む。クラスごとに実施しない課題は除く。PAUSED でなければ実行しない |
| 認証 | 専用サービスアカウントの鍵(ホーム内、0600) |
| ブラウザ | ホーム内の Chrome for Testing(自動更新されない)。headless、サンドボックス有効 |
| 記録 | Cloud Logging `carewell-mini-collector`(収集ログ)、`carewell-mini-result`(結果) |

1周は約1時間半(2026-12-25 の実測、同時実行1)。提出の反映は、最大で約2時間遅れる。

## 3. 通知

| 通知 | 意味 | まず見るもの |
|---|---|---|
| 収集(常時稼働機)の失敗・停止 | ジョブの失敗、または自動停止 | 下の「結果を見る」 |
| 収集(常時稼働機)の生存記録なし | 90分以上記録がない | 電源、FileVault の解錠、ネットワーク、定期実行 |

通知を作り直すとき(生存の確認には、ログベースの指標が先に要る):

```bash
gcloud logging metrics create carewell_mini_alive_count --project=carewell-automation \
  --description="collector alive events" \
  --log-filter='logName="projects/carewell-automation/logs/carewell-mini-result" AND jsonPayload.event="alive"'
# 続けて scripts/monitoring/mini-collector-*.json を `gcloud monitoring policies create` で作る
```

生存の通知は、一度でも記録が届いた後の途絶を検知する。

結果を見る(どこからでも可。氏名は含まない):

```bash
gcloud logging read 'logName="projects/carewell-automation/logs/carewell-mini-result" AND jsonPayload.event!="alive"' \
  --project=carewell-automation --limit=40 --format='value(timestamp,jsonPayload)'
```

保存先まで届いたかは `scripts/verify_task_rollout.py --class NN --task 課題X`。

## 4. 自動停止と解除

作業ディレクトリに `HALT` があると、何も実行しない。中身が理由。

| 理由 | 条件 | 解除の前に確認すること |
|---|---|---|
| `portal_forbidden` | ポータルが403 | ブラウザで管理画面が開けるか。拒否が続くなら解除しない |
| `consecutive_failures` | 失敗が連続3件 | 結果の `outcome`、ポータルの画面変更やメンテナンス |

解除: 専用ユーザーで `rm ~/work/HALT`。次の起動(最大30分後)から再開する。
急いで止めたいとき: `echo manual > ~/work/HALT`(実行中の1周は、ファイルを置いた後も終わりまで続く)。
すぐに止める場合は、管理者で `sudo bash install_daemon.sh --uninstall`。

時間切れ(`TIMEOUT`)の後は突合する。提出記録シートの欠落は `scripts/fix_missing_sheet_records.py` を参照。

## 5. コードの更新

自動では届かない。管理元の端末(同じ LAN)から反映する。

```bash
git push -f <専用ユーザー>@<常時稼働機>:app main:refs/heads/collector-run
ssh <専用ユーザー>@<常時稼働機> 'cd app && git switch -C main collector-run'
```

## 6. 再起動・保守

- 突然の再起動(停電など)は、本体で FileVault を解錠するまで止まる
- ブラウザの入れ直し: `~/browser` を削除して `setup_user.sh` を再実行する
- 鍵が漏れた可能性があるとき: GCP で鍵を削除し、定期実行を外す

## 7. 緊急時に別の端末で回す(未試験)

常時稼働機が壊れた場合だけ使う。ポータルの拒否やメンテナンスには効かない。

1. 常時稼働機が止まっていることを確認する(二重実行は同じファイルの重複保存になる)
2. 専用サービスアカウントの鍵を新しく発行し、`~/.config/carewell/sa.json` に置く
3. `CAREWELL_BROWSER_PATH` にインストール済みの Chrome を指定して
   `python scripts/local_collector/run_cycle.py --work-dir <一時ディレクトリ>` を実行する
4. 終わったら鍵を削除する(端末と GCP の両方)

受講者の提出ファイルが、その端末を一時的に通る。

## 8. Cloud Run へ戻す

1. 定期実行を外し、実行中のプロセスが無いことを確認する
2. Scheduler の収集ジョブを resume する(PAUSED でなくなると、常時稼働機は実行しない)
3. 戻さないと確定したら、鍵と専用サービスアカウントを削除する

止めるときは逆の順序で行う。Scheduler を pause した後、実行中のリクエストが終わる(最大50分)のを
待ってから、常時稼働機を動かす。
