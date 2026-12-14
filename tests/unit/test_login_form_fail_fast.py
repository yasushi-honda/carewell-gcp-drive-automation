"""
ログイン欄が見つからないときの即時失敗(画面変更の早期検知)。

背景: 2026-12-14のメンテナンスでケアウェルが入口URLを分けた際、収集コードはログイン欄が
見つからないと「メインページで続行」して`fill`を180秒待ち、`TimeoutError`で失敗した。
文面からは「画面が変わった」ことが分からず、原因の特定が遅れた(インシデント #19)。
ログイン欄が(読み込み待ちの再試行をしても)見つからないときは、資格情報を入力せずに、
原因が分かる専用の例外で即座に失敗させる。
"""

import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, "src")

from playwright_automation import (  # noqa: E402
    CarewellSelectors,
    LoginFormNotFoundError,
    PlaywrightAutomationEngine,
)


def _make_engine(find_results):
    """_loginが使う外部依存を差し替えたエンジンを返す。

    find_results: _find_frame_with_selector の戻り値を順に返すリスト
    """
    engine = PlaywrightAutomationEngine(class_name="テスト", task_id="課題①")
    engine._get_credentials = MagicMock(return_value=("user-id", "pass-word"))
    engine._wait_for_navigation = MagicMock()
    engine._find_frame_with_selector = MagicMock(side_effect=find_results)

    page = MagicMock()
    page.url = CarewellSelectors.BASE_URL
    page.title.return_value = "ケアウェル"
    main_frame = MagicMock()
    main_frame.name = ""
    main_frame.url = CarewellSelectors.BASE_URL
    page.frames = [main_frame]
    context = MagicMock()
    context.new_page.return_value = page
    engine.browser = MagicMock()
    engine.browser.new_context.return_value = context
    return engine, page


class TestLoginFormFailFast:
    def test_raises_clear_error_when_form_missing_after_retry(self):
        engine, page = _make_engine([None, None])

        with pytest.raises(LoginFormNotFoundError) as exc:
            engine._login()

        # 原因が分かる文面(画面変更の疑い・URL)
        assert "画面変更" in str(exc.value)
        assert "jaccw-carewel.study.jp" in str(exc.value)
        assert "_admin" in str(exc.value)  # どの入口を開いたか(クエリのキー名)
        # 資格情報は文面に含めない
        assert "pass-word" not in str(exc.value)
        assert "user-id" not in str(exc.value)

    def test_does_not_type_credentials_when_form_missing(self):
        engine, page = _make_engine([None, None])

        with pytest.raises(LoginFormNotFoundError):
            engine._login()

        # メインページにfallbackして180秒待たない(fill/clickを呼ばない)
        page.fill.assert_not_called()
        page.click.assert_not_called()

    def test_retries_once_for_slow_frame_load(self):
        login_frame = MagicMock()
        engine, page = _make_engine([None, login_frame])

        engine._login()

        # 1回目に見つからなくても、読み込みを待った2回目で見つかれば通常どおりログインする
        assert engine._find_frame_with_selector.call_count == 2
        login_frame.fill.assert_any_call(CarewellSelectors.LOGIN_USER_ID, "user-id")
        login_frame.fill.assert_any_call(CarewellSelectors.LOGIN_PASSWORD, "pass-word")
        login_frame.click.assert_called_once_with(CarewellSelectors.LOGIN_SUBMIT)

    def test_normal_login_finds_form_first_time(self):
        login_frame = MagicMock()
        engine, page = _make_engine([login_frame])

        engine._login()

        # 通常は再試行せず、従来どおり1回の探索でログインする
        assert engine._find_frame_with_selector.call_count == 1
        login_frame.fill.assert_any_call(CarewellSelectors.LOGIN_USER_ID, "user-id")
        login_frame.click.assert_called_once_with(CarewellSelectors.LOGIN_SUBMIT)

    def test_error_message_does_not_leak_url_query_values(self):
        # URLにトークン等が付いていても、ログ・HTTP 500の応答に値を出さない(キー名だけ)
        engine, page = _make_engine([None, None])
        page.url = "https://jaccw-carewel.study.jp/rpv/?k=SECRET-TOKEN-123&_admin"
        frame = MagicMock()
        frame.name = "list"
        frame.url = "https://jaccw-carewel.study.jp/form.aspx?sid=SECRET-SID-456#frag"
        page.frames = [frame]

        with pytest.raises(LoginFormNotFoundError) as exc:
            engine._login()

        message = str(exc.value)
        assert "SECRET-TOKEN-123" not in message
        assert "SECRET-SID-456" not in message
        # 診断に要る情報(ホスト・パス・クエリのキー名)は残る
        assert "jaccw-carewel.study.jp/rpv/" in message
        assert "_admin" in message
        assert "form.aspx" in message

    def test_retry_wait_lets_playwright_process_frame_events(self):
        # time.sleepでは同期版Playwrightがフレーム追加のイベントを処理せず、待っている間に
        # 追加されたログイン用フレームを再探索で見落とす。page.wait_for_timeout で待つ
        login_frame = MagicMock()
        engine, page = _make_engine([None, login_frame])

        engine._login()

        page.wait_for_timeout.assert_called_once()

    def test_redact_url_drops_userinfo(self):
        from playwright_automation import _redact_url

        redacted = _redact_url("https://alice:s3cret@h.example:8443/p?token=XYZ")
        assert "alice" not in redacted
        assert "s3cret" not in redacted
        assert "XYZ" not in redacted
        assert redacted == "https://h.example:8443/p?<token>"
        # ポート指定なし・認証情報のみ
        assert _redact_url("http://bob:pw@h.example/") == "http://h.example/"

    def test_redact_url_handles_empty_and_invalid(self):
        from playwright_automation import _redact_url

        assert _redact_url("") == "(空のURL)"
        assert _redact_url(None) == "(空のURL)"
        assert _redact_url("http://[bad") == "(解析できないURL)"
        assert (
            _redact_url("https://h.example/p?a=1&b=2#x") == "https://h.example/p?<a,b>"
        )
        assert _redact_url("https://h.example/p") == "https://h.example/p"

    def test_title_failure_does_not_mask_login_error(self):
        # 遷移中などで page.title() が例外を出しても、本来のエラーに置き換わらない
        engine, page = _make_engine([None, None])
        page.title.side_effect = [
            "ケアウェル",  # goto直後のログ用
            RuntimeError("Execution context was destroyed"),  # エラー文面用
        ]

        with pytest.raises(LoginFormNotFoundError) as exc:
            engine._login()

        assert "画面変更" in str(exc.value)

    def test_error_is_plain_exception_subclass(self):
        # main.pyの最上位 `except Exception` でERRORログ+HTTP 500になる(アラートが鳴る)
        assert issubclass(LoginFormNotFoundError, Exception)
