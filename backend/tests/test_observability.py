"""真实日志格式化、异常链与协程上下文隔离测试，不替换业务依赖。"""
import asyncio
import io
import json
import logging
import unittest

from app.core.errors import ModelError
from app.core.observability import JsonLogFormatter, log_context, log_event, log_stage


class ObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.stream = io.StringIO()
        self.logger = logging.getLogger("app.execution")
        self.previous_level = self.logger.level
        self.previous_propagate = self.logger.propagate
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        self.handler = logging.StreamHandler(self.stream)
        self.handler.setFormatter(JsonLogFormatter())
        self.logger.addHandler(self.handler)

    def tearDown(self):
        self.logger.removeHandler(self.handler)
        self.logger.setLevel(self.previous_level)
        self.logger.propagate = self.previous_propagate
        self.handler.close()

    def events(self):
        return [json.loads(line) for line in self.stream.getvalue().splitlines()]

    def test_concurrent_tasks_and_thread_keep_separate_identity(self):
        async def operation(run_id):
            with log_context(run_id=run_id):
                await asyncio.sleep(0)
                with log_stage("model_call", round_number=1):
                    await asyncio.to_thread(log_event, "thread_operation")

        async def run():
            await asyncio.gather(operation("task-a"), operation("task-b"))

        asyncio.run(run())
        log_event("outside")
        events = self.events()
        for run_id in ("task-a", "task-b"):
            matching = [e for e in events if e.get("run_id") == run_id]
            self.assertEqual([e["event"] for e in matching], ["started", "thread_operation", "completed"])
            self.assertTrue(all(e["stage"] == "model_call" for e in matching))
        self.assertNotIn("run_id", events[-1])
        self.assertNotIn("stage", events[-1])

    def test_exception_chain_has_locations_without_sensitive_messages(self):
        sensitive = "Authorization=Bearer private-test-value; SQL parameters=private-business-value"
        try:
            with log_context(run_id="task-error"):
                with log_stage("model_call", round_number=2):
                    try:
                        int(sensitive)
                    except ValueError as exc:
                        raise ModelError("模型响应格式错误", error_code="MODEL_RESPONSE_INVALID") from exc
        except ModelError:
            pass
        failure = self.events()[-1]
        self.assertEqual(failure["event"], "failed")
        self.assertEqual(failure["error_code"], "MODEL_RESPONSE_INVALID")
        self.assertEqual([e["type"] for e in failure["exception_chain"]], ["ModelError", "ValueError"])
        self.assertTrue(all(e["frames"] for e in failure["exception_chain"]))
        self.assertNotIn("private-test-value", self.stream.getvalue())
        self.assertNotIn("private-business-value", self.stream.getvalue())
        self.assertGreaterEqual(failure["duration_ms"], 0)

    def test_unapproved_payload_fields_are_not_logged(self):
        log_event("metadata_only", run_id="task-safe", prompt="private-prompt", api_key="private-key",
                  request_headers={"Authorization": "private-header"}, sql_parameters="private-sql")
        output = self.stream.getvalue()
        self.assertNotIn("private-", output)
        self.assertEqual(self.events()[0]["run_id"], "task-safe")

    def test_cancellation_is_not_reported_as_success(self):
        with self.assertRaises(asyncio.CancelledError):
            with log_stage("tool_call", tool="calculate"):
                raise asyncio.CancelledError()
        self.assertEqual([e["event"] for e in self.events()], ["started", "cancelled"])
