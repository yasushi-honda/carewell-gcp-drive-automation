"""常時稼働機で収集を動かすランナー(scripts/local_collector)のテスト。"""

import base64
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, "src")

from playwright_automation import PlaywrightAutomationEngine  # noqa: E402
from scripts import check_collection_status as status  # noqa: E402
from scripts.local_collector import run_cycle, run_job  # noqa: E402

CLASS_03 = "令和8年度 デジタル中核人材養成研修 №03"
PREFIX = (
    "2026-12-25 00:00:00,000 - playwright_automation - INFO - [carewell-№03-課題②] "
)
MAIN = "2026-12-25 00:00:00,000 - main - "


def _entries(*lines):
    ts = datetime(2026, 12, 25, tzinfo=timezone.utc)
    return [
        {
            "textPayload": line,
            "timestamp": ts.replace(second=i).isoformat().replace("+00:00", "Z"),
        }
        for i, line in enumerate(lines)
    ]


START = MAIN + f"INFO - Starting file collection for class={CLASS_03}, task_id=課題②"
OK_RESPONSE = {
    "status": "success",
    "submissions_found": 6,
    "processed": 2,
    "skipped": 4,
    "failed": 0,
    "count_verified": True,
}


def _classify(lines, response=OK_RESPONSE, http_status=200):
    return run_job.classify(_entries(*lines), "03", "課題②", http_status, response)


class TestClassify:
    def test_verified_count_without_errors_is_ok(self):
        result = _classify([START, PREFIX + "✓ Count verification passed: 6/6"])
        assert result["status"] == "ok"
        assert result["processed"] == 2

    def test_confirmed_zero_is_ok(self):
        response = {"status": "success", "submissions_found": 0, "failed": 0}
        result = _classify([START, PREFIX + "提出されたレポートはありません"], response)
        assert result["status"] == "ok"

    def test_zero_response_without_confirmation_is_not_ok(self):
        response = {"status": "success", "submissions_found": 0, "failed": 0}
        assert _classify([START], response)["status"] == "failed"

    def test_swallowed_extraction_error_is_not_ok_even_with_http_200(self):
        lines = [
            START,
            PREFIX.replace("INFO", "ERROR") + "Error extracting submissions",
        ]
        assert _classify(lines)["status"] == "failed"

    def test_sheets_sync_failure_without_class_prefix_is_not_ok(self):
        lines = [
            START,
            PREFIX + "✓ Count verification passed: 6/6",
            MAIN + "ERROR - SHEETS_SYNC_FAILED: 氏名テスト (N0000000) - a.docx",
        ]
        assert _classify(lines)["status"] == "failed"

    def test_task_not_found_is_not_ok(self):
        response = {"status": "success", "submissions_found": 0, "failed": 0}
        lines = [START, PREFIX + "Task not found (likely not yet created): 課題②"]
        assert _classify(lines, response)["status"] == "failed"

    def test_count_mismatch_is_not_ok(self):
        lines = [START, PREFIX + "Extracted 5 submissions but UI shows 6"]
        assert _classify(lines)["status"] == "failed"

    @pytest.mark.parametrize(
        "detail",
        ["status=403 title='x'", "status=200 title='403 Forbidden'"],
    )
    def test_login_refusal_is_forbidden(self, detail):
        lines = [
            START,
            MAIN
            + f"ERROR - Error during execution: ログイン欄が見つかりません。{detail} url=x",
        ]
        result = _classify(lines, {"status": "error"}, 500)
        assert result["status"] == "forbidden"

    def test_403_after_login_is_forbidden(self):
        lines = [
            START,
            PREFIX.replace("INFO", "WARNING") + "Portal returned HTTP 403: https://x/",
        ]
        assert _classify(lines)["status"] == "forbidden"

    def test_maintenance_page_is_distinguished(self):
        lines = [
            START,
            MAIN
            + "ERROR - Error during execution: ログイン欄が見つかりません。title='メンテナンスページ'",
        ]
        assert _classify(lines, {"status": "error"}, 500)["status"] == "maintenance"

    def test_403_in_a_student_file_name_is_not_forbidden(self):
        lines = [
            START,
            MAIN + "INFO - Downloading: 403 Forbidden.docx",
            PREFIX + "✓ Count verification passed: 6/6",
        ]
        assert _classify(lines)["status"] == "ok"

    @pytest.mark.parametrize(
        "line",
        [
            MAIN + "ERROR - Failed to download 403 Forbidden status=403 .docx: boom",
            MAIN + "ERROR - Failed to download title='403 Forbidden'.docx: boom",
            PREFIX.replace("INFO", "WARNING")
            + "Retry Portal returned HTTP 403: a.docx",
            MAIN + "ERROR - Failed: title='メンテナンスページ'.docx",
        ],
    )
    def test_file_names_cannot_stop_the_collector(self, line):
        assert _classify([START, line])["status"] in ("ok", "failed")

    def test_result_contains_no_log_text(self):
        lines = [START, MAIN + "ERROR - Failed to download 氏名テスト.docx: boom"]
        assert "氏名テスト" not in json.dumps(_classify(lines), ensure_ascii=False)


