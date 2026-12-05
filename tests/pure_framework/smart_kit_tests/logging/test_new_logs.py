import time
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, PropertyMock, patch

from core.basic_models.actions.basic_actions import (
    Action,
    ChoiceAction,
    ElseAction,
    action_factory,
    actions,
    get_action_log_name,
)
from core.basic_models.requirement.basic_requirements import (
    AndRequirement,
    Requirement,
    requirement_factory,
    requirements,
)
from core.basic_models.scenarios.base_scenario import BaseScenario
from core.logging import logger_utils
from core.logging.logger_utils import (
    current_field_key,
    current_log_user,
    current_scenario_id,
    is_new_logs_enabled,
    user_logging,
)
from core.model.registered import registered_factories
from core.text_preprocessing.preprocessing_result import TextPreprocessingResult
from scenarios.actions.action import ChoiceScenarioAction, ProcessBehaviorAction, RunScenarioAction
from scenarios.behaviors.behaviors import Behaviors, Callback
from scenarios.scenario_descriptions.form_filling_scenario import FormFillingScenario
from scenarios.scenario_models.field.field import BasicField
from scenarios.scenario_models.field.field_filler_description import ApproveFiller
from scenarios.scenario_models.history.history import History
from scenarios.user.user_model import User
from smart_kit.handlers.handle_respond import HandlerRespond
from smart_kit.models.smartapp_model import SmartAppModel
from smart_kit.start_points import main_loop_kafka
from smart_kit.start_points.main_loop_kafka import MainLoop as KafkaMainLoop


def make_user(enabled):
    user = MagicMock()
    user.settings = {"template_settings": {"new_logs_enabled": enabled}}
    return user


def messages(log_mock):
    return [c.args[0] for c in log_mock.call_args_list]


class ResultAction(Action):
    def __init__(self, items=None, id=None):
        super().__init__(items, id)
        self.result = (items or {}).get("result")

    async def run(self, user, text_preprocessing_result, params=None):
        return self.result


class FixedRequirement(Requirement):
    def __init__(self, items, id=None):
        super().__init__(items, id)
        self.result = items.get("result")

    def check(self, text_preprocessing_result, user, params=None):
        return self.result


def register_test_factories():
    registered_factories[Action] = action_factory
    registered_factories[Requirement] = requirement_factory
    actions["new_logs_test_action"] = ResultAction
    requirements["new_logs_test_requirement"] = FixedRequirement


def act(result):
    return {"type": "new_logs_test_action", "result": result}


def req(result):
    return {"type": "new_logs_test_requirement", "result": result}


def scenario_items(**items):
    return {"actions": [], "empty_answer": act([]), "availabe_requirement": req(True), **items}


class TestNewLogsSetting(unittest.TestCase):
    def test_enabled_only_by_true(self):
        self.assertTrue(is_new_logs_enabled(make_user(True)))
        self.assertTrue(is_new_logs_enabled(template_settings={"new_logs_enabled": True}))
        self.assertFalse(is_new_logs_enabled(make_user(False)))
        self.assertFalse(is_new_logs_enabled(template_settings={}))
        self.assertFalse(is_new_logs_enabled(MagicMock()))
        self.assertFalse(is_new_logs_enabled(Mock()))
        self.assertFalse(is_new_logs_enabled(None))

    def test_log_adds_field_key_from_context(self):
        with patch("logging.Logger.isEnabledFor", return_value=True), patch("logging.Logger.log") as logger_log:
            logger_utils.log("no field")
            token = current_field_key.set("shazam_filter")
            try:
                logger_utils.log("with field")
            finally:
                current_field_key.reset(token)
        self.assertNotIn("field_key", logger_log.call_args_list[0].args[2])
        self.assertEqual(logger_log.call_args_list[1].args[2]["field_key"], "shazam_filter")

    def test_action_log_name(self):
        self.assertEqual(get_action_log_name(ResultAction({"type": "some_type"}, id="some_id")), "some_id")
        self.assertEqual(get_action_log_name(ResultAction({"type": "some_type"})), "some_type")
        self.assertEqual(get_action_log_name(ResultAction({})), "ResultAction")


