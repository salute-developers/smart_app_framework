import asyncio
import io
import unittest
from unittest.mock import AsyncMock, Mock, patch

from smart_kit.start_points.main_loop_async_http import AIOHttpMainLoop
from smart_kit.start_points.main_loop_http import BaseHttpMainLoop, HttpMainLoop


def _make_loop(cls):
    loop = cls.__new__(cls)
    loop.app_name = "test_app"
    loop.to_msg_validators = ()
    loop.masking_fields = None
    return loop


def _make_message(valid=True):
    return Mock(validate=Mock(return_value=valid), message_name="MESSAGE_TO_SKILL", channel="chat")


class BaseHttpReqInMetricsTest(unittest.TestCase):

    def setUp(self):
        self.loop = _make_loop(BaseHttpMainLoop)
        self.loop.process_message = Mock(return_value=(Mock(), ""))

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_invalid_message_constant_labels(self, to_msg, monitoring):
        code, _, _ = self.loop.handle_message(_make_message(valid=False))
        self.assertEqual(code, 400)
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")
        monitoring.counter_req_in_success.assert_not_called()

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_invalid_message_answer_build_failure_counts_error(self, to_msg, monitoring):
        to_msg.side_effect = ValueError("answer cannot be built")
        with self.assertRaises(ValueError):
            self.loop.handle_message(_make_message(valid=False))
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_success(self, to_msg, monitoring):
        to_msg.return_value.validate.return_value = True
        code, _, _ = self.loop.handle_message(_make_message())
        self.assertEqual(code, 200)
        monitoring.counter_req_in_success.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_no_answer_is_success_204(self, to_msg, monitoring):
        self.loop.process_message = Mock(return_value=(None, ""))
        code, _, _ = self.loop.handle_message(_make_message())
        self.assertEqual(code, 204)
        monitoring.counter_req_in_success.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")
        monitoring.counter_req_in_error.assert_not_called()

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_bad_answer(self, to_msg, monitoring):
        to_msg.return_value.validate.return_value = False
        code, _, _ = self.loop.handle_message(_make_message())
        self.assertEqual(code, 500)
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_processing_exception(self, to_msg, monitoring):
        self.loop.process_message = Mock(side_effect=ValueError("boom"))
        with self.assertRaises(ValueError):
            self.loop.handle_message(_make_message())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_cancellation_is_error(self, to_msg, monitoring):
        self.loop.process_message = Mock(side_effect=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            self.loop.handle_message(_make_message())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    def test_iterate_malformed_environ_counts_error(self, monitoring):
        http_loop = _make_loop(HttpMainLoop)
        http_loop.from_msg_validators = ()
        with self.assertRaises(Exception):
            http_loop.iterate({"CONTENT_LENGTH": "5"}, Mock())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    def test_iterate_bad_content_length_counts_error(self, monitoring):
        http_loop = _make_loop(HttpMainLoop)
        http_loop.from_msg_validators = ()
        environ = {"CONTENT_LENGTH": "abc", "wsgi.input": io.BytesIO(b"{}")}
        with self.assertRaises(Exception):
            http_loop.iterate(environ, Mock())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")

    @patch('smart_kit.start_points.main_loop_http.monitoring')
    @patch('smart_kit.start_points.main_loop_http.SmartAppToMessage')
    def test_answer_construction_exception_counts_error(self, to_msg, monitoring):
        to_msg.side_effect = ValueError("construction failed")
        with self.assertRaises(ValueError):
            self.loop.handle_message(_make_message())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")


class AIOHttpReqInMetricsTest(unittest.IsolatedAsyncioTestCase):

    def setUp(self):
        self.loop = _make_loop(AIOHttpMainLoop)
        self.loop.process_message = AsyncMock(return_value=(Mock(), "", Mock()))

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_invalid_message_constant_labels(self, to_msg, monitoring):
        code, _, _ = await self.loop.handle_message(_make_message(valid=False))
        self.assertEqual(code, 400)
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_invalid_message_answer_build_failure_counts_error(self, to_msg, monitoring):
        to_msg.side_effect = ValueError("answer cannot be built")
        with self.assertRaises(ValueError):
            await self.loop.handle_message(_make_message(valid=False))
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_success(self, to_msg, monitoring):
        to_msg.return_value.validate.return_value = True
        code, _, _ = await self.loop.handle_message(_make_message())
        self.assertEqual(code, 200)
        monitoring.counter_req_in_success.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_no_answer_is_success_204(self, to_msg, monitoring):
        self.loop.process_message = AsyncMock(return_value=(None, "", Mock()))
        code, _, _ = await self.loop.handle_message(_make_message())
        self.assertEqual(code, 204)
        monitoring.counter_req_in_success.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")
        monitoring.counter_req_in_error.assert_not_called()

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_bad_answer(self, to_msg, monitoring):
        to_msg.return_value.validate.return_value = False
        code, _, _ = await self.loop.handle_message(_make_message())
        self.assertEqual(code, 500)
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_processing_exception(self, to_msg, monitoring):
        self.loop.process_message = AsyncMock(side_effect=ValueError("boom"))
        with self.assertRaises(ValueError):
            await self.loop.handle_message(_make_message())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_cancellation_is_error(self, to_msg, monitoring):
        self.loop.process_message = AsyncMock(side_effect=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            await self.loop.handle_message(_make_message())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    async def test_iterate_unreadable_request_counts_error(self, monitoring):
        self.loop.from_msg_validators = ()
        request = Mock(headers={}, text=AsyncMock(side_effect=ValueError("body read failed")))
        with self.assertRaises(ValueError):
            await self.loop.iterate(request)
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    async def test_iterate_cancelled_body_counts_error(self, monitoring):
        self.loop.from_msg_validators = ()
        request = Mock(headers={}, text=AsyncMock(side_effect=asyncio.CancelledError()))
        with self.assertRaises(asyncio.CancelledError):
            await self.loop.iterate(request)
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "invalid", "")

    @patch('smart_kit.start_points.main_loop_async_http.monitoring')
    @patch('smart_kit.start_points.main_loop_async_http.SmartAppToMessage')
    async def test_answer_construction_exception_counts_error(self, to_msg, monitoring):
        to_msg.side_effect = ValueError("construction failed")
        with self.assertRaises(ValueError):
            await self.loop.handle_message(_make_message())
        monitoring.counter_req_in_error.assert_called_once_with("test_app", "MESSAGE_TO_SKILL", "chat")
