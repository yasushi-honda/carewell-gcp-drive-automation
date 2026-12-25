#!/bin/bash
# 収集専用ユーザーの作成と、実行環境の構築・起動確認(macOS、root で実行)。
#
# - 非管理者ユーザー carewellcol を作る(ホーム 0700)
# - Python・依存ライブラリ・ブラウザを、すべてそのホームに置く
# - LaunchDaemon から一度だけブラウザを起動し、ログインページの表示を確認する(認証情報は使わない)
#
# 何度実行してもよい。認証情報・鍵は扱わない。
set -euo pipefail

[[ $EUID -eq 0 ]] || { echo "sudo で実行してください" >&2; exit 1; }

USER_NAME=carewellcol
HOME_DIR=/Users/$USER_NAME
SOURCE_USER=${SUDO_USER:?sudo 経由で実行してください}
SOURCE_KEYS="/Users/$SOURCE_USER/.ssh/authorized_keys"
REPO_URL=https://github.com/yasushi-honda/carewell-gcp-drive-automation.git
PROBE_LABEL=local.carewell.probe
PROBE_PLIST=/Library/LaunchDaemons/$PROBE_LABEL.plist

# 1. ユーザー(パスワードは乱数で設定し、記録しない。ログインは SSH 鍵だけ)
if ! id "$USER_NAME" >/dev/null 2>&1; then
  sysadminctl -addUser "$USER_NAME" -fullName "Carewell Collector" -shell /bin/zsh \
    -home "$HOME_DIR" -password "$(openssl rand -base64 30)"
  createhomedir -c -u "$USER_NAME" >/dev/null
fi
if dseditgroup -o checkmember -m "$USER_NAME" admin >/dev/null 2>&1; then
  echo "$USER_NAME が管理者になっています。中止します" >&2
  exit 1
fi
chown "$USER_NAME":staff "$HOME_DIR"
chmod 700 "$HOME_DIR"

# 2. SSH(実行者の authorized_keys を写す。内容を画面に出して確認できるようにする)
# ホーム内のファイルは専用ユーザーの権限で扱う(root がリンクをたどって別の場所を書き換えないように)
as_user() { sudo -u "$USER_NAME" -H "$@"; }
as_user /bin/bash -c 'umask 077 && mkdir -p "$HOME/.ssh" && cat > "$HOME/.ssh/authorized_keys"' \
  < "$SOURCE_KEYS"
echo "== 登録した公開鍵(末尾のコメント)"
as_user awk 'NF {print "  " $NF}' "$HOME_DIR/.ssh/authorized_keys"
if dscl . -read /Groups/com.apple.access_ssh >/dev/null 2>&1; then
  dseditgroup -o edit -a "$USER_NAME" -t user com.apple.access_ssh
fi

# 3. 実行環境(専用ユーザー権限で、ホーム内に作る)
sudo -u "$USER_NAME" -H /bin/bash <<EOF
set -euo pipefail
cd "$HOME_DIR"
export PATH="$HOME_DIR/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if [[ ! -x .local/bin/uv ]]; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$HOME_DIR/.local/bin" UV_NO_MODIFY_PATH=1 sh
fi
[[ -d app ]] || git clone -q "$REPO_URL" app
[[ -x venv/bin/python ]] || uv venv -q --python-preference only-managed --python 3.12 venv
VIRTUAL_ENV="$HOME_DIR/venv" uv pip install -q -r app/requirements.txt
# Playwright 同梱の Chromium は新しい macOS で起動しないため、Chrome for Testing を入れる
if [[ ! -d browser/chrome-mac-arm64 ]]; then
  url=\$(curl -fsS https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json |
    venv/bin/python -c 'import json,sys
downloads = json.load(sys.stdin)["channels"]["Stable"]["downloads"]["chrome"]
print(next(d["url"] for d in downloads if d["platform"] == "mac-arm64"))')
  case "\$url" in
    https://storage.googleapis.com/chrome-for-testing-public/*) ;;
    *) echo "想定外の取得元です" >&2; exit 1 ;;
  esac
  mkdir -p browser
  curl -fsS -o browser/cft.zip "\$url"
  ditto -x -k browser/cft.zip browser
  rm browser/cft.zip
fi
mkdir -p work/tmp
chmod 700 work work/tmp
cat > work/probe.py <<'PY'
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=True,
        chromium_sandbox=True,
        executable_path="$HOME_DIR/browser/chrome-mac-arm64/"
        "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    )
    page = browser.new_context().new_page()
    response = page.goto("https://jaccw-carewel.study.jp/?_admin", timeout=60000)
    page.wait_for_timeout(5000)
    found = any(
        f.locator('input[name="ctl00\$masterMain\$txtUserID"]').count() for f in page.frames
    )
    print(f"status={response.status} login_field={found} version={browser.version}")
    browser.close()
PY
EOF

# 4. LaunchDaemon から一度だけ起動する(SSH のセッションとは環境が違うため)
as_user rm -f "$HOME_DIR/work/probe.log"
cat > "$PROBE_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$PROBE_LABEL</string>
  <key>UserName</key><string>$USER_NAME</string>
  <key>ProgramArguments</key><array>
    <string>$HOME_DIR/venv/bin/python</string><string>$HOME_DIR/work/probe.py</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>HOME</key><string>$HOME_DIR</string>
    <key>TMPDIR</key><string>$HOME_DIR/work/tmp</string>
    <key>PATH</key><string>/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$HOME_DIR/work/probe.log</string>
  <key>StandardErrorPath</key><string>$HOME_DIR/work/probe.log</string>
</dict></plist>
EOF
chmod 644 "$PROBE_PLIST"
launchctl bootstrap system "$PROBE_PLIST"
for _ in $(seq 1 60); do
  as_user grep -qE 'status=|Error' "$HOME_DIR/work/probe.log" 2>/dev/null && break
  sleep 2
done
echo "== LaunchDaemon からの起動確認"
as_user tail -5 "$HOME_DIR/work/probe.log" 2>/dev/null || echo "(出力なし)"
PROBE_OK=0
if as_user grep -q 'status=200 login_field=True' "$HOME_DIR/work/probe.log" 2>/dev/null; then
  PROBE_OK=1
fi
launchctl bootout system/$PROBE_LABEL 2>/dev/null || true
rm -f "$PROBE_PLIST"

# 5. 分離の確認
if sudo -u "$SOURCE_USER" ls "$HOME_DIR" >/dev/null 2>&1; then
  echo "== 分離: 失敗($SOURCE_USER から $HOME_DIR が読めます)"
  exit 1
fi
echo "== 分離: OK($SOURCE_USER から $HOME_DIR は読めません)"
[[ $PROBE_OK -eq 1 ]] || { echo "== 起動確認: 失敗(上の出力を確認してください)"; exit 1; }
echo "== 起動確認: OK"