class TestPreflight:
    def _db(self, docs):
        db = MagicMock()
        files = (
            db.collection.return_value.document.return_value.collection.return_value
        ).document.return_value.collection.return_value
        files.limit.return_value.get.return_value = docs
        return db, files

    def test_read_error_propagates(self):
        db, files = self._db([])
        files.limit.return_value.get.side_effect = PermissionError("denied")
        with pytest.raises(PermissionError):
            run_job.check_firestore_read(db, CLASS_03, "課題②")

    def test_existing_record_must_be_found_by_duplicate_query(self):
        doc = MagicMock()
        doc.to_dict.return_value = {"student_id": "N1", "submit_date": "d"}
        db, files = self._db([doc])
        query = files.where.return_value.where.return_value.limit.return_value
        query.get.return_value = []
        with pytest.raises(run_job.PreflightError):
            run_job.check_firestore_read(db, CLASS_03, "課題②")

    def test_empty_collection_passes(self):
        db, _ = self._db([])
        run_job.check_firestore_read(db, CLASS_03, "課題②")

    @pytest.mark.parametrize("folder_ok,sheet_ok", [(False, True), (True, False)])
    def test_missing_write_access_stops_before_portal(self, folder_ok, sheet_ok):
        drive = MagicMock()
        drive.files.return_value.get.return_value.execute.side_effect = [
            {"capabilities": {"canAddChildren": folder_ok}},
            {"capabilities": {"canEdit": sheet_ok}},
        ]
        with pytest.raises(run_job.PreflightError):
            run_job.check_write_access(drive, "folder", "sheet")


def _job(name, class_name, task_id, state="PAUSED"):
    body = {
        "class_name": class_name,
        "task_id": task_id,
        "task_pattern": task_id,
        "drive_folder_id": "f",
        "spreadsheet_id": "s",
    }
    return {
        "name": f"projects/p/locations/l/jobs/{name}",
        "state": state,
        "httpTarget": {
            "body": base64.b64encode(json.dumps(body).encode("utf-8")).decode()
        },
    }


def _all_jobs():
    jobs = []
    for name, class_name, task_id in run_cycle.expected_jobs():
        jobs.append(_job(name, class_name, task_id))
    return jobs


class TestSelectJobs:
    def test_nineteen_jobs_without_class10_task1(self):
        names = [j["name"] for j in run_cycle.select_jobs(_all_jobs())]
        assert len(names) == 19
        assert "carewell-class10-task01" not in names
        assert "carewell-class10-task02" in names

    def test_body_without_base64_padding_is_accepted(self):
        jobs = _all_jobs()
        for job in jobs:
            job["httpTarget"]["body"] = job["httpTarget"]["body"].rstrip("=")
        assert len(run_cycle.select_jobs(jobs)) == 19

    def test_enabled_job_is_refused_to_avoid_double_run(self):
        jobs = _all_jobs()
        jobs[0]["state"] = "ENABLED"
        with pytest.raises(run_cycle.ConfigError):
            run_cycle.select_jobs(jobs)

    def test_body_for_another_class_is_refused(self):
        jobs = _all_jobs()
        jobs[0] = _job("carewell-class01-task01", CLASS_03, "課題①")
        with pytest.raises(run_cycle.ConfigError):
            run_cycle.select_jobs(jobs)

    def test_missing_job_is_refused(self):
        with pytest.raises(run_cycle.ConfigError):
            run_cycle.select_jobs(_all_jobs()[1:])