class TestChosenBranchLogs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        register_test_factories()

    async def run_logged(self, action, enabled, scenario_id=None):
        token = current_scenario_id.set(scenario_id)
        try:
            with patch("core.basic_models.actions.basic_actions.log") as log_mock:
                result = await action.run(make_user(enabled), None, {})
        finally:
            current_scenario_id.reset(token)
        return result, log_mock

    @staticmethod
    def logged(log_mock):
        message, _, params = log_mock.call_args.args
        return message % params

    async def test_else_action(self):
        action = ElseAction({"requirement": req(True), "action": act(["main"]), "else_action": act(["else"])})
        result, log_mock = await self.run_logged(action, True, "music_b2c_base")
        self.assertEqual(result, ["main"])
        self.assertEqual(self.logged(log_mock),
                         "music_b2c_base -> action new_logs_test_action: new_logs_test_requirement passed")

        action = ElseAction({"requirement": req(False), "action": act(["main"]), "else_action": act(["else"])})
        result, log_mock = await self.run_logged(action, True, "music_b2c_base")
        self.assertEqual(result, ["else"])
        self.assertEqual(self.logged(log_mock),
                         "music_b2c_base -> action new_logs_test_action: new_logs_test_requirement failed, else")
        self.assertEqual(log_mock.call_args.args[2]["failed"], ["new_logs_test_requirement"])

        result, log_mock = await self.run_logged(action, False)
        self.assertEqual(result, ["else"])
        log_mock.assert_not_called()

    async def test_else_action_without_else(self):
        action = ElseAction({"requirement": req(False), "action": act(["main"])})
        result, log_mock = await self.run_logged(action, True, "scenario")
        self.assertEqual(result, [])
        self.assertEqual(self.logged(log_mock), "scenario: new_logs_test_requirement failed, nothing to run")

    async def test_choice_action(self):
        actions["run_scenario"] = RunScenarioAction
        requirements["and"] = AndRequirement
        action = ChoiceAction({
            "requirement_actions": [
                {"requirement": {"type": "and", "requirements": [req(False), req(True)]}, "action": act(["first"])},
                {"requirement": req(True), "action": {"type": "run_scenario", "scenario": "music_b2c_base"}},
            ],
            "else_action": act(["else"]),
        })
        user = make_user(True)
        user.descriptions = {"scenarios": {}}
        user.parametrizer.collect.return_value = {}
        token = current_scenario_id.set("music")
        try:
            with patch("core.basic_models.actions.basic_actions.log") as log_mock:
                await action.run(user, None, {})
        finally:
            current_scenario_id.reset(token)
        self.assertEqual(
            self.logged(log_mock),
            "music -> scenario music_b2c_base: new_logs_test_requirement passed "
            "(option 2 of 2; failed before: and(new_logs_test_requirement, new_logs_test_requirement))",
        )

        action = ChoiceAction({
            "requirement_actions": [{"requirement": req(False), "action": act(["first"])}],
            "else_action": act(["else"]),
        })
        result, log_mock = await self.run_logged(action, True, "music")
        self.assertEqual(result, ["else"])
        self.assertEqual(self.logged(log_mock),
                         "music -> action new_logs_test_action: new_logs_test_requirement failed, else")

        action = ChoiceAction({"requirement_actions": [{"requirement": req(False), "action": act(["a"])},
                                                       {"requirement": req(False), "action": act(["b"])}]})
        result, log_mock = await self.run_logged(action, True, "music")
        self.assertEqual(self.logged(log_mock), "music: no option passed (failed: new_logs_test_requirement, "
                                                "new_logs_test_requirement), nothing to run")

        result, log_mock = await self.run_logged(action, False)
        log_mock.assert_not_called()

    async def test_choice_scenario_action(self):
        action = ChoiceScenarioAction({
            "scenarios": [{"scenario": "skipped", "requirement": req(False)},
                          {"scenario": "chosen_scenario", "requirement": req(True)}],
            "else_action": act(["else"]),
        })
        user = make_user(True)
        user.descriptions = {"scenarios": {}}
        user.parametrizer.collect.return_value = {}
        with patch("core.basic_models.actions.basic_actions.log") as log_mock:
            await action.run(user, None, {})
        self.assertEqual(self.logged(log_mock),
                         "ChoiceScenarioAction -> scenario chosen_scenario: new_logs_test_requirement passed "
                         "(option 2 of 2; failed before: new_logs_test_requirement)")

    async def test_source_without_scenario_is_action_name(self):
        action = ElseAction({"type": "else", "requirement": req(True), "action": act(["main"])})
        _, log_mock = await self.run_logged(action, True)
        self.assertTrue(self.logged(log_mock).startswith("else -> action new_logs_test_action"))


