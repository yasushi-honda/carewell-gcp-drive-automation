#!/bin/bash
# 収集の定期実行(LaunchDaemon)を登録する(macOS、root で実行)。
#
#   sudo bash install_daemon.sh              # 登録して、すぐに1周目を始める
#   sudo bash install_daemon.sh --uninstall  # 登録を外す
#
# 前提: setup_user.sh を実行済みで、鍵とコードが専用ユーザーのホームにあること。
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "sudo で実行してください" >&2; exit 1; }

USER_NAME=carewellcol
HOME_DIR=/Users/$USER_NAME
LABEL=local.carewell.collector
PLIST=/Library/LaunchDaemons/$LABEL.plist

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout system/$LABEL 2>/dev/null || true
  rm -f "$PLIST"
  echo "== 登録を外しました"
  exit 0
fi

as_user() { sudo -u "$USER_NAME" -H "$@"; }
as_user test -x "$HOME_DIR/venv/bin/python"
as_user test -f "$HOME_DIR/app/scripts/local_collector/run_cycle.py"
as_user test -f "$HOME_DIR/.config/carewell/sa.json"
as_user /bin/bash -c 'umask 077 && mkdir -p "$HOME/work" "$HOME/tmp"'

# 30分ごとに起動する。前の周回が終わっていなければ、launchd は重ねて起動しない
cat > "$PLIST" <<PLIST_END
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>UserName</key><string>$USER_NAME</string>
  <key>WorkingDirectory</key><string>$HOME_DIR/app</string>
  <key>ProgramArguments</key><array>
    <string>$HOME_DIR/venv/bin/python</string>
    <string>$HOME_DIR/app/scripts/local_collector/run_cycle.py</string>
    <string>--work-dir</string>
    <string>$HOME_DIR/work</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>HOME</key><string>$HOME_DIR</string>
    <key>TMPDIR</key><string>$HOME_DIR/tmp</string>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StartInterval</key><integer>1800</integer>
  <key>RunAtLoad</key><true/>
  <key>ExitTimeOut</key><integer>60</integer>
  <key>StandardOutPath</key><string>$HOME_DIR/work/daemon.log</string>
  <key>StandardErrorPath</key><string>$HOME_DIR/work/daemon.log</string>
</dict></plist>
PLIST_END
chmod 644 "$PLIST"
launchctl bootout system/$LABEL 2>/dev/null || true
launchctl bootstrap system "$PLIST"
sleep 20
echo "== 状態"
launchctl print system/$LABEL | grep -E '^\s+(state|pid|last exit code) =' || true
echo "== 直近の記録"
as_user tail -3 "$HOME_DIR/work/daemon.log" || true