def _runner(statuses):
    seq = iter(statuses)
    calls = []

    def run(job, work_dir):
        calls.append(job["name"])
        return {"status": next(seq)}

    return run, calls


def _cycle(tmp_path, statuses):
    events = []
    run, calls = _runner(statuses)
    jobs = run_cycle.select_jobs(_all_jobs())
    run_cycle.run_cycle(jobs, tmp_path, run, events.append)
    return calls, events


class TestStopRules:
    def test_all_ok_runs_every_job_and_reports_alive(self, tmp_path):
        calls, events = _cycle(tmp_path, ["ok"] * 19)
        assert len(calls) == 19
        assert sum(e["event"] == "result" for e in events) == 19
        assert sum(e["event"] == "alive" for e in events) == 20

    def test_forbidden_stops_at_once_and_stays_stopped(self, tmp_path):
        calls, _ = _cycle(tmp_path, ["forbidden"])
        assert len(calls) == 1
        assert (tmp_path / "HALT").exists()
        calls, events = _cycle(tmp_path, [])
        assert calls == []
        assert [e["event"] for e in events] == ["alive", "halted"]

    def test_three_consecutive_failures_halt_across_cycles(self, tmp_path):
        calls, _ = _cycle(tmp_path, ["failed", "failed", "maintenance"])
        assert len(calls) == 3 and not (tmp_path / "HALT").exists()
        calls, _ = _cycle(tmp_path, ["failed"])
        assert len(calls) == 1
        assert (tmp_path / "HALT").exists()

    def test_success_resets_the_failure_count(self, tmp_path):
        _cycle(tmp_path, ["failed", "failed", "ok"] + ["ok"] * 16)
        assert not (tmp_path / "HALT").exists()

    def test_maintenance_ends_the_cycle_without_halting(self, tmp_path):
        calls, _ = _cycle(tmp_path, ["maintenance"])
        assert len(calls) == 1
        assert not (tmp_path / "HALT").exists()

    def test_second_runner_does_nothing(self, tmp_path):
        with run_cycle.exclusive_lock(tmp_path) as first:
            with run_cycle.exclusive_lock(tmp_path) as second:
                assert first and not second


def test_not_found_is_retried_once_before_it_counts(tmp_path):
    results = iter(
        [{"status": "failed", "outcome": "NOT_FOUND"}, {"status": "ok"}]
        + [{"status": "ok"}] * 18
    )
    events = []
    run_cycle.run_cycle(
        run_cycle.select_jobs(_all_jobs()),
        tmp_path,
        lambda job, work_dir: next(results),
        events.append,
    )
    assert sum(e["event"] == "retry" for e in events) == 1
    assert [e["status"] for e in events if e["event"] == "result"] == ["ok"] * 19
    assert next(results, None) is None


def test_count_marker_in_a_file_name_does_not_verify():
    response = {"status": "success", "submissions_found": 6, "failed": 0}
    lines = [START, PREFIX + "Download link: Count verification passed: 6/6.docx"]
    assert _classify(lines, response)["status"] == "failed"


def test_write_probe_failure_propagates():
    db = MagicMock()
    db.collection.return_value.document.return_value.set.side_effect = PermissionError
    with pytest.raises(PermissionError):
        run_job.check_firestore_write(db, "job")