class TestScenarioLogs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        register_test_factories()

    async def test_called_action(self):
        command = Mock(action_id=None)
        command.name = "ANSWER_TO_USER"
        scenario_action = ResultAction({"type": "player_whats_playing_action", "result": [command]})
        empty_action = ResultAction({"type": "set_context", "result": []})
        branch_action = ElseAction({"type": "else", "requirement": req(False), "action": act(["main"])})
        scenario = BaseScenario(scenario_items(), id="player_whats_playing")

        with patch("core.basic_models.scenarios.base_scenario.log") as log_mock:
            await scenario.get_action_results(make_user(True), None, [empty_action, scenario_action, branch_action])
        self.assertEqual([c.args[0] % c.args[2] for c in log_mock.call_args_list], [
            "player_whats_playing: actions set_context, player_whats_playing_action -> ANSWER_TO_USER",
        ])
        params = log_mock.call_args.args[2]
        self.assertEqual(params["class"], "ResultAction, ResultAction")
        self.assertEqual(params["action_id"], "set_context, player_whats_playing_action")
        self.assertEqual(params["commands"], "ANSWER_TO_USER")

        with patch("core.basic_models.scenarios.base_scenario.log") as log_mock:
            await scenario.get_action_results(make_user(True), None, [empty_action, empty_action])
        self.assertEqual([c.args[0] % c.args[2] for c in log_mock.call_args_list],
                         ["player_whats_playing: actions set_context, set_context (no commands)"])

        with patch("core.basic_models.scenarios.base_scenario.log") as log_mock:
            await scenario.get_action_results(make_user(True), None, [branch_action])
        self.assertEqual(log_mock.call_count, 0)

        second = Mock(action_id=None)
        second.name = "MUSIC_GET_PLAYLIST_REQUEST"
        two_commands = ResultAction({"type": "music_b2c_action", "result": [command, second]})
        with patch("core.basic_models.scenarios.base_scenario.log") as log_mock:
            await scenario.get_action_results(make_user(True), None, [two_commands])
        self.assertEqual([c.args[0] % c.args[2] for c in log_mock.call_args_list], [
            "player_whats_playing: actions music_b2c_action -> [ANSWER_TO_USER, MUSIC_GET_PLAYLIST_REQUEST]",
        ])

        with patch("core.basic_models.scenarios.base_scenario.log") as log_mock:
            await scenario.get_action_results(make_user(False), None, [scenario_action])
        self.assertEqual(messages(log_mock), ["called action: %(class)s", "action result name: %(name)s"])

    async def test_called_action_exception(self):
        class FailingAction(ResultAction):
            async def run(self, user, text_preprocessing_result, params=None):
                raise RuntimeError("fail")

        scenario = BaseScenario(scenario_items(), id="music")
        actions_list = [ResultAction({"type": "set_context", "result": []}), FailingAction({"type": "broken"})]
        with patch("core.basic_models.scenarios.base_scenario.log") as log_mock, self.assertRaises(RuntimeError):
            await scenario.get_action_results(make_user(True), None, actions_list)
        self.assertEqual([c.args[0] % c.args[2] for c in log_mock.call_args_list],
                         ["music: actions set_context, broken -> exception"])
        self.assertIsNone(current_scenario_id.get())

    async def test_current_scenario_during_action(self):
        seen = []

        class SpyAction(ResultAction):
            async def run(self, user, text_preprocessing_result, params=None):
                seen.append(current_scenario_id.get())
                return []

        scenario = BaseScenario(scenario_items(), id="music")
        with patch("core.basic_models.scenarios.base_scenario.log"):
            await scenario.get_action_results(make_user(True), None, [SpyAction({})])
            await scenario.get_action_results(make_user(False), None, [SpyAction({})])
        self.assertEqual(seen, ["music", None])
        self.assertIsNone(current_scenario_id.get())

    def test_extract_by_field_filler(self):
        scenario = FormFillingScenario(scenario_items(form="player_whats_playing_form"), id="player_whats_playing")
        field_descr = Mock()
        field_descr.requirement.check.return_value = True
        field_descr.filler.run.side_effect = lambda *args: current_field_key.get()

        with patch("scenarios.scenario_descriptions.form_filling_scenario.log") as log_mock:
            result = scenario._extract_by_field_filler("shazam_filter", field_descr, None, make_user(True), {})
        self.assertEqual(result, {"shazam_filter": "shazam_filter"})
        log_mock.assert_not_called()
        self.assertIsNone(current_field_key.get())

        with patch("scenarios.scenario_descriptions.form_filling_scenario.log") as log_mock:
            result = scenario._extract_by_field_filler("shazam_filter", field_descr, None, make_user(False), {})
        self.assertEqual(result, {"shazam_filter": None})
        self.assertTrue(messages(log_mock)[0].startswith("FormFillingScenario.extract: field"))

    def test_extracted_data(self):
        for enabled, expected in (
                (True, "Extracted data (scenario %(scenario_id)s, form %(form_id)s), %(extracted_filled)s"),
                (False, "Extracted data=%(data_extracted_str)s"),
        ):
            scenario = FormFillingScenario(scenario_items(form="form_id"), id="scenario_id")
            scenario._get_form = Mock()
            data = {"shazam_filter": "трек играет", "command": None, "genres": [], "liked": False}
            scenario._extract_data = Mock(return_value=data)
            scenario._validate_extracted_data = Mock(side_effect=RuntimeError("stop"))
            with patch("scenarios.scenario_descriptions.form_filling_scenario.log") as log_mock, \
                    self.assertRaises(RuntimeError):
                self.loop_run(scenario.run(None, make_user(enabled), {}))
            self.assertEqual(messages(log_mock), [expected])
            params = log_mock.call_args.args[2]
            self.assertEqual(params["data_extracted_str"], str(data))
            if enabled:
                self.assertEqual(params["scenario_id"], "scenario_id")
                self.assertEqual(params["form_id"], "form_id")
                self.assertEqual(params["extracted_filled"],
                                 "filled 2 of 4:\n  shazam_filter = 'трек играет'\n  liked = False")

    def test_extracted_data_nothing_filled(self):
        self.assertIsNone(FormFillingScenario._format_filled_data({"command": None, "genres": []}))

    @staticmethod
    def loop_run(coro):
        import asyncio
        return asyncio.new_event_loop().run_until_complete(coro)


