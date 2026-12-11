import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch
from datetime import datetime

from app import CST, display_model_usage
import app


class DisplayModelUsageTest(unittest.TestCase):
    def test_today_uses_current_scan_totals(self):
        today = datetime.now(CST).strftime("%Y-%m-%d")
        saved = {today: {"stale-model": 1}}
        current = {today: {"live-model": 42}}

        self.assertEqual({"live-model": 42}, display_model_usage(today, saved, current))

    def test_historical_day_keeps_saved_snapshot(self):
        day = "2000-01-01"
        saved = {day: {"saved-model": 10}}
        current = {day: {"reparsed-model": 20}}

        self.assertEqual({"saved-model": 10}, display_model_usage(day, saved, current))


class SummaryDateRangeTest(unittest.TestCase):
    def test_summary_includes_current_day(self):
        today = datetime.now(CST).strftime("%Y-%m-%d")
        daily = {today: app.empty_day()}
        daily[today]["codex_input"] = 500
        daily[today]["codex_cache_read"] = 100

        summary = app.build_summary(daily, total_sessions=1)

        self.assertEqual(today, summary["cutoff_date"])
        self.assertEqual(400, summary["total_input"])
        self.assertEqual(100, summary["total_cache_read"])


class CodexTokenAccountingTest(unittest.TestCase):
    def parse(self, entries):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            path.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
            return app.parse_codex_file(path)

    def event(self, ts, last, cumulative=None):
        info = {"last_token_usage": last}
        if cumulative is not None:
            info["total_token_usage"] = cumulative
        return {"type": "event_msg", "timestamp": ts,
                "payload": {"type": "token_count", "info": info}}

    def usage(self, inp=100, out=20, cached=80, reasoning=5):
        return {"input_tokens": inp, "output_tokens": out,
                "cached_input_tokens": cached, "reasoning_output_tokens": reasoning,
                "total_tokens": inp + out}

    def test_repeated_snapshots_are_ignored_but_identical_new_requests_count(self):
        ts = "2026-11-12T01:00:00Z"
        last = self.usage()
        baseline = self.usage(1000, 200, 800, 50)
        grown = {key: value + last[key] for key, value in baseline.items()}
        entries = [
            {"type": "turn_context", "timestamp": ts,
             "payload": {"model": "test-model", "turn_id": "turn"}},
            {"type": "event_msg", "timestamp": ts,
             "payload": {"type": "user_message", "message": "\u8bf7\u68c0\u67e5"}},
            self.event(ts, last, baseline), self.event(ts, last, baseline),
            {"type": "event_msg", "timestamp": ts,
             "payload": {"type": "token_count", "info": None}},
            self.event(ts, last, baseline),
            self.event(ts, last, grown),
            self.event(ts, {"total_tokens": 999}, grown),
        ]
        data = self.parse(entries)
        row = data["days"]["2026-11-12"]
        self.assertEqual(240, row["codex_total"])
        self.assertEqual(200, row["codex_input"])
        self.assertEqual(160, row["codex_cache_read"])
        self.assertEqual(40, row["codex_output"])
        self.assertEqual({"test-model": 240}, data["model_totals"]["2026-11-12"])
        self.assertEqual(200, data["prompts"][0]["input"])
        self.assertEqual(40, data["prompts"][0]["output"])

    def test_cumulative_delta_takes_priority_over_stale_last_usage(self):
        ts = "2026-11-12T01:00:00Z"
        last = self.usage()
        grown = {key: value * 3 for key, value in last.items()}
        data = self.parse([self.event(ts, last, last), self.event(ts, last, grown)])
        self.assertEqual(360, data["days"]["2026-11-12"]["codex_total"])

    def test_midnight_and_excluded_dates_preserve_cumulative_baseline(self):
        first = self.usage()
        second = {key: value * 2 for key, value in first.items()}
        third = {key: value * 3 for key, value in first.items()}
        data = self.parse([
            self.event("2026-10-05T15:59:00Z", first, first),
            self.event("2026-10-05T16:00:00Z", first, second),
            self.event("2026-10-06T16:00:00Z", first, second),
            self.event("2026-10-06T16:01:00Z", first, third),
        ])
        self.assertEqual({"2026-10-06", "2026-10-07"}, set(data["days"]))
        self.assertEqual(120, data["days"]["2026-10-06"]["codex_total"])
        self.assertEqual(120, data["days"]["2026-10-07"]["codex_total"])

    def test_old_logs_and_cumulative_reset_use_last_request(self):
        ts = "2026-11-12T01:00:00Z"
        last = self.usage()
        data = self.parse([
            self.event(ts, last, self.usage(1000, 200, 800, 50)),
            self.event(ts, last, last),
            self.event(ts, last),
        ])
        self.assertEqual(360, data["days"]["2026-11-12"]["codex_total"])

    def test_purged_excluded_dates_do_not_reappear_as_a_cumulative_jump(self):
        last = self.usage()
        data = self.parse([
            self.event("2026-09-30T01:00:00Z", last, last),
            self.event("2026-10-06T01:00:00Z", last, self.usage(10000, 2000, 8000, 500)),
        ])
        self.assertEqual(120, data["days"]["2026-10-06"]["codex_total"])

    def test_cache_and_reasoning_are_subsets_of_input_and_output(self):
        row = app.empty_day()
        row.update(codex_input=100, codex_output=20, codex_cache_read=80,
                   codex_reasoning=5)
        summary = app.build_summary({"2026-11-12": row}, total_sessions=1)
        self.assertEqual(20, summary["codex_input"])
        self.assertEqual(20, summary["codex_output"])
        saved = app.format_daily_usage_rows("2026-11-12", row)[1]
        self.assertTrue(saved.endswith("| 120 |  |\n"))