def test_child_is_killed_even_if_process_listing_fails(tmp_path, monkeypatch):
    def broken(pid):
        raise OSError("ps unavailable")

    monkeypatch.setattr(run_cycle, "_descendants", broken)
    code = "import sys,time,pathlib;pathlib.Path(sys.argv[1]).touch();time.sleep(60)"
    result = run_cycle.run_child(
        [sys.executable, "-c", code, "{tmp}/forbidden"], tmp_path, timeout=30
    )
    assert result["status"] == "forbidden"


def test_stopped_states_are_alerted():
    for event in ("halted", "aborted", "crashed"):
        assert run_cycle.severity_of({"event": event}) == "ERROR"
    assert run_cycle.severity_of({"event": "alive"}) == "INFO"
    assert run_cycle.severity_of({"event": "result", "status": "failed"}) == "ERROR"


def test_outer_failure_is_reported():
    events = []

    def work():
        raise OSError("disk full")

    with pytest.raises(OSError):
        run_cycle.guarded(work, events.append)
    assert events == [
        {"event": "crashed", "reason": "OSError", "since": "-", "error_type": "OSError"}
    ]


def test_leftover_403_flag_halts(tmp_path):
    (tmp_path / "tmp" / "x").mkdir(parents=True)
    (tmp_path / "tmp" / "x" / "forbidden").touch()
    run_cycle._halt_if_flagged(tmp_path)
    assert (tmp_path / "HALT").exists()


def test_halt_placed_during_a_cycle_is_honoured(tmp_path):
    calls = []

    def run(job, work_dir):
        calls.append(job["name"])
        (work_dir / "HALT").write_text("manual", encoding="utf-8")
        return {"status": "ok"}

    run_cycle.run_cycle(
        run_cycle.select_jobs(_all_jobs()), tmp_path, run, lambda e: None
    )
    assert len(calls) == 1


class TestStatusScript:
    OK = {"outcome": "OK", "errors": 0}

    def test_local_failure_overrides_a_verified_count(self):
        state, summary = status.apply_local_result(
            "PAUSED", self.OK, {"status": "failed", "outcome": "TIMEOUT"}
        )
        assert state == status.STATE_MINI
        assert status.exit_code([(state, summary)]) == 1

    def test_local_success_is_evaluated_and_passes(self):
        state, summary = status.apply_local_result("PAUSED", self.OK, {"status": "ok"})
        assert state == status.STATE_MINI
        assert status.exit_code([(state, summary)]) == 0

    def test_resumed_job_ignores_local_results_and_logs(self):
        assert status.apply_local_result("ENABLED", self.OK, {"status": "ok"}) == (
            "ENABLED",
            self.OK,
        )
        events = [{"local": True}, {"kind": "start"}, None]
        assert status.events_for_state(events, "ENABLED") == [{"kind": "start"}]

    @staticmethod
    def _events(*names):
        return [
            {"timestamp": f"2026-12-26T00:00:0{i}Z", "jsonPayload": {"event": n}}
            for i, n in enumerate(names)
        ]

    def test_stopped_or_silent_collector_is_a_problem(self):
        assert status.local_problem(self._events("result", "halted"), ["MINI"])
        assert status.local_problem([], ["PAUSED"])
        assert not status.local_problem(self._events("halted", "result"), ["MINI"])
        assert not status.local_problem([], ["ENABLED"])

    def test_job_without_local_result_keeps_its_state(self):
        assert status.apply_local_result("PAUSED", self.OK, None) == ("PAUSED", self.OK)

    def test_latest_result_per_job_wins(self):
        def entry(second, result_status):
            return {
                "timestamp": f"2026-12-26T00:00:0{second}Z",
                "jsonPayload": {"event": "result", "job": "j", "status": result_status},
            }

        entries = [entry(2, "ok"), entry(1, "failed")]
        assert status.latest_local_results(entries)["j"]["status"] == "ok"