class TestUserLoadLog(unittest.TestCase):
    def initialize(self, enabled):
        user = User.__new__(User)
        user.settings = {"template_settings": {"new_logs_enabled": enabled}}
        user._db_data_length = 1234
        user.id = "uid"
        user.private_vars = Mock(get=Mock(return_value=28))
        user.behaviors = Mock()
        with patch("scenarios.user.user_model.log") as log_mock:
            user._initialize()
        return log_mock

    def test_user_length(self):
        log_mock = self.initialize(True)
        self.assertEqual(log_mock.call_args.args[0], "%(class_name)s LOAD user %(uid)s: db_version = %(db_version)s, "
                                                      "user_length = %(user_length)s.")
        self.assertEqual(log_mock.call_args.kwargs["params"]["user_length"], 1234)
        self.assertEqual(log_mock.call_args.kwargs["params"]["db_version"], "28")

        log_mock = self.initialize(False)
        self.assertNotIn("user_length", log_mock.call_args.args[0])
        self.assertNotIn("user_length", log_mock.call_args.kwargs["params"])


class TestBehaviorLogs(unittest.IsolatedAsyncioTestCase):
    def make_behaviors(self, enabled):
        description = Mock()
        description.timeout.return_value = 7
        description.get_expire_time_from_now.return_value = time.time() + 7
        user = make_user(enabled)
        user.local_vars.values = {}
        return Behaviors({}, {"giga_turn_on_music_behaviour": description}, user)

    def test_add(self):
        for enabled, expected_calls in ((True, 0), (False, 1)):
            behaviors = self.make_behaviors(enabled)
            with patch("scenarios.behaviors.behaviors.log") as log_mock:
                behaviors.add("callback", "giga_turn_on_music_behaviour", "turn_on_music")
            self.assertEqual(log_mock.call_count, expected_calls)
            self.assertEqual(behaviors.get_callback("callback").scenario_id, "turn_on_music")

    def test_save_behavior_timeouts(self):
        for enabled, expected_key in ((True, "behavior_add"), (False, "adding_local_timeout")):
            main_loop = KafkaMainLoop.__new__(KafkaMainLoop)
            main_loop._timers = {}
            main_loop.loop = Mock()
            main_loop.put_to_queue = Mock()
            user = make_user(enabled)
            user.behaviors.get_behavior_timeouts.return_value = [(time.time() + 7, "callback")]
            user.behaviors.get_callback.return_value = Callback(
                "giga_turn_on_music_behaviour", 1796290681, "turn_on_music", {}, {}, "host"
            )
            with patch("smart_kit.start_points.main_loop_kafka.log") as log_mock:
                main_loop.save_behavior_timeouts(user, Mock(), "main")
            params = log_mock.call_args.kwargs["params"]
            self.assertEqual(params["key_name"], expected_key)
            self.assertAlmostEqual(params["when"], 7, delta=1)
            if enabled:
                self.assertEqual(params["behavior_id"], "giga_turn_on_music_behaviour")
                self.assertEqual(params["expiration_time"], 1796290681)
                self.assertTrue(log_mock.call_args.args[0].startswith("behavior.add:"))


