import asyncio
import json
import time
import unittest
from unittest.mock import Mock, patch

from aiohttp import ClientTimeout, web
from aiohttp.test_utils import TestServer

from core.http.client import (
    DEFAULT_HTTP_RETRIES,
    MAX_LOG_BODY_CHARS,
    HttpPolicy,
    HttpResponse,
    _scrub_secrets,
    http_request,
    mask_body,
    mask_headers,
    mask_url,
)


class _ServerCase(unittest.IsolatedAsyncioTestCase):

    async def _start(self, handler):
        app = web.Application()
        app.router.add_route('*', '/{tail:.*}', handler)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addCleanup(self.server.close)
        self.monitoring_patcher = patch("core.http.client.monitoring")
        self.monitoring = self.monitoring_patcher.start()
        self.addCleanup(self.monitoring_patcher.stop)

    async def _call(self, **kwargs):
        url = kwargs.pop("url", None) or str(self.server.make_url("/target"))
        return await http_request(
            method=kwargs.pop("method", "POST"),
            url=url,
            integration_name=kwargs.pop("integration_name", "test_integration"),
            app_name="test_app",
            **kwargs,
        )

    async def _start_with_log_capture(self, handler=None):
        async def default_handler(request):
            return web.json_response({"answer": 42})

        await self._start(handler or default_handler)
        self.log_patcher = patch("core.http.client.log")
        self.mock_log = self.log_patcher.start()
        self.addCleanup(self.log_patcher.stop)

    def _logged_params(self, key_name):
        return [
            c.kwargs["params"] for c in self.mock_log.call_args_list
            if c.kwargs.get("params", {}).get("key_name") == key_name
        ]


