"""収集ジョブを順番に実行する(常時稼働機で、定期的に起動する)。

対象と引数は Cloud Scheduler のジョブから読む。Scheduler 側のジョブは PAUSED であることを
条件にする(再開されていたら、Cloud Run と二重に書き込まないように何もしない)。

停止の規則:
- ポータルが拒否(403)したら、1件で停止ファイル(HALT)を作る。人が消すまで実行しない
- メンテナンス中の画面なら、その周回を終える(次の周回は最初の1件で分かる)
- 失敗が連続3件(周回をまたいで数える)で停止ファイルを作る
- クラス・課題が一覧に見つからない場合は、その場で1回だけやり直す(一時的に起きる)

使い方:
  python scripts/local_collector/run_cycle.py --work-dir DIR            # 全件
  python scripts/local_collector/run_cycle.py --work-dir DIR --only <ジョブ名>

通知の規則(ポリシーは scripts/monitoring/mini-collector-*.json):
- 自動停止・周回の中断はすぐ通知する
- ジョブの単発の失敗は work-dir に貯め、08:00(JST)以降の最初の起動で1日1回まとめて送る
"""

import argparse
import base64
import contextlib
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from config.classes import KNOWN_CLASSES  # noqa: E402
from scripts.check_collection_status import OUTCOME_NOT_FOUND, job_name  # noqa: E402
from scripts.hide_sensitive_sheets import TASK_TAB_NAMES, classes_for_task  # noqa: E402

PROJECT = "carewell-automation"
REGION = "asia-northeast1"
EVENT_LOG_NAME = "carewell-mini-result"
JOB_TIMEOUT_SEC = 3000  # Cloud Run のリクエストのタイムアウトと同じ
POLL_SEC = 0.5
MAX_CONSECUTIVE_FAILURES = 3
JST = timezone(timedelta(hours=9))
DIGEST_HOUR_JST = 8
DIGEST_FILE = "digest.json"
CHILD_ENV = {
    "GCP_PROJECT": PROJECT,
    "GOOGLE_CLOUD_PROJECT": PROJECT,
    # 常時稼働機はコンテナではないので、ブラウザのサンドボックスを有効にする
    "CAREWELL_BROWSER_SANDBOX": "1",
}


class ConfigError(RuntimeError):
    """対象ジョブの定義が想定と違う。何も実行しない。"""


def expected_jobs() -> list[tuple[str, str, str]]:
    """(ジョブ名, クラス名, 課題) の一覧。クラスごとに実施しない課題は含めない。"""
    jobs = []
    for task in TASK_TAB_NAMES:
        for class_no in classes_for_task(task):
            class_name = next(c for c in KNOWN_CLASSES if c.endswith(f"№{class_no}"))
            jobs.append((job_name(class_no, task), class_name, task))
    return sorted(jobs)


def _decode_body(encoded: str) -> dict:
    """ジョブのbody(base64)を読む。末尾の "=" が省かれた値と、URL用の文字も受ける。"""
    normalized = encoded.replace("-", "+").replace("_", "/")
    normalized += "=" * (-len(normalized) % 4)
    return json.loads(base64.b64decode(normalized).decode("utf-8"))


def select_jobs(scheduler_jobs: list[dict]) -> list[dict]:
    """Scheduler の一覧から対象を取り出し、名前と body が対応することを確かめる。"""
    by_name = {j["name"].rsplit("/", 1)[-1]: j for j in scheduler_jobs}
    selected = []
    for name, class_name, task in expected_jobs():
        job = by_name.get(name)
        if job is None:
            raise ConfigError(f"ジョブがありません: {name}")
        if job.get("state") != "PAUSED":
            raise ConfigError(f"PAUSEDではありません(二重実行を避けます): {name}")
        body = _decode_body(job["httpTarget"]["body"])
        if body.get("class_name") != class_name or body.get("task_id") != task:
            raise ConfigError(f"bodyのクラス・課題が名前と一致しません: {name}")
        selected.append({"name": name, "class_no": name[14:16], "body": body})
    return selected