class TestTimingsLog(unittest.TestCase):
    def test_timings_message_and_params(self):
        timings = {"key_name": "timings", "worker_id": "worker-7", "worker_from_last_message_ms": 14179,
                   "worker_previous_cycle_ms": 14179}
        timings["mid"] = 1796289548495615000
        for key, value in (("waiting_in_queue_ms", 12.6), ("loading_from_cache_ms", 3.4), ("scenario_ms", 12.1),
                           ("saving_to_cache_ms", 4.2), ("publishing_ms", 2.9)):
            KafkaMainLoop._add_timing(timings, key, value)

        self.assertEqual(timings["loading_from_cache_ms"], 3.4)
        self.assertEqual(timings["loading_time_ms"], 3.4)
        self.assertEqual(timings["script_time_ms"], 12.1)
        self.assertEqual(
            KafkaMainLoop._timings_message(timings),
            "Timings worker worker-7, mid 1796289548495615000:\n"
            "Worker previous cycle time: 14179 msecs\n"
            "Waiting in queue time: 12.6 msecs\n"
            "Loading from cache time: 3.4 msecs\n"
            "Scenario time: 12.1 msecs\n"
            "Saving to cache time: 4.2 msecs\n"
            "Publishing time: 2.9 msecs",
        )


class TestProcessBehaviorLog(unittest.IsolatedAsyncioTestCase):
    async def test_got_callback_id_removed(self):
        old_message = "%(class_name)s.run: got callback_id %(behavior_callback_id)s."
        for enabled, expected in ((True, []), (False, [old_message])):
            user = make_user(enabled)
            user.behaviors.has_callback.return_value = False
            with patch("scenarios.actions.action.log") as log_mock:
                await ProcessBehaviorAction({}).run(user, None, {})
            self.assertEqual([m for m in messages(log_mock) if "got callback_id" in m], expected)


class TestWorkerTimingsContext(unittest.IsolatedAsyncioTestCase):
    async def test_process_message_signature_unchanged(self):
        seen = {}

        class LegacyMainLoop(KafkaMainLoop):
            async def process_message(self, mq_message, consumer, kafka_key, stats):
                seen["args"] = (mq_message, consumer, kafka_key, stats)
                seen["timings"] = main_loop_kafka._worker_timings.get()

        main_loop = LegacyMainLoop.__new__(LegacyMainLoop)
        main_loop.consumers = {"main": "consumer"}
        main_loop.concurrent_messages = 0
        mq_message = Mock(headers=[])
        log_params = {"key_name": "timings", "worker_id": "worker-7", "worker_previous_cycle_ms": 5}
        await main_loop.do_incoming_handling({"mq_message": mq_message, "kafka_key": "main"},
                                             {"worker_id": "worker-7", "stats": "stats", "log_params": log_params})
        self.assertEqual(seen["args"], (mq_message, "consumer", "main", "stats"))
        self.assertEqual(seen["timings"], log_params)
        self.assertIsNone(main_loop_kafka._worker_timings.get())

    def test_behavior_log_error_falls_back_and_keeps_timer(self):
        main_loop = KafkaMainLoop.__new__(KafkaMainLoop)
        main_loop._timers = {}
        main_loop.loop = Mock()
        main_loop.put_to_queue = Mock()
        user = make_user(True)
        user.behaviors.get_behavior_timeouts.return_value = [(time.time() + 7, "callback")]
        user.behaviors.get_callback.side_effect = AttributeError
        with patch("smart_kit.start_points.main_loop_kafka.log") as log_mock:
            main_loop.save_behavior_timeouts(user, Mock(), "main")
        self.assertEqual(log_mock.call_args.kwargs["params"]["key_name"], "adding_local_timeout")
        self.assertIn("callback", main_loop._timers)


class TestTextFitsFieldKey(unittest.TestCase):
    def test_check_field(self):
        register_test_factories()
        scenario = FormFillingScenario(scenario_items(form="form_id"), id="scenario_id")
        field = Mock()
        field.description.id = "shazam_filter"
        field.check_can_be_filled.side_effect = lambda *args: current_field_key.get()
        scenario._field = Mock(return_value=field)
        for enabled, expected in ((True, "shazam_filter"), (False, None)):
            user = make_user(enabled)
            self.assertEqual(scenario._check_field(None, user, {}), expected)
            self.assertIsNone(current_field_key.get())