def test_child_uses_the_browser_and_key_in_home(tmp_path):
    assert "CAREWELL_BROWSER_PATH" not in run_cycle.child_env(tmp_path)
    for relative in (run_cycle.BROWSER_IN_HOME, run_cycle.KEY_IN_HOME):
        (tmp_path / relative).parent.mkdir(parents=True)
        (tmp_path / relative).touch()
    env = run_cycle.child_env(tmp_path)
    assert env["CAREWELL_BROWSER_PATH"] == str(tmp_path / run_cycle.BROWSER_IN_HOME)
    assert env["GOOGLE_APPLICATION_CREDENTIALS"] == str(
        tmp_path / run_cycle.KEY_IN_HOME
    )
    assert env["CAREWELL_BROWSER_SANDBOX"] == "1"


class TestStopIsDurable:
    def test_halt_is_saved_even_if_reporting_fails(self, tmp_path):
        def broken(event):
            raise ConnectionError("logging down")

        run, calls = _runner(["forbidden"])
        run_cycle.run_cycle(run_cycle.select_jobs(_all_jobs()), tmp_path, run, broken)
        assert len(calls) == 1
        assert (tmp_path / "HALT").exists()

    def test_resumed_scheduler_job_stops_the_cycle(self, tmp_path):
        run, calls = _runner(["ok", "ok"])
        answers = iter([True, False])
        events = []
        run_cycle.run_cycle(
            run_cycle.select_jobs(_all_jobs()),
            tmp_path,
            run,
            events.append,
            lambda job: next(answers),
        )
        assert len(calls) == 1
        assert events[-1] == {
            "event": "aborted",
            "reason": "scheduler_changed",
            "since": "-",
        }

    def test_403_flag_stops_the_child_without_waiting(self, tmp_path):
        code = (
            "import sys,time,pathlib;"
            "pathlib.Path(sys.argv[1]).touch();time.sleep(60)"
        )
        started = time.monotonic()
        result = run_cycle.run_child(
            [sys.executable, "-c", code, "{tmp}/forbidden"], tmp_path, timeout=30
        )
        assert result["status"] == "forbidden"
        assert time.monotonic() - started < 20
        assert (tmp_path / "HALT").read_text(encoding="utf-8") == "portal_forbidden"


def test_retried_sheet_error_is_not_counted():
    lines = [
        START,
        MAIN.replace("main", "sheets_service")
        + "ERROR - Error appending record to spreadsheet: 503",
        PREFIX + "✓ Count verification passed: 6/6",
    ]
    assert _classify(lines)["status"] == "ok"


def test_portal_403_warning_creates_flag(tmp_path):
    handler = run_job._ForbiddenFlag(tmp_path / "flag")
    record = logging.LogRecord(
        "playwright_automation",
        logging.WARNING,
        __file__,
        1,
        "[carewell-№03-課題②] Portal returned HTTP 403: https://x/",
        None,
        None,
    )
    handler.handle(record)
    assert (tmp_path / "flag").exists()


def test_browser_sandbox_is_enabled_for_child_processes():
    assert run_cycle.CHILD_ENV["CAREWELL_BROWSER_SANDBOX"] == "1"


