"""
ポータル(study.jp)の入口URLの固定。

背景: 2026-12-14 18:00のシステムメンテナンスで、ケアウェルは `/` を受講者向けの
`/rpv/` へ振り分けるようにし、管理者用の入口を `/?_admin` に分けた。収集コードが
`/` を開いたままだったため、ログイン欄(旧 `masterMain` 系)が見つからず、全クラスの
収集が180秒のタイムアウトで失敗した(Playwrightで管理者用URLの構造を実機確認)。
収集は管理者用の入口(クラス管理・レポート採点がある画面)でなければ動かない。
"""

import sys

sys.path.insert(0, "src")

from playwright_automation import CarewellSelectors  # noqa: E402


class TestPortalEntryUrl:
    def test_base_url_is_admin_entry(self):
        assert CarewellSelectors.BASE_URL == "https://jaccw-carewel.study.jp/?_admin"

    def test_base_url_is_not_learner_entry(self):
        # `/` や `/rpv/` は受講者向け。採点側の画面(クラス管理)が無く、収集できない
        assert "?_admin" in CarewellSelectors.BASE_URL
        assert "/rpv" not in CarewellSelectors.BASE_URL

    def test_login_selectors_match_admin_form(self):
        # 管理者用フォーム(form.aspx)は旧来の masterMain 系の名前のまま(2026-12-14実機確認)
        assert "masterMain$txtUserID" in CarewellSelectors.LOGIN_USER_ID
        assert "masterMain$txtPassword" in CarewellSelectors.LOGIN_PASSWORD
        assert "masterMain$btnSubmit" in CarewellSelectors.LOGIN_SUBMIT