class TestHandlerRespondLog(unittest.IsolatedAsyncioTestCase):
    async def run_handler(self, enabled, has_callback):
        user = make_user(enabled)
        user.message.callback_id = "callback"
        user.behaviors.has_callback.return_value = has_callback
        user.behaviors.get_callback_action_params.return_value = {
            "to_message_name": "MUSIC_GET_PLAYLIST_REQUEST", "send_timestamp": time.time() - 0.2,
        }
        action = Mock()
        action.run = AsyncMock(return_value=[])
        user.descriptions = {"external_actions": {"process_behavior_and_run_scenario": action}}
        handler = HandlerRespond("app", action_name="process_behavior_and_run_scenario")
        with patch("smart_kit.handlers.handle_respond.log") as log_mock, \
                patch("smart_kit.handlers.handler_base.monitoring"):
            await handler.run({}, user)
        return log_mock.call_args_list[0].args

    async def test_respond_log(self):
        message, _, params = await self.run_handler(True, True)
        self.assertEqual(message, "HandlerRespond on %(to_message_name)s: process_time %(process_time)s ms")
        self.assertEqual(params["key_name"], "process_time")
        self.assertEqual(params["action_name"], "process_behavior_and_run_scenario")
        self.assertGreaterEqual(params["process_time"], 200)

        message, _, params = await self.run_handler(False, True)
        self.assertEqual(message, "HandlerRespond with action %(action_name)s started respond on %(to_message_name)s")

        message, _, _ = await self.run_handler(True, False)
        self.assertEqual(message, "HandlerRespond without callback")
        message, _, _ = await self.run_handler(False, False)
        self.assertEqual(message, "HandlerRespond with action %(action_name)s started without callback")


class TestEmptyAndFieldLogs(unittest.TestCase):
    def test_empty_extracted_data_not_logged(self):
        register_test_factories()
        for enabled, data, expected in (
                (True, {}, []),
                (True, {"play_a_song": None}, []),
                (False, {}, ["Extracted data=%(data_extracted_str)s"]),
        ):
            scenario = FormFillingScenario(scenario_items(form="empty_form"), id="music")
            scenario._get_form = Mock()
            scenario._extract_data = Mock(return_value=data)
            scenario._validate_extracted_data = Mock(side_effect=RuntimeError("stop"))
            with patch("scenarios.scenario_descriptions.form_filling_scenario.log") as log_mock, \
                    self.assertRaises(RuntimeError):
                TestScenarioLogs.loop_run(scenario.run(None, make_user(enabled), {}))
            self.assertEqual(messages(log_mock), expected)

    def test_field_filled_log(self):
        for enabled, expected_calls in ((True, 0), (False, 1)):
            description = Mock(id="age", available=True, default_value=None)
            description.name = "age"
            field = BasicField(description, {}, make_user(enabled), lifetime=None)
            with patch("scenarios.scenario_models.field.field.log") as log_mock:
                field.fill("adult")
            self.assertEqual(field.value, "adult")
            self.assertEqual(log_mock.call_count, expected_calls)


class TestUserFallbackLog(unittest.IsolatedAsyncioTestCase):
    def test_log_without_user_uses_current_user(self):
        user = make_user(True)
        with patch("logging.Logger.isEnabledFor", return_value=True), patch("logging.Logger.log"), \
                patch.object(logger_utils.LoggerMessageCreator, "make_message", return_value={}) as make_message:
            logger_utils.log("without user")
            with user_logging(user):
                logger_utils.log("without user")
                logger_utils.log("with other user", user="other")
            logger_utils.log("after block")
        self.assertEqual([c.args[0] for c in make_message.call_args_list], [None, user, "other", None])

    def test_user_logging_only_when_enabled(self):
        with user_logging(make_user(False)):
            self.assertIsNone(current_log_user.get())
        user = make_user(True)
        with user_logging(user):
            self.assertIs(current_log_user.get(), user)
        self.assertIsNone(current_log_user.get())

    async def test_answer_sets_current_user(self):
        for enabled in (True, False):
            user = make_user(enabled)
            user.load_error = False
            seen = []

            async def run(payload, run_user):
                seen.append(current_log_user.get())

            model = SmartAppModel.__new__(SmartAppModel)
            model.get_handler = Mock(return_value=Mock(run=run))
            await model.answer(Mock(), user)
            self.assertEqual(seen, [user if enabled else None])