class TestRunChild:
    def test_timeout_kills_grandchildren_and_removes_tmp(self, tmp_path):
        pid_file = tmp_path / "grandchild.pid"
        code = (
            "import subprocess,sys,time;"
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],"
            "start_new_session=True);"
            f"open({str(pid_file)!r},'w').write(str(p.pid));"
            "time.sleep(60)"
        )
        result = run_cycle.run_child(
            [sys.executable, "-c", code], tmp_path / "work", timeout=2
        )
        assert result["status"] == "failed"
        assert result["outcome"] == "TIMEOUT"
        pid = int(pid_file.read_text())
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        state = subprocess.run(
            ["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True
        ).stdout.strip()
        assert state in ("", "Z")
        assert list((tmp_path / "work" / "tmp").iterdir()) == []

    def test_child_without_result_is_failed(self, tmp_path):
        result = run_cycle.run_child(
            [sys.executable, "-c", "pass"], tmp_path, timeout=30
        )
        assert result["status"] == "failed"
        assert result["outcome"] == "NO_RESULT"


@pytest.mark.parametrize(
    "url,resource_type,flagged",
    [
        ("https://jaccw-carewel.study.jp/course/list.aspx", "document", True),
        ("https://jaccw-carewel.study.jp/api", "xhr", True),
        ("https://third-party.example/api", "xhr", False),
        ("https://jaccw-carewel.study.jp/logo.png", "image", False),
    ],
)
def test_portal_403_reaches_the_flag(tmp_path, url, resource_type, flagged):
    """収集コードの警告の文面が変わると自動停止が効かなくなるため、通しで確かめる。"""
    handler = run_job._ForbiddenFlag(tmp_path / "flag")
    engine_logger = logging.getLogger("playwright_automation")
    engine_logger.addHandler(handler)
    try:
        response = MagicMock(status=403, url=url)
        response.request.resource_type = resource_type
        PlaywrightAutomationEngine("テスト №03", "課題②")._warn_if_forbidden(response)
    finally:
        engine_logger.removeHandler(handler)
    assert (tmp_path / "flag").exists() is flagged


def test_child_receives_the_environment(tmp_path):
    code = (
        "import json,os,sys,pathlib;"
        "pathlib.Path(sys.argv[1]).write_text(json.dumps("
        "{'status': os.environ['CAREWELL_BROWSER_SANDBOX']}))"
    )
    result = run_cycle.run_child(
        [sys.executable, "-c", code, "{tmp}/result.json"],
        tmp_path,
        timeout=30,
        env=run_cycle.CHILD_ENV,
    )
    assert result == {"status": "1"}


def _jst(hour, day=28):
    return datetime(2026, 12, day, hour, tzinfo=run_cycle.JST)


def _digest(tmp_path, hour, day=28):
    events = []
    run_cycle.send_daily_digest(tmp_path, events.append, _jst(hour, day))
    return events


class TestDailyDigest:
    def test_recovered_and_unrecovered_failures_are_counted(self, tmp_path):
        run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
        run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "ok")
        run_cycle.record_for_digest(tmp_path, "carewell-class09-task01", "failed")
        run_cycle.record_for_digest(tmp_path, "carewell-class09-task01", "maintenance")
        assert _digest(tmp_path, 8) == [
            {
                "event": "daily_digest",
                "failed": "3",
                "unrecovered": "1",
                "halt": "なし",
                "jobs": "class01-task02×1, class09-task01×2(未回復)",
            }
        ]

    def test_not_sent_before_eight(self, tmp_path):
        run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
        assert _digest(tmp_path, 7) == []
        assert len(_digest(tmp_path, 8)) == 1

    def test_sent_once_a_day_and_later_failures_wait(self, tmp_path):
        run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
        assert len(_digest(tmp_path, 8)) == 1
        run_cycle.record_for_digest(tmp_path, "carewell-class02-task01", "failed")
        assert _digest(tmp_path, 12) == []
        [event] = _digest(tmp_path, 8, day=29)
        assert event["jobs"] == "class02-task01×1(未回復)"

    def test_nothing_to_report_sends_nothing_that_day(self, tmp_path):
        assert _digest(tmp_path, 8) == []
        run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
        assert _digest(tmp_path, 9) == []

    def test_manual_halt_is_reported_even_without_failures(self, tmp_path):
        (tmp_path / "HALT").write_text("manual\n", encoding="utf-8")
        [event] = _digest(tmp_path, 8)
        assert (event["halt"], event["failed"], event["jobs"]) == ("manual", "0", "")

    def test_automatic_halt_alone_is_left_to_the_immediate_alert(self, tmp_path):
        (tmp_path / "HALT").write_text("portal_forbidden", encoding="utf-8")
        assert _digest(tmp_path, 8) == []

    def test_send_failure_keeps_the_counts_for_the_next_cycle(self, tmp_path):
        def broken(event):
            raise ConnectionError("logging down")

        run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
        run_cycle.send_daily_digest(tmp_path, broken, _jst(8))
        assert len(_digest(tmp_path, 9)) == 1

    def test_broken_state_file_does_not_stop_the_collector(self, tmp_path):
        (tmp_path / "digest.json").write_text("{", encoding="utf-8")
        run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
        [event] = _digest(tmp_path, 8)
        assert event["failed"] == "1"
        assert "集計が壊れ" in event["jobs"]
        assert _digest(tmp_path, 8, day=29) == []

    def test_cycle_records_each_result(self, tmp_path):
        _cycle(tmp_path, ["failed"] + ["ok"] * 18)
        [event] = _digest(tmp_path, 8)
        assert event["failed"] == "1"

    def test_digest_itself_is_not_an_error(self):
        assert run_cycle.severity_of({"event": "daily_digest"}) == "INFO"