@contextlib.contextmanager
def exclusive_lock(work_dir: Path):
    """二重起動を防ぐ。取得できたかどうかを返す。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    with open(work_dir / "lock", "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def _descendants(pid: int) -> list[int]:
    out = subprocess.run(
        ["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, check=True
    ).stdout
    children: dict[int, list[int]] = {}
    for line in out.split("\n"):
        if line.strip():
            child, parent = (int(v) for v in line.split())
            children.setdefault(parent, []).append(child)
    found, stack = [], [pid]
    while stack:
        for child in children.get(stack.pop(), []):
            found.append(child)
            stack.append(child)
    return found


def _kill_tree(pid: int) -> None:
    """子孫を含めて終了する。ブラウザは別のプロセスグループで起動されるため、
    グループではなく親子関係をたどる。"""
    try:
        targets = [*_descendants(pid), pid]
    except (OSError, subprocess.SubprocessError, ValueError):
        targets = [pid]  # 一覧が取れなくても、直接の子は必ず終了する
    for target in targets:
        with contextlib.suppress(ProcessLookupError):
            os.kill(target, signal.SIGKILL)


def _halt_if_flagged(work_dir: Path) -> None:
    """403のフラグが残っていれば、停止ファイルにする(中断されても接続を再開しない)。"""
    if any((work_dir / "tmp").glob("*/forbidden")):
        (work_dir / "HALT").write_text("portal_forbidden", encoding="utf-8")


def run_child(
    command: list[str], work_dir: Path, timeout: int, env: dict | None = None
) -> dict:
    """子プロセスを専用の一時ディレクトリで実行し、終了後に必ず削除する。

    command の中の "{tmp}" は一時ディレクトリに置き換える。子が "{tmp}/forbidden" を
    作ったら(ポータルの403)、終了を待たずに止める。
    """
    tmp = work_dir / "tmp" / uuid.uuid4().hex
    tmp.mkdir(parents=True, mode=0o700)
    result_file = tmp / "result.json"
    flag = tmp / "forbidden"
    command = [part.replace("{tmp}", str(tmp)) for part in command]
    try:
        process = subprocess.Popen(
            command,
            env={**os.environ, **(env or {}), "TMPDIR": str(tmp)},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                if flag.exists() or time.monotonic() >= deadline:
                    break
                time.sleep(POLL_SEC)
        finally:
            # 中断(SIGTERMを含む)でも、子と孫を残さない
            if process.poll() is None:
                _kill_tree(process.pid)
                process.wait()
            _halt_if_flagged(work_dir)
        if flag.exists():
            return {"status": "forbidden", "outcome": "PORTAL_403"}
        if time.monotonic() >= deadline:
            return {"status": "failed", "outcome": "TIMEOUT"}
        try:
            return json.loads(result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {
                "status": "failed",
                "outcome": "NO_RESULT",
                "exit_code": process.returncode,
            }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _load_digest(work_dir: Path) -> dict:
    """まとめ待ちの失敗を読む。

    壊れている・読めない場合は空から始め、失われたことを次のまとめで知らせる。
    """
    empty = {"last_date": None, "jobs": {}, "lost": False}
    try:
        state = json.loads((work_dir / DIGEST_FILE).read_text(encoding="utf-8"))
        jobs = {
            name: {
                "count": int(e["count"]),
                "recovered": bool(e["recovered"]),
                "notes": [str(n) for n in e.get("notes", [])],
            }
            for name, e in state["jobs"].items()
        }
        lost = bool(state.get("lost"))
        return {"last_date": state["last_date"], "jobs": jobs, "lost": lost}
    except FileNotFoundError:
        return empty
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"まとめの読み込みに失敗しました: {type(e).__name__}", file=sys.stderr)
        return {**empty, "lost": True}


def _save_digest(work_dir: Path, state: dict) -> None:
    tmp = work_dir / f"{DIGEST_FILE}.new"
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, work_dir / DIGEST_FILE)


def record_for_digest(
    work_dir: Path, job_id: str, status: str, note: str | None = None
) -> None:
    """失敗を数える。後で成功したら「回復」にする。"""
    state = _load_digest(work_dir)
    entry = state["jobs"].get(job_id)
    if status != "ok":
        entry = entry or {"count": 0, "notes": []}
        notes = entry["notes"]
        if note and note not in notes:
            notes = [*notes, note]
        state["jobs"][job_id] = {
            "count": entry["count"] + 1,
            "recovered": False,
            "notes": notes,
        }
    elif entry:
        entry["recovered"] = True
    else:
        return
    _try_save_digest(work_dir, state)


def _try_save_digest(work_dir: Path, state: dict) -> None:
    try:
        _save_digest(work_dir, state)
    except OSError as e:
        print(f"まとめの保存に失敗しました: {type(e).__name__}", file=sys.stderr)


def send_daily_digest(work_dir: Path, emit, now: datetime) -> None:
    """前回のまとめ以降の失敗を、1日1回だけ送る。

    送るものがなければ何も送らない。送信に失敗したら、次の起動でもう一度送る。
    自動停止はすぐ通知されるので、手動の停止だけをまとめの対象にする。
    """
    local = now.astimezone(JST)
    state = _load_digest(work_dir)
    today = local.date().isoformat()
    if local.hour < DIGEST_HOUR_JST or state["last_date"] == today:
        return
    try:
        halt = (work_dir / "HALT").read_text(encoding="utf-8").strip() or "理由なし"
    except FileNotFoundError:
        halt = None
    jobs = sorted(state["jobs"].items())
    if jobs or state["lost"] or (halt or "").startswith("manual"):
        details = [
            f"{name.removeprefix('carewell-')}×{e['count']}"
            + "".join(f" {note}" for note in e["notes"])
            + ("" if e["recovered"] else "(未回復)")
            for name, e in jobs
        ]
        if state["lost"]:
            details.append("集計が壊れていたため、一部の失敗が失われています")
        event = {
            "event": "daily_digest",
            # 通知の件名に入れるため、値は文字列にする
            "failed": str(sum(e["count"] for _, e in jobs)),
            "unrecovered": str(sum(not e["recovered"] for _, e in jobs)),
            "halt": halt or "なし",
            "jobs": ", ".join(details),
        }
        try:
            emit(event)
        except Exception as e:  # noqa: BLE001 まとめの失敗で収集を止めない
            print(f"まとめの送信に失敗しました: {type(e).__name__}", file=sys.stderr)
            return
    _try_save_digest(work_dir, {"last_date": today, "jobs": {}, "lost": False})


def run_cycle(
    jobs: list[dict], work_dir: Path, run_one, emit, still_allowed=lambda job: True
) -> None:
    """ジョブを順に実行し、停止の規則を適用する。

    停止の状態はファイルに保存してから記録を送る。送信に失敗しても停止は保たれる。
    """
    halt = work_dir / "HALT"
    state_file = work_dir / "state.json"

    def report(event: dict) -> None:
        try:
            emit(event)
        except Exception as e:  # noqa: BLE001 記録の失敗で停止の判断を崩さない
            print(f"記録の送信に失敗しました: {type(e).__name__}", file=sys.stderr)

    def report_halted() -> None:
        # since は停止ごとに変わり、同じ停止の再通知では変わらない
        report(
            {
                "event": "halted",
                "reason": halt.read_text(encoding="utf-8"),
                "since": str(int(halt.stat().st_mtime)),
            }
        )

    report({"event": "alive"})
    if halt.exists():
        report_halted()
        return
    try:
        failures = json.loads(state_file.read_text(encoding="utf-8"))["failures"]
    except (OSError, ValueError, KeyError):
        failures = 0

    for job in jobs:
        if halt.exists():
            report_halted()
            return
        # 周回は数時間かかるので、1件ごとにScheduler側が停止中のままかを確かめる
        try:
            allowed = still_allowed(job)
        except Exception as e:  # noqa: BLE001 確認できなければ実行しない
            # 一時的な失敗はまとめに回す。続く場合は次の周回の開始時に crashed になる
            record_for_digest(work_dir, job["name"], "failed", "中断")
            report({"event": "interrupted", "error_type": type(e).__name__})
            return
        if not allowed:
            # 即時通知が抽出する event・reason・since は、停止の記録すべてに持たせる
            report({"event": "aborted", "reason": "scheduler_changed", "since": "-"})
            return
        result = run_one(job, work_dir)
        if result.get("outcome") == OUTCOME_NOT_FOUND:
            # 1回目は通知しない記録にして、やり直した結果で合否を決める
            report({"event": "retry", "job": job["name"], "outcome": result["outcome"]})
            report({"event": "alive"})
            result = run_one(job, work_dir)
        status = result["status"]
        reason = None
        if status == "ok":
            failures = 0
        elif status == "forbidden":
            reason = "portal_forbidden"
        elif status == "failed":
            failures += 1
            if failures >= MAX_CONSECUTIVE_FAILURES:
                reason = "consecutive_failures"
        if reason:
            halt.write_text(reason, encoding="utf-8")
            failures = 0  # HALTを消せば、数え直して再開する
        state_file.write_text(json.dumps({"failures": failures}), encoding="utf-8")
        note = "メンテナンス" if status == "maintenance" else result.get("outcome")
        record_for_digest(work_dir, job["name"], status, note)
        report({"event": "result", "job": job["name"], **result})
        report({"event": "alive"})
        if reason:
            report_halted()
        if reason or status == "maintenance":
            return


def fetch_scheduler_jobs() -> list[dict]:
    """一時的な失敗は再試行する。"""
    return with_retry(_fetch_scheduler_jobs_once)


def _fetch_scheduler_jobs_once() -> list[dict]:
    from google.auth import default
    from google.auth.transport.requests import AuthorizedSession

    credentials, _ = default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    session = AuthorizedSession(credentials)
    url = (
        "https://cloudscheduler.googleapis.com/v1/"
        f"projects/{PROJECT}/locations/{REGION}/jobs"
    )
    jobs, token = [], None
    while True:
        response = session.get(
            url, params={"pageToken": token} if token else {}, timeout=60
        )
        response.raise_for_status()
        data = response.json()
        jobs.extend(data.get("jobs", []))
        token = data.get("nextPageToken")
        if not token:
            return jobs


def _child_runner(run_id: str):
    def run_one(job: dict, work_dir: Path) -> dict:
        # bodyは一時ディレクトリの外に置くと残るため、子の起動前にwork_dirへ書いて消す
        body_file = work_dir / "body.json"
        body_file.write_text(json.dumps(job["body"]), encoding="utf-8")
        try:
            return run_child(
                [
                    sys.executable,
                    str(PROJECT_ROOT / "scripts/local_collector/run_job.py"),
                    "--body",
                    str(body_file),
                    "--result",
                    "{tmp}/result.json",
                    "--class",
                    job["class_no"],
                    "--run-id",
                    run_id,
                    "--job",
                    job["name"],
                    "--forbidden-flag",
                    "{tmp}/forbidden",
                ],
                work_dir,
                JOB_TIMEOUT_SEC,
                env=child_env(Path.home()),
            )
        finally:
            body_file.unlink(missing_ok=True)

    return run_one


def _scheduler_still_paused(job: dict) -> bool:
    """定義が変わっていれば False。読めない場合は例外を送出する(どちらも実行しない)。"""
    scheduler_jobs = fetch_scheduler_jobs()
    try:
        return any(j == job for j in select_jobs(scheduler_jobs))
    except Exception:  # noqa: BLE001 定義が想定と違えば実行しない
        return False


# setup_user.sh がホームに入れる Chrome for Testing と、ここに置くSAの鍵
BROWSER_IN_HOME = (
    "browser/chrome-mac-arm64/Google Chrome for Testing.app/"
    "Contents/MacOS/Google Chrome for Testing"
)
KEY_IN_HOME = ".config/carewell/sa.json"


def child_env(home: Path) -> dict:
    """ホームに置いたブラウザと鍵を指す環境変数を足す。"""
    env = dict(CHILD_ENV)
    for name, relative in (
        ("CAREWELL_BROWSER_PATH", BROWSER_IN_HOME),
        ("GOOGLE_APPLICATION_CREDENTIALS", KEY_IN_HOME),
    ):
        if (home / relative).exists():
            env[name] = str(home / relative)
    return env


def _exit_on_signal(signum, frame):
    raise SystemExit(128 + signum)


def severity_of(event: dict) -> str:
    """ログの重大度。どれを通知するかは、監視ポリシーのフィルタで決める。"""
    if event["event"] in ("halted", "aborted", "crashed", "interrupted"):
        return "ERROR"
    return "ERROR" if event.get("status") not in (None, "ok") else "INFO"


def with_retry(send, attempts: int = 3, wait: float = 5.0):
    for attempt in range(1, attempts + 1):
        try:
            return send()
        except Exception:  # noqa: BLE001 最後の失敗は呼び出し元へ
            if attempt == attempts:
                raise
            time.sleep(wait)


def guarded(work, emit) -> None:
    """周回の外側の例外(定義の不一致・ディスク・認証など)も、通知の対象にする。"""
    try:
        work()
    except Exception as e:  # noqa: BLE001 原文は送らない
        name = type(e).__name__
        emit({"event": "crashed", "reason": name, "since": "-", "error_type": name})
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--only", help="1件だけ実行する(ジョブ名)")
    args = parser.parse_args()
    # 停止の指示でも、子プロセスを片付けてから終了する
    signal.signal(signal.SIGTERM, _exit_on_signal)
    # nohup で起動されたとき(SIGHUPを無視)は、接続が切れても続ける
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        signal.signal(signal.SIGHUP, _exit_on_signal)
    # 親もSchedulerの参照とログ送信で、同じ鍵を使う
    os.environ.update(child_env(Path.home()))

    import google.cloud.logging

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    client = google.cloud.logging.Client(project=PROJECT)
    logger = client.logger(EVENT_LOG_NAME)

    def emit(event: dict) -> None:
        payload = {"run_id": run_id, **event}
        print(json.dumps(payload, ensure_ascii=False), flush=True)
        severity = severity_of(event)
        with_retry(lambda: logger.log_struct(payload, severity=severity))

    with exclusive_lock(args.work_dir) as locked:
        if not locked:
            print("実行中の周回があるため、何もしません")
            return 0
        # 前回の強制終了で残った一時ファイル(提出ファイルを含みうる)を消す
        _halt_if_flagged(args.work_dir)
        shutil.rmtree(args.work_dir / "tmp", ignore_errors=True)
        (args.work_dir / "body.json").unlink(missing_ok=True)

        def work() -> None:
            # ジョブの定義が読めない場合も、まとめは送る
            send_daily_digest(args.work_dir, emit, datetime.now(timezone.utc))
            jobs = select_jobs(fetch_scheduler_jobs())
            if args.only:
                jobs = [j for j in jobs if j["name"] == args.only]
                if not jobs:
                    raise ConfigError(f"対象にないジョブです: {args.only}")
            run_cycle(
                jobs,
                args.work_dir,
                _child_runner(run_id),
                emit,
                _scheduler_still_paused,
            )

        guarded(work, emit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
