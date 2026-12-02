import unittest
from http.cookies import SimpleCookie
from unittest.mock import Mock, patch, AsyncMock

from core.basic_models.actions.string_actions import SAVED_COOKIES
from smart_kit.action.http_with_cookie import HTTPRequestActionWithCookie
from tests.pure_framework.smart_kit_tests.action.http_test_utils import (
    make_response_context,
    make_settings_mock,
)


def make_cookie(*pairs):
    cookie = SimpleCookie()
    for name, value in pairs:
        cookie[name] = value
    return cookie


class HttpRequestActionWithCookieTest(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.user = Mock(
            settings=make_settings_mock(template_settings={"ufs": {"back_cookie_whitelist": ["sessionid"]}}),
            parametrizer=Mock(collect=lambda *args, **kwargs: {}),
            private_vars=Mock(get=Mock(return_value={}), set=Mock()),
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

    @patch('aiohttp.request')
    async def test_only_whitelisted_cookies_saved(self, request_mock):
        context, response = make_response_context(data={})
        response.cookies = make_cookie(("sessionid", "abc"), ("token", "xyz"))
        request_mock.return_value = context
        await HTTPRequestActionWithCookie(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.private_vars.set.assert_called_once_with(SAVED_COOKIES, {"sessionid": "abc"})

    @patch('aiohttp.request')
    async def test_scalar_whitelist_treated_as_one_name(self, request_mock):
        self.user.settings = make_settings_mock(template_settings={"ufs": {"back_cookie_whitelist": "sessionid"}})
        context, response = make_response_context(data={})
        response.cookies = make_cookie(("sessionid", "abc"), ("token", "xyz"))
        request_mock.return_value = context
        await HTTPRequestActionWithCookie(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.private_vars.set.assert_called_once_with(SAVED_COOKIES, {"sessionid": "abc"})

    @patch('aiohttp.request')
    async def test_cookies_saved_on_error_status(self, request_mock):
        context, response = make_response_context(status=500, data=None)
        response.cookies = make_cookie(("sessionid", "abc"))
        request_mock.return_value = context
        await HTTPRequestActionWithCookie(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.private_vars.set.assert_called_once_with(SAVED_COOKIES, {"sessionid": "abc"})
        self.user.descriptions["behaviors"]["my_behavior"].fail_action.run.assert_awaited_once()

    @patch('aiohttp.request')
    async def test_nothing_saved_without_whitelist(self, request_mock):
        self.user.settings = make_settings_mock()
        context, response = make_response_context(data={})
        response.cookies = make_cookie(("sessionid", "abc"))
        request_mock.return_value = context
        await HTTPRequestActionWithCookie(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.private_vars.set.assert_not_called()

    @patch('aiohttp.request')
    async def test_cookies_merged_with_saved(self, request_mock):
        self.user.private_vars.get = Mock(return_value={"old": "1"})
        context, response = make_response_context(data={})
        response.cookies = make_cookie(("sessionid", "abc"))
        request_mock.return_value = context
        await HTTPRequestActionWithCookie(self.make_items(integration_name="isearch")).run(self.user, None, {})
        self.user.private_vars.set.assert_called_once_with(SAVED_COOKIES, {"old": "1", "sessionid": "abc"})
