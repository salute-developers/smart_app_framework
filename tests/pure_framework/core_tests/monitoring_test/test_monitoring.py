import unittest
from unittest.mock import Mock, patch

from prometheus_client import Counter, Histogram

from core.http.client import HttpResponse
from core.monitoring.monitoring import (
    Monitoring,
    REQ_IN_ERROR,
    REQ_IN_SUCCESS,
    REQ_OUT_ERROR,
    REQ_OUT_SUCCESS,
    resolve_app_name,
)
from smart_kit.utils.picklable_mock import PicklableMock


class MonitoringTest(unittest.TestCase):
    def setUp(self):
        self.logger = PicklableMock()
        self.logger.exception = PicklableMock()
        self.config = PicklableMock()
        self.mock_rep = PicklableMock()
        self.monitoring = Monitoring()
        self.monitoring.apply_config({})

    def test_got_message_disabled(self):
        self.monitoring.turn_off()
        event_name = "test_counter"
        counter_item = self.monitoring._monitoring_items[self.monitoring.COUNTER]
        self.assertTrue(counter_item == dict())
        self.monitoring.got_counter(event_name)
        self.assertTrue(event_name not in counter_item)
        self.assertEqual(counter_item.get(event_name), None)

    def test_got_message_enabled(self):
        self.monitoring.turn_on()
        event_name = "test_counter"
        counter_item = self.monitoring._monitoring_items[self.monitoring.COUNTER]
        self.assertTrue(counter_item == dict())
        self.monitoring.got_counter(event_name)
        self.assertTrue(event_name in counter_item)
        self.assertEqual(type(counter_item[event_name]), type(Counter('counter_name', 'counter_name')))

    def test_got_histogram_disabled(self):
        self.monitoring.turn_off()
        event_name = "test_histogram"
        histogram_item = self.monitoring._monitoring_items[self.monitoring.HISTOGRAM]
        self.assertTrue(histogram_item == dict())
        histogram = self.monitoring._got_histogram(event_name)
        self.assertTrue(event_name not in histogram_item)
        self.assertIsNone(histogram)

    def test_got_histogram_enabled(self):
        self.monitoring.turn_on()
        event_name = "test_histogram"
        histogram_item = self.monitoring._monitoring_items[self.monitoring.HISTOGRAM]
        self.assertTrue(histogram_item == dict())
        self.monitoring._got_histogram(event_name)
        histogram_item = self.monitoring._monitoring_items[self.monitoring.HISTOGRAM]
        self.assertTrue(event_name in histogram_item)
        self.assertEqual(type(histogram_item[event_name]), type(Histogram('histogram_name', 'histogram_name')))

    def test_got_histogram_disabled_by_name(self):
        self.monitoring.turn_on()
        self.monitoring.disabled_metrics.append('test_.*')
        self.monitoring.disabled_metrics.append('.*_all')
        for event_name, disabled in [("test_one", True), ("test_two", True),
                                     ("not_a_test", False), ('metric_all', True)]:
            counter_item = self.monitoring._monitoring_items[self.monitoring.COUNTER]
            self.assertTrue(isinstance(counter_item, dict), event_name)
            self.monitoring.got_counter(event_name)
            if disabled:
                self.assertTrue(event_name not in counter_item, event_name)
            else:
                self.assertTrue(event_name in counter_item, event_name)

    def test_monitoring_init(self):
        from core.monitoring.monitoring import monitoring

        class MyCustomMonitoring(Monitoring):
            pass

        monitoring.set_instance(MyCustomMonitoring)
        self.assertEqual(type(monitoring.instance), MyCustomMonitoring)

        monitoring.set_instance(Monitoring)
        self.assertEqual(type(monitoring.instance), Monitoring)

    def test_decorator(self):
        from core.monitoring.monitoring import monitoring

        class MyCustomMonitoring(Monitoring):
            def got_histogram(self, name, description=None):
                def decorator(function):
                    def wrapper(*args, **kwargs):
                        result = function(*args, **kwargs) + " " + name
                        return result

                    return wrapper

                return decorator

        class SomeClass:
            @monitoring.got_histogram("test_histogram")
            def some_method(self):
                return "test"

        obj = SomeClass()
        self.assertEqual(obj.some_method(), "test")

        monitoring.set_instance(MyCustomMonitoring)
        self.assertEqual(obj.some_method(), "test test_histogram")

        monitoring.set_instance(Monitoring)
        self.assertEqual(obj.some_method(), "test")

        self.assertIn('test_histogram', monitoring._monitoring_items[Monitoring.HISTOGRAM].keys())

    def _counter_value(self, name, *labels):
        counter = self.monitoring._monitoring_items[Monitoring.COUNTER].get(name)
        self.assertIsNotNone(counter, f"counter {name} was not created")
        return counter.labels(*labels)._value.get()

    def test_counter_req_in(self):
        self.monitoring.counter_req_in_success("test_app", "MESSAGE_TO_SKILL", "channel")
        self.monitoring.counter_req_in_error("test_app", "CLOSE_APP")
        self.assertEqual(self._counter_value(f"test_app_{REQ_IN_SUCCESS}", "MESSAGE_TO_SKILL", "channel"), 1)
        self.assertEqual(self._counter_value(f"test_app_{REQ_IN_ERROR}", "CLOSE_APP", ""), 1)

    def test_counter_req_out(self):
        self.monitoring.counter_req_out_success("test_app", "isearch")
        self.monitoring.counter_req_out_error("test_app", "isearch")
        self.assertEqual(self._counter_value(f"test_app_{REQ_OUT_SUCCESS}", "isearch"), 1)
        self.assertEqual(self._counter_value(f"test_app_{REQ_OUT_ERROR}", "isearch"), 1)

    def test_counter_req_out_retry(self):
        self.monitoring.counter_req_out_retry("test_app", "isearch", "timeout")
        self.monitoring.counter_req_out_retry("test_app", "isearch", "http_429")
        self.assertEqual(self._counter_value("test_app_req_out_retry", "isearch", "timeout"), 1)
        self.assertEqual(self._counter_value("test_app_req_out_retry", "isearch", "http_429"), 1)

    def test_counter_req_out_disabled(self):
        self.monitoring.turn_off()
        self.monitoring.counter_req_out_success("test_app", "isearch")
        self.assertNotIn(f"test_app_{REQ_OUT_SUCCESS}", self.monitoring._monitoring_items[Monitoring.COUNTER])

    def test_counter_http_error_by_class(self):
        self.monitoring.counter_http_error("test_app", "isearch", "timeout")
        self.monitoring.counter_http_error("test_app", "isearch", "http_429")
        self.assertEqual(self._counter_value("test_app_http_error", "isearch", "timeout"), 1)
        self.assertEqual(self._counter_value("test_app_http_error", "isearch", "http_429"), 1)

    def test_sampling_http_response_time(self):
        self.monitoring.sampling_http_response_time("test_app", "isearch", 0.123)
        histogram = self.monitoring._monitoring_items[Monitoring.HISTOGRAM]["test_app_http_response_time"]
        self.assertAlmostEqual(histogram.labels("isearch")._sum.get(), 0.123)

    def test_init_metrics_survives_disabled_metric(self):
        # отключённая regex-метрика не должна обрывать пред-создание остальных
        self.monitoring.disabled_metrics = ["test_app_load_error"]
        self.monitoring.init_metrics("test_app")
        counters = self.monitoring._monitoring_items[Monitoring.COUNTER]
        self.assertNotIn("test_app_load_error", counters)
        self.assertIn("test_app_req_in_success", counters)
        self.assertIn("test_app_http_error", counters)
        self.assertIn("test_app_http_response_time", self.monitoring._monitoring_items[Monitoring.HISTOGRAM])

    def test_resolve_app_name_falls_back_to_unknown(self):
        with patch("smart_kit.configs.get_app_config", side_effect=RuntimeError("no config")):
            self.assertEqual(resolve_app_name(), "unknown")

    def test_resolve_app_name_none_value_becomes_unknown(self):
        with patch("smart_kit.configs.get_app_config", return_value=Mock(APP_NAME=None)):
            self.assertEqual(resolve_app_name(), "unknown")

    def test_is_error_result_with_is_ok_method(self):
        class Client:
            def is_ok(self):
                return False

        self.assertTrue(Monitoring._is_error_result(Client()))

    def test_init_metrics_precreates_req_series(self):
        self.monitoring.init_metrics("test_app")
        counters = self.monitoring._monitoring_items[Monitoring.COUNTER]
        for name in ("test_app_req_in_success", "test_app_req_in_error",
                     "test_app_req_out_success", "test_app_req_out_error",
                     "test_app_req_out_retry", "test_app_http_error"):
            self.assertIn(name, counters)
        self.assertIn("test_app_http_response_time", self.monitoring._monitoring_items[Monitoring.HISTOGRAM])

    def test_sampling_http_response_time_survives_skill_histogram_override(self):
        # в music-app свой _get_or_create_histogram с другой сигнатурой (name, description, buckets):
        # core-хелпер не должен в него попадать, иначе метрика тихо не создается
        class SkillMonitoring(Monitoring):
            def _get_or_create_histogram(self, name, description=None, buckets=()):
                raise AssertionError("skill override must not be called by core metrics")

        skill_monitoring = SkillMonitoring()
        skill_monitoring.sampling_http_response_time("test_app", "isearch", 0.1)
        self.assertIn("test_app_http_response_time", skill_monitoring._monitoring_items[Monitoring.HISTOGRAM])

    def test_req_out_metrics_decorator_async_exception(self):
        with patch.object(self.monitoring, "counter_req_out_success") as success, \
                patch.object(self.monitoring, "counter_req_out_error") as error:

            @self.monitoring.req_out_metrics("integ", app_name="test_app")
            async def failing():
                raise ValueError("boom")

            with self.assertRaises(ValueError):
                self._run_async(failing())

            error.assert_called_once_with("test_app", "integ")
            success.assert_not_called()

    def test_req_out_metrics_decorator_async_result_status(self):
        with patch.object(self.monitoring, "counter_req_out_success") as success, \
                patch.object(self.monitoring, "counter_req_out_error") as error:

            @self.monitoring.req_out_metrics("integ", app_name="test_app")
            async def ok_result():
                return HttpResponse(data={}, status=200, attempts=1)

            @self.monitoring.req_out_metrics("integ", app_name="test_app")
            async def bad_result():
                return HttpResponse(data=None, status=500, attempts=3)

            self._run_async(ok_result())
            self._run_async(bad_result())

            success.assert_called_once_with("test_app", "integ")
            error.assert_called_once_with("test_app", "integ")

    def test_req_out_metrics_decorator_sync(self):
        with patch.object(self.monitoring, "counter_req_out_success") as success, \
                patch.object(self.monitoring, "counter_req_out_error") as error:

            @self.monitoring.req_out_metrics("kafka_source", app_name="test_app")
            def sync_call():
                return "any result without status is a success"

            result = sync_call()

            self.assertEqual(result, "any result without status is a success")
            self.assertEqual(sync_call.__name__, "sync_call")
            success.assert_called_once_with("test_app", "kafka_source")
            error.assert_not_called()

    @staticmethod
    def _run_async(coro):
        import asyncio
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()
