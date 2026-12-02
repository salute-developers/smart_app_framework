import unittest
from unittest.mock import Mock, patch, AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestServer

from core.http import HttpResponse
from smart_kit.action.http_with_retries import HTTPRequestActionWithRetries
from tests.pure_framework.smart_kit_tests.action.http_test_utils import make_settings_mock


class HttpRequestActionWithRetriesTest(unittest.IsolatedAsyncioTestCase):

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

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_success_stores_data_and_builds_default_policy(self, client_mock):
        client_mock.return_value = HttpResponse(data={'data': 'value'}, status=200, attempts=1)
        items = self.make_items(integration_name="isearch", json={"q": 1})
        await HTTPRequestActionWithRetries(items).run(self.user, None, {})

        kwargs = client_mock.call_args.kwargs
        self.assertEqual(kwargs["method"], "POST")
        self.assertEqual(kwargs["url"], "https://my.url.com")
        self.assertEqual(kwargs["integration_name"], "isearch")
        self.assertEqual(kwargs["app_name"], "test_app")
        self.assertEqual(kwargs["json"], {"q": 1})
        policy = kwargs["policy"]
        self.assertEqual(policy.retries, 3)
        self.assertEqual(policy.timeout, 3)
        self.assertEqual(policy.retry_statuses, frozenset({429, 502, 503, 504}))
        self.assertEqual(policy.retry_delay, 0)
        self.assertEqual(policy.total_deadline, 4.5)
        self.user.variables.set.assert_called_with("user_variable", {'data': 'value'})
        self.user.descriptions["behaviors"]["my_behavior"].success_action.run.assert_awaited_once()

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_timeout_error_type_maps_to_timeout_action(self, client_mock):
        client_mock.return_value = HttpResponse(data=None, status=504, attempts=3, error_type="timeout")
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.variables.set.assert_not_called()
        self.user.descriptions["behaviors"]["my_behavior"].timeout_action.run.assert_awaited_once()

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_http_error_maps_to_fail_action(self, client_mock):
        client_mock.return_value = HttpResponse(
            data={"title": "err"}, status=500, attempts=1, error_type="http_500")
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.variables.set.assert_not_called()
        self.user.descriptions["behaviors"]["my_behavior"].fail_action.run.assert_awaited_once()

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_policy_built_from_template_settings(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={
            "http_request_max_attempts": 5,
            "http_request_retry_statuses": ["503", 429],
            "http_request_retry_delay": 0.5,
            "http_request_total_deadline": 8,
        })
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})

        policy = client_mock.call_args.kwargs["policy"]
        self.assertEqual(policy.retries, 5)
        self.assertEqual(policy.retry_statuses, frozenset({503, 429}))
        self.assertEqual(policy.retry_delay, 0.5)
        self.assertEqual(policy.total_deadline, 8.0)

    @patch('smart_kit.action.http.monitoring')
    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_action_does_not_emit_req_out_itself(self, client_mock, http_mon):
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        http_mon.counter_req_out_success.assert_not_called()
        http_mon.counter_req_out_error.assert_not_called()

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_invalid_max_attempts_falls_back_to_default(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_max_attempts": "abc"})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].retries, 3)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_timeout_param_without_client_timeout_uses_default(self, client_mock):
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        items = {"params": {"method": "POST", "url": "https://my.url.com", "integration_name": "isearch"},
                 "store": "user_variable", "behavior": "my_behavior"}
        await HTTPRequestActionWithRetries(items).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].timeout, 1.5)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_behavior_timeout_does_not_eat_deadline(self, client_mock):
        self.user.descriptions["behaviors"]["my_behavior"].timeout = Mock(return_value=300)
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        items = {"params": {"method": "POST", "url": "https://my.url.com", "integration_name": "isearch"},
                 "store": "user_variable", "behavior": "my_behavior"}
        await HTTPRequestActionWithRetries(items).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].timeout, 1.5)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_attempt_timeout_from_template_settings(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_timeout": 2.5})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        items = {"params": {"method": "POST", "url": "https://my.url.com", "integration_name": "isearch"},
                 "store": "user_variable", "behavior": "my_behavior"}
        await HTTPRequestActionWithRetries(items).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].timeout, 2.5)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_masking_fields_passed_to_client(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"masking_fields": ["secret_field"]})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["masking_fields"], ["secret_field"])

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_max_attempts_capped_by_limit(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_max_attempts": 50})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].retries, 5)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_non_numeric_total_deadline_falls_back_to_default(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_total_deadline": "abc"})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].total_deadline, 4.5)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_zero_total_deadline_falls_back_to_default(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_total_deadline": 0})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].total_deadline, 4.5)

    @patch('smart_kit.action.http.log')
    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_request_not_logged_twice(self, client_mock, action_log):
        # sent_http_request/got_http_response логирует core.http, экшен - не должен
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        logged_keys = [c.kwargs.get("params", {}).get("key_name") for c in action_log.call_args_list]
        self.assertNotIn("sent_http_request", logged_keys)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_zero_params_timeout_falls_back_to_template(self, client_mock):
        items = self.make_items(integration_name="isearch", timeout=0)
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(items).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].timeout, 1.5)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_garbage_params_timeout_falls_back_to_template(self, client_mock):
        items = self.make_items(integration_name="isearch", timeout="abc")
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(items).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].timeout, 1.5)

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_none_retry_statuses_uses_default(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_retry_statuses": None})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].retry_statuses, frozenset({429, 502, 503, 504}))

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_dict_retry_statuses_uses_default(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_retry_statuses": {"429": 1}})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].retry_statuses, frozenset({429, 502, 503, 504}))

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_empty_list_retry_statuses_disables_status_retries(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_retry_statuses": []})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].retry_statuses, frozenset())

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_out_of_range_retry_statuses_use_default(self, client_mock):
        self.user.settings = make_settings_mock(template_settings={"http_request_retry_statuses": [999]})
        client_mock.return_value = HttpResponse(data={}, status=200, attempts=1)
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.assertEqual(client_mock.call_args.kwargs["policy"].retry_statuses,
                         frozenset({429, 502, 503, 504}))

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_deadline_error_maps_to_timeout_action(self, client_mock):
        client_mock.return_value = HttpResponse(data=None, status=504, attempts=0, error_type="deadline")
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.descriptions["behaviors"]["my_behavior"].timeout_action.run.assert_awaited_once()

    @patch('smart_kit.action.http_with_retries.http_request')
    async def test_too_large_maps_to_fail_action_not_success(self, client_mock):
        # 200 + too_large: не «успех» с None в store
        client_mock.return_value = HttpResponse(data=None, status=200, attempts=1, error_type="too_large")
        await HTTPRequestActionWithRetries(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.variables.set.assert_not_called()
        self.user.descriptions["behaviors"]["my_behavior"].fail_action.run.assert_awaited_once()


class ActionRetriesAgainstServerTest(unittest.IsolatedAsyncioTestCase):
    # экшен + настоящий core.http + живой сервер: дефолтный конфиг должен ретраить 503

    async def test_action_retries_503_by_default(self):
        calls = []

        async def handler(request):
            calls.append(1)
            return web.json_response({"title": "unavailable"}, status=503)

        app = web.Application()
        app.router.add_route('*', '/{tail:.*}', handler)
        server = TestServer(app)
        await server.start_server()
        self.addCleanup(server.close)
        monitoring_patcher = patch("core.http.client.monitoring")
        monitoring_patcher.start()
        self.addCleanup(monitoring_patcher.stop)

        user = Mock(
            settings=make_settings_mock(template_settings={"http_request_timeout": 0.5,
                                                           "http_request_total_deadline": 2}),
            parametrizer=Mock(collect=lambda *args, **kwargs: {}),
            descriptions={"behaviors": {"my_behavior": AsyncMock(timeout=Mock(return_value=3))}}
        )
        items = {"params": {"method": "POST", "url": str(server.make_url("/target")),
                            "integration_name": "isearch"},
                 "store": "user_variable", "behavior": "my_behavior"}
        await HTTPRequestActionWithRetries(items).run(user, None, {})

        self.assertEqual(len(calls), 3)
        user.descriptions["behaviors"]["my_behavior"].fail_action.run.assert_awaited_once()