def _policy(name):
    path = run_cycle.PROJECT_ROOT / f"scripts/monitoring/{name}"
    return json.loads(path.read_text(encoding="utf-8"))


def test_immediate_alert_matches_only_stopped_states():
    policy = _policy("mini-collector-halt-alert-policy.json")
    log_filter = policy["conditions"][0]["conditionMatchedLog"]["filter"]
    assert 'jsonPayload.event=("halted" OR "crashed" OR "aborted")' in log_filter
    assert 'NOT jsonPayload.reason=~"^manual"' in log_filter
    assert "severity" not in log_filter


def test_digest_alert_uses_only_fields_the_collector_sends(tmp_path):
    condition = _policy("mini-collector-digest-alert-policy.json")["conditions"][0]
    matched = condition["conditionMatchedLog"]
    assert 'jsonPayload.event="daily_digest"' in matched["filter"]
    run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
    [event] = _digest(tmp_path, 8)
    for key, extractor in matched["labelExtractors"].items():
        assert extractor == f"EXTRACT(jsonPayload.{key})"
        assert key in event


def test_each_stop_has_its_own_identity_and_reminders_share_it(tmp_path):
    _, first = _cycle(tmp_path, ["forbidden"])
    _, reminder = _cycle(tmp_path, [])
    assert first[-1]["since"] == reminder[-1]["since"]
    (tmp_path / "HALT").unlink()
    time.sleep(1.1)
    _, second = _cycle(tmp_path, ["forbidden"])
    assert second[-1]["since"] != first[-1]["since"]


def test_immediate_alert_separates_stops_by_labels():
    condition = _policy("mini-collector-halt-alert-policy.json")["conditions"][0]
    extractors = condition["conditionMatchedLog"]["labelExtractors"]
    assert set(extractors) == {"event", "reason", "since"}


def test_unreadable_scheduler_is_left_to_the_digest(tmp_path):
    def unreadable(job):
        raise ConnectionError("temporary")

    run, calls = _runner([])
    events = []
    run_cycle.run_cycle(
        run_cycle.select_jobs(_all_jobs()), tmp_path, run, events.append, unreadable
    )
    assert calls == []
    assert events[-1] == {"event": "interrupted", "error_type": "ConnectionError"}
    assert _digest(tmp_path, 8)[0]["failed"] == "1"


def test_scheduler_fetch_is_retried(monkeypatch):
    answers = iter([ConnectionError("temporary"), _all_jobs()])

    def fetch_once():
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(run_cycle, "_fetch_scheduler_jobs_once", fetch_once)
    monkeypatch.setattr(run_cycle.time, "sleep", lambda s: None)
    assert len(run_cycle.fetch_scheduler_jobs()) == len(_all_jobs())


@pytest.mark.parametrize(
    "content",
    [
        '{"last_date": null, "jobs": {"carewell-class01-task01": {}}}',
        '{"last_date": null, "jobs": [1]}',
    ],
)
def test_malformed_digest_state_is_discarded(tmp_path, content):
    (tmp_path / "digest.json").write_text(content, encoding="utf-8")
    assert "集計が壊れ" in _digest(tmp_path, 8)[0]["jobs"]


def test_digest_io_error_does_not_stop_the_cycle(tmp_path):
    (tmp_path / "digest.json.new").mkdir()
    calls, events = _cycle(tmp_path, ["forbidden"])
    assert len(calls) == 1
    assert events[-1]["event"] == "halted"
    assert _digest(tmp_path, 8) == []


