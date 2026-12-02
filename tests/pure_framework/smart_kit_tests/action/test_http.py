import asyncio
import json
import unittest
from unittest.mock import Mock, patch, AsyncMock

from aiohttp import BasicAuth, ClientTimeout, ServerTimeoutError

from smart_kit.action.http import HTTPRequestAction
from tests.pure_framework.smart_kit_tests.action.http_test_utils import (
    make_response_context,
    make_settings_mock,
)


class HttpRequestActionTest(unittest.IsolatedAsyncioTestCase):
    TIMEOUT = 3

    def setUp(self):
        self.user = Mock(
            parametrizer=Mock(collect=lambda *args, **kwargs: {}),
            descriptions={
                "behaviors": {
                    "my_behavior": AsyncMock(timeout=Mock(return_value=3))
                }
            }
        )

    @staticmethod
    def set_request_mock_attribute(request_mock, return_value=None):
        return_value = return_value or {}
        request_mock.return_value = Mock(
            __aenter__=AsyncMock(return_value=Mock(
                # response
                json=AsyncMock(return_value=return_value),
                cookies={},
                headers={},
            ), ),
            __aexit__=AsyncMock()
        )

    @patch('aiohttp.request')
    async def test_simple_request(self, request_mock: Mock):
        self.set_request_mock_attribute(request_mock, return_value={'data': 'value'})
        items = {
            "params": {
                "method": "POST",
                "url": "https://my.url.com",
            },
            "store": "user_variable",
            "behavior": "my_behavior",
        }
        await HTTPRequestAction(items).run(self.user, None, {})
        request_mock.assert_called_with(url="https://my.url.com", method='POST', timeout=ClientTimeout(3))
        self.assertTrue(self.user.descriptions["behaviors"]["my_behavior"].success_action.run.called)
        self.assertTrue(self.user.variables.set.called)
        self.user.variables.set.assert_called_with("user_variable", {'data': 'value'})

    @patch('aiohttp.request')
    async def test_render_params(self, request_mock: Mock):
        self.set_request_mock_attribute(request_mock)
        items = {
            "params": {
                "method": "POST",
                "url": "https://{{url}}",
                "timeout": 3,
                "json": {
                    "param": "{{value}}"
                }
            },
            "store": "user_variable",
            "behavior": "my_behavior",
        }
        params = {
            "url": "my.url.com",
            "value": "my_value"
        }
        await HTTPRequestAction(items).run(self.user, None, params)
        request_mock.assert_called_with(
            url="https://my.url.com", method='POST', timeout=ClientTimeout(3), json={"param": "my_value"}
        )

    @patch('aiohttp.request')
    async def test_headers_fix(self, request_mock):
        self.set_request_mock_attribute(request_mock)
        items = {
            "params": {
                "headers": {
                    "header_1": 32,
                    "header_2": 32.03,
                    "header_3": b"d32",
                    "header_4": None,
                    "header_5": {"data": "value"},
                },
            },
            "store": "user_variable",
            "behavior": "my_behavior",
        }
        await HTTPRequestAction(items).run(self.user, None, {})
        request_mock.assert_called_with(headers={
            "header_1": "32",
            "header_2": "32.03",
            "header_3": b"d32"
        }, method=HTTPRequestAction.DEFAULT_METHOD, timeout=ClientTimeout(self.TIMEOUT))

    @patch('aiohttp.request')
    async def test_behavior_is_none(self, request_mock):
        self.set_request_mock_attribute(request_mock)
        items = {
            "params": {
            },
            "store": "user_variable",
        }
        await HTTPRequestAction(items).run(self.user, None, {})
        request_mock.assert_called_with(method=HTTPRequestAction.DEFAULT_METHOD,
                                        timeout=ClientTimeout(HTTPRequestAction.DEFAULT_TIMEOUT))