class PromptContentTest(unittest.TestCase):
    def test_export_hides_credentials_and_preserves_surrounding_question(self):
        token = "glpat-" + "a" * 24
        question = f"这个 token {token} 可以使用吗？"
        self.assertEqual("这个 token [凭据已隐藏] 可以使用吗？", app.redact_prompt_secrets(question))
        self.assertEqual("如何配置 API key？", app.redact_prompt_secrets("如何配置 API key？"))

    def test_dispatch_templates_and_user_quotes(self):
        tasks = (
            "You are running as a local coding agent for a Multica workspace.\n"
            "Your assigned issue ID is: abc\nmultica issue get abc --output json",
            "You are running as a local coding agent for a Multica workspace.\n"
            "Your assigned issue ID is: abc\n[NEW COMMENT] 请继续",
            "身份：你是这一轮审核里的界面会话，本次运行的编号是 run-123。\n目标：复审。\n规则：先读 task-ui.json。",
            "身份：FSU 代码开发与自审 agent 的开发实现者。\n"
            "本阶段任务说明文件：D:\\fsu-test\\multica-shell-trial\\chain\\FE-260\\coding\\task.json",
            "身份：FSU 开发计划修订者。\n本次修订任务文件是 D:\\fsu-test\\multica-shell-trial\\chain\\FE-260\\plan\\task.json",
            "上一次调用因为模型服务或网络故障中断了（stream disconnected），任务还没做完。请接着本会话已有的进度继续。",
            "设计已受理：80 条测试用例。sourceText 已列出断言。现在按 role.md 和 card.md 编卡，运行 selfCheck。",
            "校验未通过，结果见下。只改指出的问题，重新自检通过后再输出回执；已经做过的界面操作不要重做。",
        )
        for task in tasks:
            with self.subTest(task=task[:50]):
                self.assertTrue(app.is_automated_agent_prompt(task))
                self.assertFalse(app.is_automated_agent_prompt("帮我检查下面的提示词：\n" + task))
        for question in (
            "我是直接通过工作流来做各个agent的衔接，我看它有很多子任务，是怎么衔接流程的？",
            "再做 FS3X-18232", "继续", "Please review this change. 为什么这样改？",
            "你再复核下面的审核意见：\n" + "必须修改这个问题。\n" * 100,
        ):
            self.assertFalse(app.is_automated_agent_prompt(question))

    def test_codex_subagent_history_is_hidden_without_losing_usage(self):
        ts = "2026-12-10T01:00:00Z"
        question = "现在有个任务，需要整理测试用例和自动化脚本"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.jsonl"
            for source, cwd, expected in (
                ("vscode", "D:/project", [question]),
                ("exec", "D:/project", [question]),
                ("exec", "D:/fsu-test/schema-probe", []),
                ({"subagent": {"thread_spawn": {"depth": 1}}}, "D:/project", []),
            ):
                records = [
                    {"type": "session_meta", "payload": {"source": source, "cwd": cwd}},
                    {"type": "event_msg", "timestamp": ts,
                     "payload": {"type": "user_message", "message": question}},
                    {"type": "event_msg", "timestamp": ts, "payload": {
                        "type": "token_count", "info": {"last_token_usage": {
                            "input_tokens": 100, "output_tokens": 20}}}},
                ]
                path.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
                parsed = app.parse_codex_file(path)
                self.assertEqual(expected, [r["text"] for r in parsed["prompts"]])
                self.assertEqual(120, parsed["days"]["2026-12-10"]["codex_total"])

    def test_agent_dispatch_detection_preserves_user_discussions(self):
        for role in ("编卡", "拆分步骤", "审卡"):
            task = (f"身份：你是 FSU {role} agent，本次运行的编号是 run-123。\n"
                    "目标：完成本轮任务。\n规则：先读 task.json。")
            self.assertTrue(app.is_automated_agent_prompt(task))
        for text in (None, "", "我要开发一个 agent 来做这个工作",
                     "身份：你是 FSU agent，帮我设计提示词",
                     "请检查这个任务：\n身份：你是 FSU agent，本次运行的编号是 run-123。\n目标：检查\n规则：先读文件"):
            self.assertFalse(app.is_automated_agent_prompt(text))

    def test_codex_cleans_both_ide_headers(self):
        for header in ("My request", "My request for Codex"):
            raw = "# Context from my IDE setup:\n## Active file: SKILL.md\n## " + header + ":\n请修复页面"
            self.assertEqual("请修复页面", app.codex_question_text({"message": raw}))

    def test_codex_hides_automated_tasks_and_question_replies(self):
        for raw in (
            "taskId=E-20261106；module=general-chart-designer-V2；run=123；阶段=E；角色=codex。只执行本阶段",
            "你是 Codex 实施者。阶段 A，模块 chart，run 123。",
            '<send_user_message_question_reply>自动回执</send_user_message_question_reply>',
        ):
            self.assertIsNone(app.codex_question_text({"message": raw}))
        self.assertEqual("请检查 taskId=123 的任务", app.codex_question_text({"message": "请检查 taskId=123 的任务"}))

    def test_stats_preserve_full_question_on_initial_and_cached_load(self):
        question = "\u5b8c\u6574\u95ee\u9898\n" * 200 + '<script>literal text</script>'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            entry = {"type": "event_msg", "timestamp": "2026-09-30T01:00:00Z",
                     "payload": {"type": "user_message", "message": question}}
            (source / "session.jsonl").write_text(json.dumps(entry) + "\n", encoding="utf-8")
            task = "身份：你是 FSU 编卡 agent，本次运行的编号是 run-123。\n目标：编卡。\n规则：先读 task.json。"
            agent_entry = dict(entry, payload={"type": "user_message", "message": task})
            (source / "agent.jsonl").write_text(json.dumps(agent_entry) + "\n", encoding="utf-8")
            claude_source = root / "claude"
            claude_source.mkdir()
            claude_entry = {"type": "user", "timestamp": entry["timestamp"], "uuid": "agent",
                            "message": {"content": task}}
            (claude_source / "agent.jsonl").write_text(json.dumps(claude_entry) + "\n", encoding="utf-8")
            settings = {
                "CLAUDE_DIR": str(claude_source), "CODEX_DIR": str(source),
                "CLAUDE_ARCHIVE_DIR": str(root / "no-claude-archive"),
                "CODEX_ARCHIVE_DIR": str(root / "archive"),
                "REMOTE_ARCHIVE_DIR": str(root / "no-remote"),
                "CACHE_PATH": str(root / "cache.json"),
                "USAGE_MD": str(root / "use.md"), "MODEL_MD": str(root / "model.md"),
                "DASHBOARD_MD": str(root / "dashboard.md"),
                "PROMPTS_DIR": str(root / "prompts"),
            }
            with patch.multiple(app, **settings), patch.object(app, "sync_remote_logs", return_value=None):
                client = app.app.test_client()
                for _ in range(2):
                    response = client.get("/api/stats")
                    self.assertEqual(200, response.status_code)
                    self.assertEqual([question], [p["text"] for p in response.json["prompts"]])