class HttpRetryTest(_ServerCase):

    async def test_success_first_attempt(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start(handler)
        result = await self._call(json={"q": 1})

        self.assertIsInstance(result, HttpResponse)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.data, {"ok": True})
        self.assertTrue(result.is_ok)
        self.monitoring.counter_req_out_success.assert_called_once_with("test_app", "test_integration")
        self.monitoring.counter_req_out_error.assert_not_called()

    async def test_retry_then_success(self):
        calls = []

        async def handler(request):
            calls.append(1)
            if len(calls) == 1:
                return web.json_response({"title": "err"}, status=500)
            return web.json_response({"ok": True})

        await self._start(handler)
        result = await self._call()

        self.assertEqual(result.status, 200)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(calls), 2)
        self.monitoring.counter_req_out_success.assert_called_once()
        self.monitoring.counter_req_out_error.assert_not_called()

    async def test_all_attempts_fail_single_error_metric(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        result = await self._call()

        self.assertEqual(len(calls), DEFAULT_HTTP_RETRIES)
        self.assertEqual(result.attempts, DEFAULT_HTTP_RETRIES)
        self.assertEqual(result.status, 500)
        self.assertEqual(result.data, {"title": "err"})
        self.assertEqual(result.error_type, "http_500")
        self.assertFalse(result.is_ok)
        self.monitoring.counter_req_out_error.assert_called_once_with("test_app", "test_integration")
        self.monitoring.counter_req_out_success.assert_not_called()
        self.assertEqual(self.monitoring.counter_req_out_retry.call_count, DEFAULT_HTTP_RETRIES - 1)
        for call in self.monitoring.counter_req_out_retry.call_args_list:
            self.assertEqual(call.args, ("test_app", "test_integration", "http_500"))
        self.assertEqual(self.monitoring.sampling_http_response_time.call_count, DEFAULT_HTTP_RETRIES)

    async def test_unreachable_host_error_metric(self):
        app = web.Application()
        server = TestServer(app)
        await server.start_server()
        url = str(server.make_url("/unreachable"))
        await server.close()

        self.monitoring_patcher = patch("core.http.client.monitoring")
        self.monitoring = self.monitoring_patcher.start()
        self.addCleanup(self.monitoring_patcher.stop)

        result = await http_request(
            "POST", url, "test_integration",
            app_name="test_app", retries=1, timeout=1,
        )
        self.assertFalse(result.is_ok)
        self.assertEqual(result.attempts, 1)
        self.assertIn(result.status, (503, 504))
        self.assertIn(result.error_type, ("connection", "timeout"))
        self.monitoring.counter_req_out_error.assert_called_once_with("test_app", "test_integration")

    async def test_timeout_returns_504_and_retries(self):
        calls = []

        async def handler(request):
            calls.append(1)
            await asyncio.sleep(1)
            return web.json_response({"ok": True})

        await self._start(handler)
        result = await self._call(timeout=0.05)

        self.assertEqual(result.status, 504)
        self.assertEqual(result.error_type, "timeout")
        self.assertEqual(result.attempts, DEFAULT_HTTP_RETRIES)
        self.monitoring.counter_req_out_error.assert_called_once()
        self.assertEqual(self.monitoring.sampling_http_response_time.call_count, DEFAULT_HTTP_RETRIES)

    async def test_default_policy_makes_three_attempts(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        result = await self._call()

        self.assertEqual(len(calls), DEFAULT_HTTP_RETRIES)
        self.assertEqual(result.attempts, DEFAULT_HTTP_RETRIES)


class HttpLoggingTest(_ServerCase):

    async def test_logs_before_send_and_after_response(self):
        await self._start_with_log_capture()
        await self._call(json={"secret_field": "x"}, headers={"X-Req": "1"})

        outgoing = self._logged_params("sent_http_request")
        incoming = self._logged_params("got_http_response")
        self.assertEqual(len(outgoing), 1)
        self.assertEqual(len(incoming), 1)

        for params in (outgoing[0], incoming[0]):
            self.assertEqual(params["integration_name"], "test_integration")
            self.assertEqual(params["method"], "POST")
            self.assertIn("/target", params["url"])
            self.assertEqual(params["attempt"], 1)

        self.assertIn("json", outgoing[0])
        self.assertIn("headers", outgoing[0])
        self.assertEqual(incoming[0]["status"], 200)
        self.assertEqual(incoming[0]["body"], {"answer": 42})

    async def test_sensitive_headers_masked(self):
        await self._start_with_log_capture()
        await self._call(headers={"Authorization": "Bearer super-secret", "X-Trace": "keep"})

        outgoing = self._logged_params("sent_http_request")[0]
        self.assertEqual(outgoing["headers"]["Authorization"], "***")
        self.assertEqual(outgoing["headers"]["X-Trace"], "keep")

    async def test_error_logged_on_failed_status(self):
        async def handler(request):
            return web.json_response({"title": "oops"}, status=500)

        await self._start_with_log_capture(handler)
        await self._call(retries=1)

        incoming = self._logged_params("got_http_response")
        self.assertEqual(len(incoming), 1)
        self.assertEqual(incoming[0]["status"], 500)


class HttpPolicyTest(_ServerCase):

    async def test_growing_timeout(self):
        calls = []

        async def handler(request):
            calls.append(1)
            await asyncio.sleep(0.25)
            return web.json_response({"ok": True})

        await self._start(handler)
        policy = HttpPolicy(initial_timeout=0.1, timeout_step=0.4, retries=3)
        result = await self._call(policy=policy)

        self.assertEqual(result.status, 200)
        self.assertEqual(result.attempts, 2)
        self.monitoring.counter_http_error.assert_any_call("test_app", "test_integration", "timeout")
        self.monitoring.counter_req_out_retry.assert_called_once_with("test_app", "test_integration", "timeout")
        self.monitoring.counter_req_out_success.assert_called_once()

    async def test_error_retry_budget_for_retryable_status(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "too many"}, status=429)

        await self._start(handler)
        policy = HttpPolicy(retries=5, http_error_retries=1, error_retry_statuses=frozenset({429}))
        result = await self._call(policy=policy)

        # первая попытка + 1 повтор по 429, общий бюджет retries=5 не выработан
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.status, 429)
        self.monitoring.counter_http_error.assert_any_call("test_app", "test_integration", "http_429")
        self.monitoring.counter_req_out_error.assert_called_once()

    async def test_404_not_retried(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "not found"}, status=404)

        await self._start(handler)
        result = await self._call()

        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.status, 404)
        self.assertEqual(result.error_type, "http_404")
        self.assertEqual(result.data, {"title": "not found"})
        self.monitoring.counter_req_out_error.assert_called_once()

    async def test_deterministic_4xx_not_retried_by_default(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "bad request"}, status=400)

        await self._start(handler)
        result = await self._call()

        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result.error_type, "http_400")
        self.monitoring.counter_req_out_retry.assert_not_called()

    async def test_parse_error_metric_keeps_success_status(self):
        async def handler(request):
            return web.Response(text="<html>not json</html>", content_type="application/json")

        await self._start(handler)
        result = await self._call()

        self.assertEqual(result.status, 200)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.data, "<html>not json</html>")
        self.monitoring.counter_http_error.assert_any_call("test_app", "test_integration", "parse")
        self.monitoring.counter_req_out_success.assert_called_once()

    async def test_parse_and_status_error_counted_once(self):
        async def handler(request):
            return web.Response(text="<html>not json</html>", status=500, content_type="application/json")

        await self._start(handler)
        await self._call(retries=1)

        self.monitoring.counter_http_error.assert_called_once_with("test_app", "test_integration", "http_500")

    async def test_final_data_matches_last_attempt(self):
        calls = []

        async def handler(request):
            calls.append(1)
            if len(calls) == 1:
                return web.json_response({"from": "attempt1"}, status=500)
            await asyncio.sleep(0.3)
            return web.json_response({"ok": True})

        await self._start(handler)
        policy = HttpPolicy(timeout=0.05, retries=2)
        result = await self._call(policy=policy)

        self.assertEqual(result.status, 504)
        self.assertEqual(result.error_type, "timeout")
        self.assertIsNone(result.data)

    async def test_cancelled_during_retry_delay_counts_error(self):
        async def handler(request):
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        policy = HttpPolicy(timeout=0.5, retries=3, retry_delay=1)
        task = asyncio.create_task(self._call(policy=policy))
        await asyncio.sleep(0.2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.monitoring.counter_req_out_error.assert_called_once_with("test_app", "test_integration")
        self.monitoring.counter_req_out_success.assert_not_called()

    async def test_client_timeout_object_accepted(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start(handler)
        result = await self._call(timeout=ClientTimeout(total=1))

        self.assertEqual(result.status, 200)
        self.assertEqual(result.attempts, 1)

    async def test_log_failure_does_not_affect_outcome(self):
        # сбой маскирования/логирования не должен превращать успешный ответ
        # в unexpected-ретрай или уносить REQ_OUT-метрику
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"ok": True})

        await self._start(handler)
        with patch("core.http.client.mask_headers", side_effect=RuntimeError("log boom")):
            result = await self._call(json={"q": 1})

        self.assertEqual(result.status, 200)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.monitoring.counter_req_out_success.assert_called_once_with("test_app", "test_integration")
        self.monitoring.counter_req_out_error.assert_not_called()
        self.monitoring.counter_http_error.assert_not_called()

    async def test_deadline_during_retry_delay_no_retry_metric(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        policy = HttpPolicy(timeout=0.05, retries=3, retry_delay=0.45, total_deadline=0.5)
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.monitoring.counter_req_out_retry.assert_not_called()
        self.monitoring.counter_req_out_error.assert_called_once_with("test_app", "test_integration")

    async def test_response_time_histogram(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start(handler)
        await self._call()

        self.monitoring.sampling_http_response_time.assert_called_once()
        args = self.monitoring.sampling_http_response_time.call_args.args
        self.assertEqual(args[:2], ("test_app", "test_integration"))
        self.assertTrue(0 <= args[2] < 5, f"unexpected duration {args[2]}")

    async def test_retry_statuses_whitelist_skips_other_statuses(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "bad"}, status=500)

        await self._start(handler)
        policy = HttpPolicy(retries=3, retry_statuses=frozenset({503}))
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)

    async def test_retry_statuses_whitelist_retries_listed(self):
        calls = []

        async def handler(request):
            calls.append(1)
            if len(calls) < 3:
                return web.json_response({"title": "unavailable"}, status=503)
            return web.json_response({"ok": True})

        await self._start(handler)
        policy = HttpPolicy(retries=3, retry_statuses=frozenset({503}))
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 3)
        self.assertEqual(result.status, 200)

    async def test_whitelist_still_retries_network_errors(self):
        async def handler(request):
            await asyncio.sleep(1)
            return web.json_response({"ok": True})

        await self._start(handler)
        policy = HttpPolicy(initial_timeout=0.05, retries=2, retry_statuses=frozenset({503}))
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.error_type, "timeout")
        self.monitoring.counter_req_out_retry.assert_called_once_with("test_app", "test_integration", "timeout")

    async def test_retry_delay_between_attempts(self):
        async def handler(request):
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        policy = HttpPolicy(timeout=0.5, retries=3, retry_delay=0.05)
        started = time.monotonic()
        result = await self._call(policy=policy)
        elapsed = time.monotonic() - started

        self.assertEqual(result.attempts, 3)
        self.assertGreaterEqual(elapsed, 0.1)

    def test_policy_from_dict(self):
        policy = HttpPolicy.from_dict({
            "initial_timeout": 0.5,
            "timeout_step": 0.2,
            "retries": 3,
            "total_deadline": 4.0,
            "http_error_retries": 2,
            "error_retry_statuses": ["429"],
            "no_retry_statuses": 418,
        })
        self.assertEqual(policy.attempt_timeout(1), 0.5)
        self.assertEqual(policy.attempt_timeout(3), 0.9)
        self.assertEqual(policy.total_deadline, 4.0)
        self.assertEqual(policy.retry_delay, 0.0)
        self.assertIsNone(policy.retry_statuses)
        self.assertEqual(policy.error_retry_statuses, frozenset({429}))
        self.assertEqual(policy.no_retry_statuses, frozenset({418}))

    def test_policy_validate_rejects_bad_timeouts(self):
        with self.assertRaises(ValueError):
            HttpPolicy(timeout=0).validate()
        with self.assertRaises(ValueError):
            HttpPolicy(initial_timeout=-1).validate()
        with self.assertRaises(ValueError):
            HttpPolicy(total_deadline=0).validate()

    async def test_total_deadline_stops_retries(self):
        calls = []

        async def handler(request):
            calls.append(1)
            await asyncio.sleep(0.3)
            return web.json_response({"ok": True})

        await self._start(handler)
        policy = HttpPolicy(timeout=5, total_deadline=0.1, retries=3)
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 1)
        self.assertEqual(result.status, 504)
        self.monitoring.counter_req_out_retry.assert_not_called()

    async def test_deadline_exhausted_before_first_attempt(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"ok": True})

        await self._start(handler)
        policy = HttpPolicy(retries=3, total_deadline=0.02)
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 0)
        self.assertEqual(result.status, 504)
        self.assertEqual(result.error_type, "deadline")
        self.assertFalse(result.is_ok)
        self.assertEqual(len(calls), 0)
        self.monitoring.counter_req_out_error.assert_called_once_with("test_app", "test_integration")
        self.monitoring.counter_http_error.assert_not_called()
        self.monitoring.counter_req_out_retry.assert_not_called()

    async def test_http_error_retries_applies_without_status_list(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        policy = HttpPolicy(retries=5, http_error_retries=1)
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 2)
        self.assertEqual(len(calls), 2)

    async def test_retries_below_one_raises(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start(handler)
        with self.assertRaises(ValueError):
            await self._call(retries=0)

    async def test_validate_caps_retries_and_delay(self):
        with self.assertRaises(ValueError):
            HttpPolicy(retries=100000).validate()
        with self.assertRaises(ValueError):
            HttpPolicy(retry_delay=-5).validate()
        with self.assertRaises(ValueError):
            HttpPolicy(http_error_retries=-1).validate()
        with self.assertRaises(ValueError):
            HttpPolicy(retry_statuses=frozenset({999})).validate()

    async def test_no_retry_statuses_breaks_immediately(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        policy = HttpPolicy(retries=3, no_retry_statuses=frozenset({500}))
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)

    async def test_no_retry_statuses_does_not_suppress_network_retries(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start(handler)
        policy = HttpPolicy(retries=3, no_retry_statuses=frozenset({503}))
        result = await self._call(url="http://127.0.0.1:1/target", policy=policy)

        self.assertEqual(result.attempts, 3)
        self.assertIn(result.error_type, ("connection", "timeout"))

    async def test_retry_delay_not_fitting_deadline_breaks(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "err"}, status=500)

        await self._start(handler)
        policy = HttpPolicy(timeout=0.05, retries=3, retry_delay=1, total_deadline=0.3)
        result = await self._call(policy=policy)

        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.monitoring.counter_req_out_retry.assert_not_called()

    async def test_408_is_retried_by_default(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "slow down"}, status=408)

        await self._start(handler)
        result = await self._call()

        self.assertEqual(result.attempts, DEFAULT_HTTP_RETRIES)
        self.assertEqual(len(calls), DEFAULT_HTTP_RETRIES)

    async def test_out_of_range_status_collapses_to_http_other(self):
        async def handler(request):
            return web.json_response({"title": "broken upstream"}, status=999)

        await self._start(handler)
        result = await self._call(retries=1)

        self.assertEqual(result.error_type, "http_other")
        self.monitoring.counter_http_error.assert_called_once_with("test_app", "test_integration", "http_other")

    async def test_empty_body_success(self):
        async def handler(request):
            return web.Response(status=204)

        await self._start(handler)
        result = await self._call(retries=1)

        self.assertEqual(result.status, 204)
        self.assertIsNone(result.data)
        self.assertTrue(result.is_ok)
        self.monitoring.counter_req_out_success.assert_called_once()

    def test_is_ok_three_xx(self):
        self.assertTrue(HttpResponse(data=None, status=302, attempts=1).is_ok)

    def test_from_dict_rejects_garbage(self):
        with self.assertRaises(ValueError):
            HttpPolicy.from_dict({"timeout": "abc"})
        with self.assertRaises(ValueError):
            HttpPolicy.from_dict({"retries": 0})
        with self.assertRaises(ValueError):
            HttpPolicy.from_dict({"retries": 100000})

    async def test_masking_failure_does_not_break_request_or_log(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start_with_log_capture(handler)
        with patch("core.http.client.mask_body", side_effect=RuntimeError("mask boom")):
            result = await self._call(json={"q": 1})

        self.assertEqual(result.status, 200)
        outgoing = self._logged_params("sent_http_request")[0]
        self.assertEqual(outgoing["json"], "<masking failed>")

    async def test_injected_session_is_not_closed(self):
        session = Mock()
        session.request = Mock(side_effect=TypeError("bad kwarg"))

        async def handler(request):
            return web.json_response({"ok": True})

        await self._start(handler)
        await self._call(session=session, retries=1)

        session.close.assert_not_called()

    async def test_masking_fields_from_skill_config(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start_with_log_capture(handler)
        await self._call(json={"secret_key": "s3cr3t", "keep": "me"}, masking_fields=["secret_key"])

        outgoing = self._logged_params("sent_http_request")[0]
        self.assertEqual(outgoing["json"]["secret_key"], "***")
        self.assertEqual(outgoing["json"]["keep"], "me")

    async def test_query_cookies_logged_masked_and_response_cookie(self):
        async def handler(request):
            return web.json_response({"ok": True}, headers=[("Set-Cookie", "sessionid=abc")])

        await self._start_with_log_capture(handler)
        await self._call(params={"token": "query-secret", "public": "keep"}, cookies={"lang": "ru"})

        outgoing = self._logged_params("sent_http_request")[0]
        self.assertEqual(outgoing["params"]["token"], "***")
        self.assertEqual(outgoing["params"]["public"], "keep")
        self.assertEqual(outgoing["cookies"]["lang"], "***")
        incoming = self._logged_params("got_http_response")[0]
        self.assertEqual(incoming["cookie"]["sessionid"], "***")

    async def test_url_query_token_masked(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start_with_log_capture(handler)
        await self._call(url=f"{self.server.make_url('/target')}?access_token=topsecret&keep=1")

        outgoing = self._logged_params("sent_http_request")[0]
        self.assertNotIn("topsecret", outgoing["url"])
        self.assertIn("access_token=***", outgoing["url"])

    async def test_string_params_masked_in_log(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start_with_log_capture(handler)
        await self._call(params="access_token=topsecret&keep=1")

        outgoing = self._logged_params("sent_http_request")[0]
        self.assertNotIn("topsecret", str(outgoing["params"]))
        self.assertIn("access_token=***", outgoing["params"])

    async def test_json_string_body_masked(self):
        async def handler(request):
            return web.json_response({"ok": True})

        await self._start_with_log_capture(handler)
        await self._call(data=json.dumps({"secret_key": "s3cr3t", "keep": "me"}), masking_fields=["secret_key"])

        outgoing = self._logged_params("sent_http_request")[0]
        self.assertNotIn("s3cr3t", outgoing["data"])
        self.assertIn("***", outgoing["data"])

    async def test_oversized_response_not_read_not_retried(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.Response(body=b"x" * 100)

        await self._start_with_log_capture(handler)
        with patch("core.http.client.MAX_RESPONSE_BYTES", 10):
            result = await self._call(retries=3)

        self.assertEqual(result.error_type, "too_large")
        self.assertFalse(result.is_ok)
        self.assertIsNone(result.data)
        self.assertEqual(result.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.monitoring.counter_http_error.assert_called_once_with("test_app", "test_integration", "too_large")
        self.monitoring.counter_req_out_retry.assert_not_called()
        self.monitoring.counter_req_out_error.assert_called_once()

    async def test_unexpected_error_not_retried(self):
        session = Mock()
        session.request = Mock(side_effect=TypeError("bad scenario kwarg"))
        await self._start_with_log_capture()
        result = await self._call(session=session, retries=3)

        self.assertEqual(result.error_type, "unexpected")
        self.assertEqual(result.attempts, 1)
        self.monitoring.counter_http_error.assert_called_once_with("test_app", "test_integration", "unexpected")
        self.monitoring.counter_req_out_retry.assert_not_called()
        self.monitoring.counter_req_out_error.assert_called_once()

    async def test_oversized_error_response_keeps_status_error(self):
        # 500 с огромным телом - это http_500 (ретраится), а не too_large
        calls = []

        async def handler(request):
            calls.append(1)
            return web.Response(body=b"x" * 100, status=500)

        await self._start(handler)
        with patch("core.http.client.MAX_RESPONSE_BYTES", 10):
            result = await self._call()

        self.assertEqual(result.error_type, "http_500")
        self.assertEqual(result.attempts, 3)
        self.assertEqual(len(calls), 3)

    async def test_long_text_body_truncated_in_log(self):
        big_text = "x" * (MAX_LOG_BODY_CHARS * 3)

        async def handler(request):
            return web.Response(text=big_text, content_type="text/plain")

        await self._start_with_log_capture(handler)
        await self._call()

        incoming = self._logged_params("got_http_response")[0]
        self.assertLess(len(incoming["body"]), MAX_LOG_BODY_CHARS + 100)
        self.assertIn("truncated", incoming["body"])

    async def test_cancelled_counts_error_and_propagates(self):
        async def handler(request):
            await asyncio.sleep(5)
            return web.json_response({"ok": True})

        await self._start(handler)
        task = asyncio.create_task(self._call(timeout=5))
        await asyncio.sleep(0.1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task

        self.monitoring.counter_http_error.assert_any_call("test_app", "test_integration", "cancelled")
        self.monitoring.counter_req_out_error.assert_called_once_with("test_app", "test_integration")
        self.monitoring.counter_req_out_success.assert_not_called()

    async def test_no_secret_leaks_into_any_log(self):
        # свойство, а не точка: секрет, в каком бы месте запроса/ответа он ни лежал,
        # не имеет права появиться ни в одной строке логов клиента
        secret = "sup3rs3cret-value"

        async def handler(request):
            return web.json_response({"api_key": secret}, headers=[("Set-Cookie", f"sessionid={secret}")])

        await self._start_with_log_capture(handler)
        await self._call(
            url=f"{self.server.make_url('/target')}?access_token={secret}",
            headers={"Authorization": f"Bearer {secret}"},
            params={"api_key": secret},
            cookies={"sessionid": secret},
            json={"password": secret},
            masking_fields=["password", "api_key"],
        )

        dumped = json.dumps([c.kwargs.get("params") for c in self.mock_log.call_args_list], default=str)
        self.assertNotIn(secret, dumped)

    async def test_attempt_error_log_scrubs_secrets(self):
        await self._start_with_log_capture()
        secret = "sup3rs3cret"
        # сообщение aiohttp-ошибки может содержать URL целиком - токен вычищается
        result = await self._call(url=f"http://?access_token={secret}", retries=1)

        self.assertNotEqual(result.error_type, "")
        dumped = json.dumps([c.kwargs.get("params") for c in self.mock_log.call_args_list], default=str)
        self.assertNotIn(secret, dumped)


class MaskingUnitTest(unittest.TestCase):

    def test_mask_url_redacts_userinfo_and_sensitive_query(self):
        self.assertEqual(mask_url("http://user:pass@host/path?keep=1"), "http://user:***@host/path?keep=1")
        self.assertEqual(mask_url("http://host/p?access_token=x&keep=1"), "http://host/p?access_token=***&keep=1")
        self.assertEqual(mask_url("http://host/p"), "http://host/p")

    def test_scrub_secrets_from_free_text(self):
        text = ("Cannot connect http://h/p?api_key=abc "
                "Authorization: Bearer xyz123 password=hunter2")
        scrubbed = _scrub_secrets(text)
        self.assertNotIn("abc", scrubbed)
        self.assertNotIn("xyz123", scrubbed)
        self.assertNotIn("hunter2", scrubbed)

    def test_headers_matched_by_substring(self):
        masked = mask_headers({"access_token": "a", "api_key": "b", "X-Trace": "c"})
        self.assertEqual(masked["access_token"], "***")
        self.assertEqual(masked["api_key"], "***")
        self.assertEqual(masked["X-Trace"], "c")

    def test_sid_masked_only_as_exact_name(self):
        masked = mask_headers({"sid": "x", "outside": "y"})
        self.assertEqual(masked["sid"], "***")
        self.assertEqual(masked["outside"], "y")

    def test_mask_body_form_urlencoded_and_bytes(self):
        masked = mask_body("scope=SMART_PUSH&client_secret=s3cr3t")
        self.assertNotIn("s3cr3t", masked)
        self.assertIn("client_secret=***", masked)
        masked = mask_body(b"grant_type=token&password=hunter2")
        self.assertNotIn("hunter2", masked)
        self.assertIn("password=***", masked)