def test_empty_halt_file_is_not_reported_as_running(tmp_path):
    (tmp_path / "HALT").touch()
    run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
    assert _digest(tmp_path, 8)[0]["halt"] == "理由なし"


def test_halt_removed_while_building_the_digest_is_not_a_crash(tmp_path, monkeypatch):
    run_cycle.record_for_digest(tmp_path, "carewell-class01-task02", "failed")
    # 存在確認の直後に、運用者が HALT を消した状態
    monkeypatch.setattr(run_cycle.Path, "exists", lambda self: True)
    assert _digest(tmp_path, 8)[0]["halt"] == "なし"


def test_digest_shows_why_each_job_failed_even_after_recovery(tmp_path):
    results = iter(
        [{"status": "failed", "outcome": "TIMEOUT"}, {"status": "maintenance"}]
    )
    run_cycle.run_cycle(
        run_cycle.select_jobs(_all_jobs()),
        tmp_path,
        lambda job, work_dir: next(results),
        lambda e: None,
    )
    run_cycle.record_for_digest(tmp_path, "carewell-class01-task01", "ok")
    jobs = _digest(tmp_path, 8)[0]["jobs"]
    assert jobs == "class01-task01×1 TIMEOUT, class01-task02×1 メンテナンス(未回復)"


def test_scheduler_check_raises_when_unreadable(monkeypatch):
    def unreadable():
        raise ConnectionError("temporary")

    monkeypatch.setattr(run_cycle, "fetch_scheduler_jobs", unreadable)
    with pytest.raises(ConnectionError):
        run_cycle._scheduler_still_paused({})


def test_scheduler_check_is_false_when_a_job_was_resumed(monkeypatch):
    jobs = _all_jobs()
    selected = run_cycle.select_jobs(jobs)[0]
    monkeypatch.setattr(run_cycle, "fetch_scheduler_jobs", lambda: jobs)
    assert run_cycle._scheduler_still_paused(selected)
    jobs[0]["state"] = "ENABLED"
    assert not run_cycle._scheduler_still_paused(selected)


def test_digest_is_sent_even_when_job_definitions_cannot_be_read(tmp_path, monkeypatch):
    events = []

    def unreadable():
        raise ConnectionError("temporary")

    logger = MagicMock()
    logger.log_struct.side_effect = lambda payload, severity: events.append(
        payload["event"]
    )
    client = MagicMock()
    client.return_value.logger.return_value = logger
    monkeypatch.setattr("google.cloud.logging.Client", client)
    monkeypatch.setattr(run_cycle, "fetch_scheduler_jobs", unreadable)
    monkeypatch.setattr(run_cycle, "child_env", lambda home: {})
    monkeypatch.setattr(run_cycle.signal, "signal", lambda *args: None)
    monkeypatch.setattr(
        run_cycle,
        "send_daily_digest",
        lambda work_dir, emit, now: emit({"event": "daily_digest"}),
    )
    monkeypatch.setattr(sys, "argv", ["run_cycle", "--work-dir", str(tmp_path)])
    with pytest.raises(ConnectionError):
        run_cycle.main()
    assert events == ["daily_digest", "crashed"]


def test_halted_record_carries_every_label_and_the_reason(tmp_path):
    condition = _policy("mini-collector-halt-alert-policy.json")["conditions"][0]
    labels = set(condition["conditionMatchedLog"]["labelExtractors"])
    _, events = _cycle(tmp_path, ["forbidden"])
    assert events[-1]["reason"] == "portal_forbidden"
    assert labels <= set(events[-1])
    (tmp_path / "HALT").write_text("manual\n", encoding="utf-8")
    _, events = _cycle(tmp_path, [])
    assert events[-1]["reason"].startswith("manual")


def test_interrupted_cycle_is_a_problem_for_the_status_script():
    events = [
        {"timestamp": f"2026-12-26T00:00:0{i}Z", "jsonPayload": {"event": name}}
        for i, name in enumerate(["result", "interrupted"])
    ]
    assert "interrupted" in status.local_problem(events, ["MINI"])