class ClaudeLogCopiesTest(unittest.TestCase):
    def test_worktree_copies_only_count_the_longest_shared_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for project, content in (
                ("original", b'{"id":1}\n'),
                ("worktree", b'{"id":1}\n{"id":2}\n'),
                ("other", b'{"id":3}\n'),
            ):
                path = Path(tmp) / project / "session.jsonl"
                path.parent.mkdir()
                path.write_bytes(content)
                paths.append(path)

            self.assertEqual(set(paths[1:]), set(app.unique_claude_logs(paths)))


class ExcludedDatesTest(unittest.TestCase):
    def test_archive_and_stats_exclude_dates_in_local_timezone(self):
        def user(ts, uuid):
            return {"type": "user", "timestamp": ts, "uuid": uuid,
                    "message": {"content": "\u6d4b\u8bd5\u63d0\u95ee"}}

        def assistant(ts, uuid):
            return {"type": "assistant", "timestamp": ts, "parentUuid": uuid,
                    "message": {"id": uuid, "model": "test-model",
                                "usage": {"input_tokens": 10, "output_tokens": 20}}}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            # UTC boundaries must be interpreted as China Standard Time.
            timestamps = ["2026-09-30T15:59:00Z", "2026-09-30T16:00:00Z",
                          "2026-10-05T15:59:00Z", "2026-10-05T16:00:00Z"]
            entries = [entry for i, ts in enumerate(timestamps)
                       for entry in (user(ts, str(i)), assistant(ts, str(i)))]
            entries.append({"type": "file-history-snapshot",
                            "snapshot": {"timestamp": timestamps[1]}})
            log = source / "session.jsonl"
            log.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
            settings = {
                "CLAUDE_DIR": str(source), "CODEX_DIR": str(root / "no-codex"),
                "CLAUDE_ARCHIVE_DIR": str(root / "archive"),
                "CODEX_ARCHIVE_DIR": str(root / "no-codex-archive"),
                "REMOTE_ARCHIVE_DIR": str(root / "no-remote"),
                "CACHE_PATH": str(root / "cache.json"),
                "USAGE_MD": str(root / "use.md"), "MODEL_MD": str(root / "model.md"),
                "DASHBOARD_MD": str(root / "dashboard.md"),
                "PROMPTS_DIR": str(root / "prompts"),
            }
            with patch.multiple(app, **settings), patch.object(app, "sync_remote_logs", return_value=None):
                for _ in range(2):
                    data = app.load_data()
                    self.assertEqual({"2026-09-30", "2026-10-06"},
                                     {row["date"] for row in data["daily"]})
                    self.assertEqual(2, len(data["prompts"]))
                    self.assertEqual(20, sum(row["input"] for row in data["daily"]))
                    self.assertEqual(40, sum(row["output"] for row in data["daily"]))
                archived = list(app.filtered_log_lines(root / "archive" / "session.jsonl"))
                self.assertEqual(4, len(archived))
                self.assertEqual(4, len((root / "archive" / "session.jsonl").read_text().splitlines()))
                for day in app.EXCLUDED_DATES:
                    self.assertFalse((root / "prompts" / day).exists())
                    self.assertNotIn(day, (root / "use.md").read_text(encoding="utf-8"))
                    self.assertNotIn(day, (root / "model.md").read_text(encoding="utf-8"))

    def test_codex_prompt_and_tokens_on_excluded_date_are_removed(self):
        entries = []
        for ts in ("2026-10-05T15:59:00Z", "2026-10-05T16:00:00Z"):
            entries.extend([
                {"type": "turn_context", "timestamp": ts,
                 "payload": {"turn_id": ts, "model": "test-model"}},
                {"type": "event_msg", "timestamp": ts,
                 "payload": {"type": "user_message", "message": "\u6d4b\u8bd5\u63d0\u95ee"}},
                {"type": "event_msg", "timestamp": ts,
                 "payload": {"type": "token_count", "info": {"last_token_usage": {
                     "input_tokens": 10, "output_tokens": 20, "total_tokens": 30}}}},
            ])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "codex.jsonl"
            path.write_text("\n".join(json.dumps(e) for e in entries), encoding="utf-8")
            data = app.parse_codex_file(path)
            self.assertEqual({"2026-10-06"}, set(data["days"]))
            self.assertEqual(1, len(data["prompts"]))
            self.assertEqual(10, data["days"]["2026-10-06"]["codex_input"])
            self.assertEqual({"2026-10-06": {"test-model": 30}}, data["model_totals"])


if __name__ == "__main__":
    unittest.main()
