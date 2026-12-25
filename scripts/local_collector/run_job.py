"""収集ジョブを1件だけ実行する(常時稼働機の子プロセス)。

Cloud Run と同じ `main.main()` を、Scheduler のジョブと同じ body で呼ぶ。
戻り値だけでは合否を決められない(抽出の例外も提出記録シートへの追記の失敗もHTTP 200で
返る)ため、同じプロセス内のログを check_collection_status の分類で判定する。

ログの本文は受講者の氏名を含むため、メモリと Cloud Logging にだけ置く。結果ファイルには
件数と状態しか書かない。
"""

import argparse
import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from scripts.check_collection_status import (  # noqa: E402
    OUTCOME_OK,
    OUTCOME_ZERO,
    parse_event,
    summarize,
)

LOG_NAME = "carewell-mini-collector"
LOG_FORMAT = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
# 停止の判断は、収集コードが出す固定の行だけで行う。ログにはファイル名など
# 受講者が決められる文字列も出るため、行の先頭(時刻・ロガー名・固定の文面)まで一致させる
_TIME = r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} - "
LOGIN_ERROR_RE = re.compile(
    _TIME + r"main - ERROR - Error during execution: ログイン欄が見つかりません"
)
PORTAL_403_RE = re.compile(
    _TIME
    + r"playwright_automation - WARNING - (\[[^\]]*\] )?Portal returned HTTP 403: "
)
FORBIDDEN_DETAILS = ("status=403 ", "title='403 Forbidden'")
MAINTENANCE_DETAIL = "title='メンテナンスページ'"
# 追記の1回ごとの失敗。再試行で成功することがあるので数えない
# (使い切った場合は sheets_retry と main の SHEETS_SYNC_FAILED が ERROR を出す)
RETRIED_ERROR_RE = re.compile(
    _TIME + r"sheets_service - ERROR - Error appending record to spreadsheet: "
)
# ログ送信自身のログ。送信用のハンドラに戻すと、送信失敗が次の送信を呼び続ける
TRANSPORT_LOGGERS = ("google.cloud.logging", "google.api_core", "urllib3")


def _not_transport(record: logging.LogRecord) -> bool:
    return not record.name.startswith(TRANSPORT_LOGGERS)


class _ForbiddenFlag(logging.Handler):
    """ポータルの403を見つけた時点で、親プロセスに知らせるファイルを作る。"""

    def __init__(self, path: Path):
        super().__init__(logging.WARNING)
        self._path = path
        self.setFormatter(logging.Formatter(LOG_FORMAT))

    def emit(self, record):
        if PORTAL_403_RE.match(self.format(record)):
            self._path.touch()


class PreflightError(RuntimeError):
    """ポータルに接続する前の検査で、権限が足りないと分かった。"""


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.entries: list[dict] = []
        self.setFormatter(logging.Formatter(LOG_FORMAT))

    def emit(self, record):
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc)
        self.entries.append(
            {
                "textPayload": self.format(record),
                "timestamp": ts.isoformat().replace("+00:00", "Z"),
            }
        )


def classify(
    entries: list[dict],
    class_no: str,
    task: str,
    http_status: int,
    response: dict,
) -> dict:
    """1回の実行の合否を、件数と分類だけの辞書にする。"""
    events = [parse_event(e) for e in entries]
    texts = [e["textPayload"] for e in entries]
    login_errors = [t for t in texts if LOGIN_ERROR_RE.match(t)]
    forbidden = any(PORTAL_403_RE.match(t) for t in texts) or any(
        d in t for t in login_errors for d in FORBIDDEN_DETAILS
    )
    errors = sum(
        1 for t in texts if " - ERROR - " in t and not RETRIED_ERROR_RE.match(t)
    )
    outcome = summarize(events, class_no, task)["outcome"]

    if forbidden:
        status = "forbidden"
    elif any(MAINTENANCE_DETAIL in t for t in login_errors):
        status = "maintenance"
    elif (
        http_status == 200
        and errors == 0
        and _count_confirmed(outcome, response)
        and not response.get("failed")
    ):
        status = "ok"
    else:
        status = "failed"

    result = {
        "status": status,
        "outcome": outcome,
        "http_status": http_status,
        "errors": errors,
    }
    for key in (
        "submissions_found",
        "processed",
        "skipped",
        "failed",
        "count_verified",
    ):
        if key in response:
            result[key] = response[key]
    return result


