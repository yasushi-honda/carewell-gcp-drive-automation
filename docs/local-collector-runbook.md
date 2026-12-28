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

### 初回の構築

1. 常時稼働機で `sudo bash setup_user.sh`(専用ユーザー、Python、ブラウザ)
2. SSH が利用者を限定している場合は、専用ユーザーを `AllowUsers` に足す
3. サービスアカウントを作り、ポータルの認証情報2件の参照、収集用 DB の読み書き、ログ送信、
   Scheduler の参照を付ける。鍵は専用ユーザーの `~/.config/carewell/sa.json`(0600)に置く
4. 各ジョブの保存先フォルダと提出記録シートを、そのサービスアカウントに編集者として共有する
5. コードを専用ユーザーの `~/app` に反映し、`sudo bash install_daemon.sh`

クラスや課題を追加したときは、4の共有も必要。

## 3. 通知

| 通知 | 意味 | まず見るもの |
|---|---|---|
| 収集(常時稼働機)の自動停止 | 自動停止、Scheduler の再開による中断、周回全体の異常終了(手動の停止は除く)。すぐ届き、続く間は6時間ごと | 下の「結果を見る」と「4. 自動停止と解除」 |
| 収集(常時稼働機)の失敗まとめ | 前回のまとめ以降の単発の失敗(メンテナンス画面や Scheduler の一時的な読み取り失敗を含む)と、手動の停止。08:00 JST 以降の最初の起動で1日1回。無ければ届かない | 件名の「未回復」が0でなければ、下の「結果を見る」。0でも下の注意を読む |
| 収集(常時稼働機)の生存記録なし | 90分以上記録がない | 電源、FileVault の解錠、ネットワーク、定期実行 |

通知をはじめから作るとき(生存の確認には、ログベースの指標が先に要る):

```bash
gcloud logging metrics create carewell_mini_alive_count --project=carewell-automation \
  --description="collector alive events" \
  --log-filter='logName="projects/carewell-automation/logs/carewell-mini-result" AND jsonPayload.event="alive"'
# 通知先は既存の収集エラー通知と同じものを使う(指定しないと誰にも届かない)
CH=$(gcloud monitoring policies list --project=carewell-automation \
  --filter="displayName='carewell-file-collector エラー検知'" --format='value(notificationChannels[0])')
for f in scripts/monitoring/mini-collector-*.json; do
  gcloud monitoring policies create --project=carewell-automation \
    --policy-from-file="$f" --notification-channels="$CH"
done
```

生存の通知は、一度でも記録が届いた後の途絶を検知する。

定義を直した既存の通知を更新するとき(ファイルの内容でポリシー全体が置き換わるため、通知先も指定する):

```bash
CH=$(gcloud monitoring policies list --project=carewell-automation \
  --filter="displayName='carewell-file-collector エラー検知'" --format='value(notificationChannels[0])')
# 対象の現在の表示名を指定する(下は旧「失敗・停止」から切り替える場合)
NAME=$(gcloud monitoring policies list --project=carewell-automation \
  --filter="displayName='carewell 収集(常時稼働機)の失敗・停止'" --format='value(name)')
# CH が空のまま実行すると通知先が外れるため、空なら止める
gcloud monitoring policies update "${NAME:?対象のポリシーがありません}" --project=carewell-automation \
  --policy-from-file=scripts/monitoring/mini-collector-halt-alert-policy.json \
  --set-notification-channels="${CH:?通知先が取得できません}"
```

旧「失敗・停止」から切り替える手順(上の作成ループは使わない。生存の通知が二重になる):

1. コードを常時稼働機に反映する(5章)
2. まとめの通知を、通知先を指定して作る(指定しないと誰にも届かない)

   ```bash
   CH=$(gcloud monitoring policies list --project=carewell-automation \
     --filter="displayName='carewell-file-collector エラー検知'" --format='value(notificationChannels[0])')
   gcloud monitoring policies create --project=carewell-automation \
     --policy-from-file=scripts/monitoring/mini-collector-digest-alert-policy.json \
     --notification-channels="${CH:?通知先が取得できません}"
   ```

3. 旧「収集(常時稼働機)の失敗・停止」を、`mini-collector-halt-alert-policy.json` で上の `update` により置き換える

失敗まとめの本文は、ジョブごとに失敗の理由を示す。

- 後で成功して「回復」になっても、`TIMEOUT` や提出記録シートへの追記の失敗は行が欠けたまま残りうる(4章の突合をする)
- `メンテナンス`・`中断` は、そのジョブより後ろが実行されていない。何周も続いても即時の通知は出ないので、回数が多い場合はポータルと Scheduler を確認する

失敗まとめは常時稼働機のコードが送る。コードの反映より先に通知を切り替えると、単発の失敗が届かない。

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

失敗が続くジョブが1件あっても、通知は1日1回のまとめだけになる。並びが続く3件が失敗すると全体が止まる
(ダウンロードできない提出が1件でもあるジョブは失敗になる)。

時間切れ(`TIMEOUT`)や、実行中の中断(定期実行の解除・再登録・再起動・403の停止)の後は突合する。
記録の後、提出記録シートへの追記の前に切れると、行が欠けたまま次回は登録済みとして省略される。提出記録シートの欠落は `scripts/fix_missing_sheet_records.py` を参照。

## 5. コードの更新

自動では届かない。管理元の端末(同じ LAN)から反映する。実行中の周回と混ざらないように、先に
`echo manual > ~/work/HALT` で止め、実行中のジョブが終わってから反映して `rm ~/work/HALT` する。
`requirements.txt` を変えた場合は `VIRTUAL_ENV=~/venv ~/.local/bin/uv pip install -r app/requirements.txt`。

```bash
git push -f <専用ユーザー>@<常時稼働機>:app main:refs/heads/collector-run
ssh <専用ユーザー>@<常時稼働機> 'cd app && git switch -C main collector-run'
```

## 6. 再起動・保守

- 突然の再起動(停電など)は、本体で FileVault を解錠するまで止まる
- ブラウザの入れ直し: 先に定期実行を外し、`~/browser` を削除して `setup_user.sh` を再実行し、登録し直す。
  `setup_user.sh` は専用ユーザーの `authorized_keys` を実行者のもので上書きする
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
