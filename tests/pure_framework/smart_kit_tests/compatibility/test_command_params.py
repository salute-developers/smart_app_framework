import json
import unittest
from types import SimpleNamespace
from unittest.mock import create_autospec

from pydantic import BaseModel

from scenarios.user.reply_selector.reply_selector import ReplySelector
from smart_kit.lib.command_params.command_params import CommandParams


class CommandParamsTest(unittest.TestCase):
    static_methods = ("add_static_text", "add_static_voice", "add_static_text_voice")

    def make_user(self, extended=False, text="Hello"):
        if extended:
            def get_text(bundle_name, bundle_key, bundle_keys, freeze_random, reply_params):
                pass
        else:
            def get_text(bundle_name, bundle_key):
                pass
        selector = SimpleNamespace(get_text_by_key=create_autospec(get_text, return_value=text))
        return SimpleNamespace(gender_selector=selector)

    def assert_reply(self, command, method, ssml=False):
        if method != "add_static_text":
            self.assertEqual(command.raw["pronounceText"], "Hello")
            self.assertEqual(command.pronounce_text_type, "application/ssml" if ssml else None)
        if method != "add_static_voice":
            self.assertEqual(command.raw["items"], [{"bubble": {"text": "Hello"}}])

    def test_existing_defaults_are_preserved(self):
        command = CommandParams()
        self.assertEqual(command.raw, {})
        self.assertEqual(command.intent, "")
        self.assertIsNone(command.activate_app_info)

    def test_extended_defaults_are_opt_in(self):
        command = CommandParams(legacy_behavior=False)
        self.assertEqual(command.intent, [])
        self.assertEqual(command.raw, {"activate_app_info": True})
        command.intent.append("intent")
        self.assertEqual(CommandParams(legacy_behavior=False).intent, [])

    def test_explicit_values_override_defaults_and_fields_round_trip(self):
        payload = {
            "intent": ["test"], "activate_app_info": False,
            "app_info": {"systemName": "app"}, "direct_answer_to_user": True,
            "reactivity_content": {"text": "react"}, "skill_reactivity_content": {"text": "skill"},
            "finished": False, "auto_listening": False,
        }
        for legacy in (True, False):
            with self.subTest(legacy=legacy):
                self.assertEqual(CommandParams(payload, legacy_behavior=legacy).raw, payload)
                command = CommandParams({"intent": None, "activate_app_info": None}, legacy_behavior=legacy)
                self.assertIsNone(command.intent)
                self.assertEqual(command.raw, {})

    def test_existing_empty_text_errors_are_preserved(self):
        for method in ("add_voice", "add_text", "add_text_voice"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                getattr(CommandParams(), method)("")
        with self.assertRaises(AttributeError):
            CommandParams().add_text(None)

    def test_extended_empty_text_does_not_change_payload(self):
        for method in ("add_voice", "add_text", "add_text_voice"):
            for text in ("", None):
                with self.subTest(method=method, text=text):
                    command = CommandParams(legacy_behavior=False)
                    command.add_text_voice("Existing")
                    before = json.dumps(command.raw)
                    getattr(command, method)(text)
                    self.assertEqual(json.dumps(command.raw), before)

    def test_voice_auto_ssml_is_preserved_only_in_legacy_mode(self):
        for legacy in (True, False):
            for text in ("Hello'", "<speak>Hello</speak>"):
                with self.subTest(legacy=legacy, text=text):
                    command = CommandParams(legacy_behavior=legacy)
                    command.add_voice(text)
                    self.assertEqual(command.pronounce_text, text)
                    self.assertEqual(command.pronounce_text_type, "application/ssml" if legacy else None)

    def test_explicit_ssml_and_bubble_conversion_in_both_modes(self):
        for legacy in (True, False):
            with self.subTest(legacy=legacy):
                command = CommandParams(legacy_behavior=legacy)
                command.add_text_voice("<speak>Hello'.</speak>", is_ssml=True)
                self.assertEqual(command.pronounce_text_type, "application/ssml")
                self.assertEqual(command.items, [{"bubble": {"text": "Hello"}}])

    def test_invalid_nonempty_bubble_still_raises(self):
        for legacy in (True, False):
            with self.subTest(legacy=legacy), self.assertRaises(ValueError):
                CommandParams(legacy_behavior=legacy).add_text("'")

    def test_static_replies_accept_both_selectors_without_options(self):
        for method in self.static_methods:
            for extended in (True, False):
                with self.subTest(method=method, extended=extended):
                    command = CommandParams()
                    user = self.make_user(extended)
                    getattr(command, method)(user, "bundle", "key")
                    self.assert_reply(command, method)
                    args = ("bundle", "key", [], 0, None) if extended else ("bundle", "key")
                    user.gender_selector.get_text_by_key.assert_called_once_with(*args)

    def test_legacy_positional_and_keyword_ssml(self):
        for method in self.static_methods:
            for extended in (True, False):
                for positional in (True, False):
                    for ssml in (True, False):
                        with self.subTest(method=method, extended=extended, positional=positional,
                                          ssml=ssml):
                            command = CommandParams()
                            user = self.make_user(extended)
                            args = (ssml,) if positional else ()
                            kwargs = {} if positional else {"is_ssml": ssml}
                            getattr(command, method)(user, "bundle", "key", *args, **kwargs)
                            self.assert_reply(command, method, ssml)
                            call_args = ("bundle", "key", [], 0, None) if extended else (
                            "bundle", "key")
                            user.gender_selector.get_text_by_key.assert_called_once_with(*call_args)

    def test_extended_positional_and_keyword_options(self):
        for method in self.static_methods:
            for key in ("key", ["key", "other"]):
                for positional in (True, False):
                    for freeze in (0, 1, 7):
                        with self.subTest(method=method, key=key, positional=positional, freeze=freeze):
                            command = CommandParams()
                            user = self.make_user(extended=True)
                            params = {"name": "Alice"}
                            args = (freeze, params, True) if positional else ()
                            kwargs = {} if positional else {
                                "freeze_random": freeze, "reply_params": params, "is_ssml": True,
                            }
                            getattr(command, method)(user, "bundle", key, *args, **kwargs)
                            self.assert_reply(command, method, ssml=True)
                            user.gender_selector.get_text_by_key.assert_called_once_with(
                                "bundle", key, key if isinstance(key, list) else [], freeze, params
                            )

    def test_integer_fourth_argument_is_freeze_random(self):
        for method in self.static_methods:
            with self.subTest(method=method):
                command = CommandParams()
                user = self.make_user(extended=True)
                getattr(command, method)(user, "bundle", "key", 1)
                self.assert_reply(command, method, ssml=False)
                user.gender_selector.get_text_by_key.assert_called_once_with("bundle", "key", [], 1, None)

    def test_extended_options_are_not_silently_dropped_for_legacy_selector(self):
        cases = ((["key"], {}), ("key", {"freeze_random": 1}), ("key", {"reply_params": {}}))
        for method in self.static_methods:
            for key, kwargs in cases:
                with self.subTest(method=method, key=key, kwargs=kwargs):
                    user = self.make_user()
                    with self.assertRaisesRegex(TypeError, "must support"):
                        getattr(CommandParams(), method)(user, "bundle", key, **kwargs)
                    user.gender_selector.get_text_by_key.assert_not_called()

    def test_selector_type_error_is_not_swallowed_or_retried(self):
        for extended in (True, False):
            with self.subTest(extended=extended):
                user = self.make_user(extended)
                user.gender_selector.get_text_by_key.side_effect = TypeError("inside selector")
                with self.assertRaisesRegex(TypeError, "inside selector"):
                    CommandParams().add_static_text(user, "bundle", "key")
                user.gender_selector.get_text_by_key.assert_called_once()

    def test_static_replies_work_with_framework_reply_selector(self):
        user = SimpleNamespace(
            descriptions={"bundles": {"bundle": {"key": ["Hello"]}}},
            message=SimpleNamespace(payload={}), parametrizer=SimpleNamespace(collect=lambda: {}),
        )
        user.gender_selector = ReplySelector({}, user)
        for method in self.static_methods:
            with self.subTest(method=method):
                command = CommandParams()
                getattr(command, method)(user, "bundle", "key", True)
                self.assert_reply(command, method, ssml=True)

    def test_function_result_accepts_both_name_keywords_and_positional_call(self):
        for kwargs in ({"function_name": "lookup"}, {"name": "lookup"},
                       {"function_name": "lookup", "name": "lookup"}, {}):
            with self.subTest(kwargs=kwargs):
                command = CommandParams()
                args = () if kwargs else ("lookup",)
                command.add_function_result(*args, content={"answer": "Привет"}, **kwargs)
                self.assertEqual(command.raw["function_result"], {
                    "name": "lookup", "content": '{"answer": "Привет"}',
                })

    def test_function_result_supports_pydantic_with_both_names(self):
        class Result(BaseModel):
            answer: str
            optional: str | None = None
            default: int = 5

        for keyword in ("function_name", "name"):
            with self.subTest(keyword=keyword):
                command = CommandParams()
                command.add_function_result(**{keyword: "lookup"}, content=Result(answer="yes", optional=None))
                self.assertEqual(json.loads(command.function_result["content"]), {"answer": "yes"})

    def test_function_result_rejects_missing_or_conflicting_arguments(self):
        for kwargs in ({}, {"name": "lookup"}, {"content": {}},
                       {"function_name": "lookup", "name": "other", "content": {}}):
            with self.subTest(kwargs=kwargs), self.assertRaises(TypeError):
                CommandParams().add_function_result(**kwargs)

    def test_function_result_accepts_original_two_positional_arguments(self):
        command = CommandParams()
        command.add_function_result("lookup", {"value": 1})
        self.assertEqual(command.function_result, {"name": "lookup", "content": '{"value": 1}'})

    def test_memory_accepts_both_layouts_and_keeps_mixed_layout_in_sync(self):
        for partition in ({"action": {"params": {"data": "old", "keep": True}}}, {"data": "old"},
                          {"action": {"params": {"data": "old"}}, "data": "old"}, {}):
            with self.subTest(partition=partition):
                command = CommandParams({"memory": [{"partitionData": [partition]}]})
                command.set_memory({"value": "текст"})
                if "action" in partition:
                    self.assertEqual(json.loads(partition["action"]["params"]["data"]), {"value": "текст"})
                if "data" in partition:
                    self.assertEqual(json.loads(partition["data"]), {"value": "текст"})

    def test_policy_helpers_and_run_app(self):
        command = CommandParams()
        command.add_policy_app_info()
        command.add_policy_run_app_parameters()
        self.assertEqual(command.raw, {})
        command.add_policy_app_info(system_name="app", project_id="project")
        command.add_policy_run_app_parameters(action_id="start", parameters={"value": 1})
        self.assertEqual(command.raw["server_action"], {
            "app_info": {"systemName": "app", "projectId": "project"},
            "action_id": "start", "parameters": {"value": 1},
        })
        command.send_policy_run_app("other", "run")
        self.assertTrue(command.raw["finished"])
        self.assertEqual(command.raw["server_action"], {"app_info": {"systemName": "other"}, "action_id": "run"})

    def test_smart_app_data_error(self):
        command = CommandParams()
        command.add_smart_app_data_error()
        self.assertEqual(command.items, [{"command": {
            "type": "smart_app_data", "smart_app_data": {"command": "ERROR", "error": "internal"},
        }}])

    def test_led_sequence_and_file_without_duration_are_preserved(self):
        command = CommandParams()
        command.add_led_item_file("animation", "hash")
        command.add_led_sequence([{"type": "text", "text": "hello", "duration": 2}])
        self.assertEqual(command.raw["led_display"], {"sequence": [
            {"type": "file", "file": "animation", "sha256_hash": "hash"},
            {"type": "text", "text": "hello", "duration": 2},
        ]})