class TestMoreNewLogs(unittest.TestCase):
    def test_history_disabled_warning(self):
        for enabled, expected_calls in ((True, 0), (False, 1)):
            with patch("scenarios.scenario_models.history.history.log") as log_mock:
                History({}, Mock(enabled=False), make_user(enabled))
            self.assertEqual(log_mock.call_count, expected_calls)

    def test_approve_filler(self):
        filler = ApproveFiller.__new__(ApproveFiller)
        filler.yes_words_normalized = {"да"}
        filler.no_words_normalized = {"нет", "не"}
        for text, enabled, expected in (
                ("да", True, 'Filler: %(filler)s: yes, "%(tokenized_string)s" is in yes_words'),
                ("да", False, "Filler: %(filler)s, normalized_text: %(tokenized_string)s, "
                              "self.yes_words: %(yes_words)s"),
                ("нет не надо", True, "Filler: %(filler)s: no, matched no_words %(matched_no_words)s"),
                ("нет не надо", False, "Filler: %(filler)s, normalized_text: %(tokenized_string)s, "
                                       "self.no_words: %(no_words)s"),
        ):
            tpr = Mock(spec=TextPreprocessingResult, tokenized_string=text, words_tokenized_set=set(text.split()))
            with patch("scenarios.scenario_models.field.field_filler_description.log") as log_mock:
                filler.extract(tpr, make_user(enabled))
            self.assertEqual(log_mock.call_args.args[0], expected)
            params = log_mock.call_args.args[2]
            self.assertIn("yes_words" if text == "да" else "no_words", params)
            if enabled and text != "да":
                self.assertEqual(params["matched_no_words"], ["не", "нет"])

    def test_behavior_success_message(self):
        for scenario_id, enabled, expected in (
                ("music_general", True, "Behavior %(behavior_id)s success on %(to_message_name)s, "
                                        "scenario %(chosen_scenario)s"),
                (None, True, "Behavior %(behavior_id)s success on %(to_message_name)s"),
                ("music_general", False, "Behaviors.success: found valid behavior %(behavior_id)s with scenario_id "
                                         "%(chosen_scenario)s for callback %(behavior_callback_id)s with "
                                         "to_message_name %(to_message_name)s"),
        ):
            user = MagicMock()
            user.settings.__getitem__.side_effect = {"template_settings": {"new_logs_enabled": enabled}}.__getitem__
            behaviors = Behaviors({}, {"behavior": Mock(id="behavior")}, user)
            behaviors._get_callback = Mock(return_value=Mock(behavior_id="behavior", scenario_id=scenario_id))
            with patch("scenarios.behaviors.behaviors.log") as log_mock:
                behaviors._log_callback("callback", "behavior_success", Mock(), "success", {"to_message_name": "X"})
            self.assertEqual(log_mock.call_args.args[0], expected)
            self.assertEqual(log_mock.call_args.kwargs["params"]["behavior_callback_id"], "callback")

    def test_user_save_message(self):
        for enabled, expected in (
                (True, "%(class_name)s SAVE user %(uid)s: db_version = %(db_version)s, user_length = %(user_length)s."),
                (False, "%(class_name)s.raw USER %(uid)s SAVE db_version = %(db_version)s. "
                        "Saving User %(uid)s. Serialized utf8 json length is %(user_length)s symbols."),
        ):
            user = User.__new__(User)
            user.settings = {"template_settings": {"new_logs_enabled": enabled}}
            user.id = "uid"
            user.private_vars = Mock(get=Mock(return_value=3))
            with patch.object(User, "raw", new_callable=PropertyMock, return_value={"a": 1}), \
                    patch("core.model.base_user.log") as log_mock:
                user.raw_str
            self.assertEqual(log_mock.call_args.args[0], expected)
            self.assertEqual(log_mock.call_args.args[2]["user_length"], len('{"a": 1}'))