class HttpRequestActionMetricsTest(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.user = Mock(
            settings=make_settings_mock(),
            parametrizer=Mock(collect=lambda *args, **kwargs: {}),
            descriptions={
                "behaviors": {
                    "my_behavior": AsyncMock(timeout=Mock(return_value=3))
                }
            }
        )

    @staticmethod
    def make_items(**extra_params):
        params = {"method": "POST", "url": "https://my.url.com", "timeout": 3}
        params.update(extra_params)
        return {"params": params, "store": "user_variable", "behavior": "my_behavior"}

    @patch('smart_kit.action.http.monitoring')
    @patch('aiohttp.request')
    async def test_success_emits_req_out_metric(self, request_mock, monitoring_mock):
        context, _ = make_response_context(data={'data': 'value'})
        request_mock.return_value = context
        action = HTTPRequestAction(self.make_items(integration_name="isearch"))
        await action.run(self.user, None, {})
        monitoring_mock.counter_req_out_success.assert_called_once_with("test_app", "isearch")
        monitoring_mock.counter_req_out_error.assert_not_called()

    @patch('smart_kit.action.http.monitoring')
    @patch('aiohttp.request')
    async def test_integration_name_falls_back_to_id(self, request_mock, monitoring_mock):
        context, _ = make_response_context(data={})
        request_mock.return_value = context
        action = HTTPRequestAction(self.make_items(), id="my_action")
        await action.run(self.user, None, {})
        monitoring_mock.counter_req_out_success.assert_called_once_with("test_app", "my_action")

    @patch('aiohttp.request')
    async def test_integration_name_not_passed_to_aiohttp(self, request_mock):
        context, _ = make_response_context(data={})
        request_mock.return_value = context
        await HTTPRequestAction(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertNotIn("integration_name", request_mock.call_args.kwargs)

    @patch('smart_kit.action.http.monitoring')
    @patch('aiohttp.request')
    async def test_http_error_emits_req_out_error_and_fail_action(self, request_mock, monitoring_mock):
        context, _ = make_response_context(status=500)
        request_mock.return_value = context
        action = HTTPRequestAction(self.make_items(integration_name="isearch"))
        await action.run(self.user, None, {})
        monitoring_mock.counter_req_out_error.assert_called_once_with("test_app", "isearch")
        monitoring_mock.counter_req_out_success.assert_not_called()
        self.user.variables.set.assert_not_called()
        self.user.descriptions["behaviors"]["my_behavior"].fail_action.run.assert_awaited_once()

    @patch('smart_kit.action.http.monitoring')
    @patch('aiohttp.request')
    async def test_timeout_uses_timeout_action(self, request_mock, monitoring_mock):
        request_mock.side_effect = ServerTimeoutError()
        action = HTTPRequestAction(self.make_items(integration_name="isearch"))
        await action.run(self.user, None, {})
        monitoring_mock.counter_req_out_error.assert_called_once_with("test_app", "isearch")
        self.user.descriptions["behaviors"]["my_behavior"].timeout_action.run.assert_awaited_once()

    @patch('aiohttp.request')
    async def test_method_params_not_mutated_between_runs(self, request_mock):
        context, _ = make_response_context(data={})
        request_mock.return_value = context
        action = HTTPRequestAction(self.make_items())
        await action.run(self.user, None, {})
        await action.run(self.user, None, {})
        self.assertEqual(action.method_params["timeout"], 3)
        for call in request_mock.call_args_list:
            self.assertEqual(call.kwargs["timeout"], ClientTimeout(3))

    @patch('aiohttp.request')
    async def test_error_not_stored_on_instance(self, request_mock):
        request_mock.side_effect = ServerTimeoutError()
        action = HTTPRequestAction(self.make_items())
        self.assertFalse(hasattr(action, "error"))
        await action.run(self.user, None, {})
        self.assertFalse(hasattr(action, "error"))

    @patch('smart_kit.action.http.log')
    @patch('aiohttp.request')
    async def test_sensitive_headers_masked_in_logs(self, request_mock, log_mock):
        context, _ = make_response_context(data={})
        request_mock.return_value = context
        items = self.make_items(headers={"Authorization": "Bearer live-token", "X-Trace": "keep"})
        await HTTPRequestAction(items).run(self.user, None, {})
        logged = [c.kwargs.get("params") for c in log_mock.call_args_list if c.kwargs.get("params")]
        request_logs = [p for p in logged if p.get("key_name") == "sent_http_request"]
        self.assertTrue(request_logs)
        self.assertEqual(request_logs[0]["headers"]["Authorization"], "***")
        self.assertEqual(request_logs[0]["headers"]["X-Trace"], "keep")

    @patch('smart_kit.action.http.log')
    @patch('aiohttp.request')
    async def test_body_params_cookies_masked_in_request_log(self, request_mock, log_mock):
        context, _ = make_response_context(data={})
        request_mock.return_value = context
        self.user.settings = make_settings_mock(template_settings={"masking_fields": ["secret"]})
        items = self.make_items(json={"secret": "s3cr3t", "keep": "me"},
                                params={"token": "query-token", "public": "keep"},
                                cookies={"token": "cookie-token"})
        await HTTPRequestAction(items).run(self.user, None, {})
        logged = [c.kwargs.get("params") for c in log_mock.call_args_list if c.kwargs.get("params")]
        request_logs = [p for p in logged if p.get("key_name") == "sent_http_request"]
        self.assertTrue(request_logs)
        entry = request_logs[0]
        self.assertEqual(entry["json"]["secret"], "***")
        self.assertEqual(entry["json"]["keep"], "me")
        self.assertEqual(entry["params"]["token"], "***")
        self.assertEqual(entry["params"]["public"], "keep")
        self.assertEqual(entry["cookies"]["token"], "***")

    @patch('smart_kit.action.http.log')
    @patch('aiohttp.request')
    async def test_url_query_token_masked_in_request_log(self, request_mock, log_mock):
        context, _ = make_response_context(data={})
        request_mock.return_value = context
        items = self.make_items(url="https://my.url.com/callback?access_token=sup3rs3cret&keep=1")
        await HTTPRequestAction(items).run(self.user, None, {})
        logged = [c.kwargs.get("params") for c in log_mock.call_args_list if c.kwargs.get("params")]
        request_logs = [p for p in logged if p.get("key_name") == "sent_http_request"]
        self.assertTrue(request_logs)
        self.assertNotIn("sup3rs3cret", request_logs[0]["url"])
        self.assertIn("access_token=***", request_logs[0]["url"])

    @patch('smart_kit.action.http.monitoring')
    @patch('aiohttp.request')
    async def test_cancellation_emits_req_out_error(self, request_mock, monitoring_mock):
        request_mock.side_effect = asyncio.CancelledError()
        action = HTTPRequestAction(self.make_items(integration_name="isearch"))
        with self.assertRaises(asyncio.CancelledError):
            await action.run(self.user, None, {})
        monitoring_mock.counter_req_out_error.assert_called_once_with("test_app", "isearch")
        monitoring_mock.counter_req_out_success.assert_not_called()

    @patch('smart_kit.action.http.monitoring')
    @patch('aiohttp.request')
    async def test_unexpected_exception_emits_req_out_error(self, request_mock, monitoring_mock):
        request_mock.side_effect = TypeError("bad scenario kwarg")
        action = HTTPRequestAction(self.make_items(integration_name="isearch"))
        with self.assertRaises(TypeError):
            await action.run(self.user, None, {})
        monitoring_mock.counter_req_out_error.assert_called_once_with("test_app", "isearch")

    @patch('smart_kit.action.http.log')
    @patch('aiohttp.request')
    async def test_response_data_log_masked(self, request_mock, log_mock):
        context, _ = make_response_context(data={"token": "live-secret", "keep": "me"})
        request_mock.return_value = context
        self.user.settings = make_settings_mock(template_settings={"masking_fields": ["token"]})
        await HTTPRequestAction(self.make_items(integration_name="isearch")).run(self.user, None, {})
        data_logs = [c.kwargs["params"] for c in log_mock.call_args_list
                     if "body" in c.kwargs.get("params", {}) and "key_name" not in c.kwargs.get("params", {})]
        self.assertTrue(data_logs)
        self.assertEqual(data_logs[0]["body"]["token"], "***")
        self.assertEqual(data_logs[0]["body"]["keep"], "me")

    @patch('smart_kit.action.http.log')
    @patch('aiohttp.request')
    async def test_basic_auth_not_leaked_in_request_log(self, request_mock, log_mock):
        context, _ = make_response_context(data={})
        request_mock.return_value = context
        items = self.make_items(auth=BasicAuth("user", "topsecret"))
        await HTTPRequestAction(items).run(self.user, None, {})
        logged = [c.kwargs.get("params") for c in log_mock.call_args_list if c.kwargs.get("params")]
        request_logs = [p for p in logged if p.get("key_name") == "sent_http_request"]
        self.assertEqual(request_logs[0]["auth"], "BasicAuth")
        self.assertNotIn("topsecret", str(request_logs[0]))

    @patch('aiohttp.request')
    async def test_broken_json_body_does_not_crash_scenario(self, request_mock):
        context, response = make_response_context(data=None)
        response.json = AsyncMock(side_effect=json.JSONDecodeError("boom", "not json", 0))
        response.text = AsyncMock(return_value="raw body")
        request_mock.return_value = context
        action = HTTPRequestAction(self.make_items(integration_name="isearch"))
        await action.run(self.user, None, {})
        self.user.variables.set.assert_called_with("user_variable", "raw body")

    def test_source_config_dict_not_mutated(self):
        items = self.make_items(integration_name="isearch")
        HTTPRequestAction(items)
        self.assertIn("integration_name", items["params"])