def _count_confirmed(outcome: str, response: dict) -> bool:
    """件数の確認は、収集コードの戻り値で判断する。

    ログの文面はファイル名を含むため、1件以上あるときは戻り値の count_verified が
    真であることを条件にする。0件は、件数欄が無いのでログの確認メッセージを使う。
    """
    if response.get("submissions_found"):
        return outcome == OUTCOME_OK and response.get("count_verified") is True
    return outcome == OUTCOME_ZERO


def check_firestore_write(db, job: str) -> None:
    """記録を書けることを確かめる。

    収集コードは書き込みの失敗を記録して続行するため、Driveに保存した後で記録に
    失敗すると、次の実行で同じファイルを重ねて保存する。
    """
    doc = db.collection("collector_probe").document(job)
    doc.set({"job": job})
    doc.delete()


def check_firestore_read(db, class_name: str, task_id: str) -> None:
    """重複判定に使う読み取りが通ることを確かめる。

    収集コードは読み取りのエラーを「未登録」とみなして続行するため、権限が足りないまま
    動かすと、登録済みの提出を重複して保存する。例外は握りつぶさずに送出する。
    """
    files = (
        db.collection("submissions")
        .document(class_name)
        .collection("tasks")
        .document(task_id)
        .collection("files")
    )
    docs = list(files.limit(1).get())
    if not docs:
        return
    data = docs[0].to_dict()
    hit = (
        files.where("student_id", "==", data.get("student_id"))
        .where("submit_date", "==", data.get("submit_date"))
        .limit(1)
        .get()
    )
    if not list(hit):
        raise PreflightError("登録済みの記録が、重複判定のクエリで見つかりません")


def check_write_access(drive, folder_id: str, spreadsheet_id: str) -> None:
    """保存先フォルダと提出記録シートに書けることを確かめる。"""
    for file_id, capability in (
        (folder_id, "canAddChildren"),
        (spreadsheet_id, "canEdit"),
    ):
        meta = (
            drive.files()
            .get(fileId=file_id, supportsAllDrives=True, fields="capabilities")
            .execute()
        )
        if not meta.get("capabilities", {}).get(capability):
            raise PreflightError(f"権限がありません: {capability}")


def _preflight(body: dict, job: str) -> None:
    from google.auth import default
    from googleapiclient.discovery import build

    from firestore_service import FirestoreService

    db = FirestoreService().db
    check_firestore_read(db, body["class_name"], body["task_id"])
    check_firestore_write(db, job)
    credentials, _ = default(
        scopes=["https://www.googleapis.com/auth/drive.metadata.readonly"]
    )
    drive = build("drive", "v3", credentials=credentials, cache_discovery=False)
    check_write_access(drive, body["drive_folder_id"], body["spreadsheet_id"])


class _Request:
    def __init__(self, body):
        self._body = body

    def get_json(self, silent=False):
        return self._body


def execute(body: dict, class_no: str, labels: dict, flag: Path) -> dict:
    import google.cloud.logging
    from google.cloud.logging.handlers import CloudLoggingHandler

    client = google.cloud.logging.Client()
    cloud = CloudLoggingHandler(client, name=LOG_NAME, labels=labels)
    cloud.setFormatter(logging.Formatter(LOG_FORMAT))
    cloud.addFilter(_not_transport)
    capture = _Capture()
    capture.addFilter(_not_transport)
    root = logging.getLogger()
    root.handlers = [_ForbiddenFlag(flag), capture, cloud]
    root.setLevel(logging.INFO)

    try:
        try:
            _preflight(body, labels["job"])
        except Exception as e:  # noqa: BLE001 原文は結果に含めない
            logging.getLogger(__name__).error("Preflight failed: %s", e)
            return {
                "status": "failed",
                "outcome": "PREFLIGHT",
                "error_type": type(e).__name__,
            }
        # ハンドラを設定した後で読み込む(mainのbasicConfigに標準エラー出力を足させない)
        from main import main

        response, http_status = main(_Request(body))
        return classify(
            capture.entries, class_no, body["task_id"], http_status, response
        )
    finally:
        cloud.close()
        client.close()


def run() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--body", required=True, help="ジョブのbodyを書いたJSONファイル"
    )
    parser.add_argument("--result", required=True, help="結果を書くJSONファイル")
    parser.add_argument("--class", dest="class_no", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--forbidden-flag", required=True, type=Path)
    args = parser.parse_args()

    body = json.loads(Path(args.body).read_text(encoding="utf-8"))
    labels = {"run_id": args.run_id, "job": args.job}
    result = execute(body, args.class_no, labels, args.forbidden_flag)
    Path(args.result).write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(run())