class TestErrorLogs(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def call_in_except(func, *args):
        try:
            raise ValueError("boom")
        except ValueError:
            return func(*args)

    def test_action_run_error(self):
        action = ResultAction({"type": "music_b2c_action"})
        for enabled, scenario_id, expected in (
                (True, "music_b2c", "exc_handler: %(scenario_id)s: action %(action_id)s failed: %(exception)s. "
                                    "Return None."),
                (True, None, "exc_handler: action %(action_id)s failed: %(exception)s. Return None."),
                (False, "music_b2c", "exc_handler: Action failed to run. Return None. MESSAGE: %(masked_message)s."),
        ):
            token = current_scenario_id.set(scenario_id)
            try:
                with patch("core.basic_models.actions.basic_actions.log") as log_mock:
                    self.assertIsNone(self.call_in_except(action.on_run_error, None, make_user(enabled)))
            finally:
                current_scenario_id.reset(token)
            message, _, params = log_mock.call_args.args
            self.assertEqual(message, expected)
            self.assertIn("masked_message", params)
            self.assertEqual(params["key_name"], "handled_exception")
            self.assertTrue(log_mock.call_args.kwargs["exc_info"])
            if enabled:
                self.assertEqual(params["exception"], "ValueError: boom")
                self.assertEqual(params["action_id"], "music_b2c_action")

    def test_requirement_check_error(self):
        requirement = FixedRequirement({"type": "fixed", "result": True}, id="giga_requirement")
        requirement._on_check_error_result = Mock(return_value=False)
        for enabled, expected in (
                (True, "exc_handler: requirement %(requirement_id)s failed to check: %(exception)s. "
                       "Return %(result)s."),
                (False, "exc_handler: Requirement FAILED to check. Return %(result)s. MESSAGE: %(masked_message)s."),
        ):
            with patch("core.basic_models.requirement.basic_requirements.log") as log_mock:
                self.call_in_except(requirement.on_check_error, None, make_user(enabled))
            message, _, params = log_mock.call_args.args
            self.assertEqual(message, expected)
            self.assertIn("masked_message", params)
            if enabled:
                self.assertEqual(params["requirement_id"], "giga_requirement")
                self.assertEqual(params["exception"], "ValueError: boom")

    def test_filler_extract_error(self):
        filler = ApproveFiller.__new__(ApproveFiller)
        for enabled, field_key, expected in (
                (True, "shazam_filter", "exc_handler: %(field_key)s: filler %(filler)s failed to extract: "
                                        "%(exception)s. Return None."),
                (True, None, "exc_handler: filler %(filler)s failed to extract: %(exception)s. Return None."),
                (False, None, "exc_handler: ApproveFiller failed to extract. Return None. "
                              "MESSAGE: %(masked_message)s."),
        ):
            token = current_field_key.set(field_key)
            try:
                with patch("scenarios.scenario_models.field.field_filler_description.log") as log_mock:
                    self.call_in_except(filler.on_extract_error, None, make_user(enabled))
            finally:
                current_field_key.reset(token)
            message, _, params = log_mock.call_args.args
            self.assertEqual(message, expected)
            if enabled:
                self.assertEqual(params["exception"], "ValueError: boom")

    async def test_answer_error(self):
        for enabled, expected in (
                (True, "exc_handler: Failed to process message %(message_name)s: %(exception)s"),
                (False, "exc_handler: Failed to process message. Exception occurred. Fail in MESSAGE: "
                        "%(masked_message)s"),
        ):
            model = SmartAppModel.__new__(SmartAppModel)
            model.app_name = "music"
            user = make_user(enabled)
            user.settings["template_settings"]["debug_info"] = False
            user.message.type = "MESSAGE_TO_SKILL"
            user.descriptions = {"external_actions": {"exception_action": Mock(run=AsyncMock(return_value=[]))}}
            with patch("smart_kit.models.smartapp_model.log") as log_mock, \
                    patch("smart_kit.models.smartapp_model.get_callback_action_params", return_value={}):
                try:
                    raise ValueError("boom")
                except ValueError:
                    await model.on_answer_error(Mock(), user)
            message, _, params = log_mock.call_args.args
            self.assertEqual(message, expected)
            self.assertIn("masked_message", params)
            if enabled:
                self.assertEqual(params["message_name"], "MESSAGE_TO_SKILL")
                self.assertEqual(params["exception"], "ValueError: boom")

    def test_on_error_failure_is_logged(self):
        from core.utils.exception_handlers import exc_handler

        class Broken:
            @exc_handler(on_error_obj_method_name="on_error")
            def run(self):
                raise ValueError("boom")

            def on_error(self):
                raise RuntimeError("handler failed")

        with patch("core.logging.logger_utils.log") as log_mock, patch("builtins.print") as print_mock:
            Broken().run()
            with user_logging(make_user(True)):
                Broken().run()
        self.assertEqual(print_mock.call_count, 1)
        self.assertEqual(log_mock.call_count, 1)
        self.assertEqual(log_mock.call_args.kwargs["params"], {"handler": "on_error", "class_name": "Broken"})
        self.assertTrue(log_mock.call_args.kwargs["exc_info"])

    def test_mq_message_log_ids(self):
        mq_message = Mock(value=b'{"messageId": 123, "messageName": "MESSAGE_TO_SKILL", "payload": {"x": 1}}')
        self.assertEqual(KafkaMainLoop._mq_message_log_ids(mq_message),
                         {"message_id": 123, "message_name": "MESSAGE_TO_SKILL"})
        self.assertEqual(KafkaMainLoop._mq_message_log_ids(Mock(value=b"not json")), {})
        self.assertEqual(KafkaMainLoop._mq_message_log_ids(None), {})
