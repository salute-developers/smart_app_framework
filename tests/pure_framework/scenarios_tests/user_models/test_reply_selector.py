import random
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.basic_models.variables.variables import Variables
from core.unified_template.unified_template import UnifiedTemplate
from scenarios.user.reply_selector.reply_selector import DEFAULT_CHARACTER_NAME, ReplySelector
from smart_kit.lib.command_params.base import CommandParams


class ReplySelectorTest(unittest.TestCase):
    random_path = "scenarios.user.reply_selector.reply_selector.random.randint"

    def make_selector(self, bundle, payload=None, variables=None, params=None):
        user = SimpleNamespace(
            descriptions={"bundles": {"bundle": bundle}},
            message=SimpleNamespace(payload=payload or {}),
            variables=variables if variables is not None else {},
            parametrizer=SimpleNamespace(collect=Mock(return_value=params or {"name": "Аня"})),
        )
        selector = ReplySelector({}, user)
        user.gender_selector = selector
        return selector, user

    def test_original_two_argument_call_renders_jinja(self):
        selector, user = self.make_selector({"key": ["Привет, {{ name }}!"]})
        self.assertEqual(selector.get_text_by_key("bundle", "key"), "Привет, Аня!")
        user.parametrizer.collect.assert_called_once_with()
        self.assertIsNone(selector.raw)

    def test_original_default_key_and_keyword_call(self):
        selector, _ = self.make_selector({"": ["Default"], "key": ["Named"]})
        self.assertEqual(selector.get_text_by_key("bundle"), "Default")
        self.assertEqual(selector.get_text_by_key(bundle_name="bundle", reply_key="key"), "Named")

    def test_unified_template_descriptions_remain_supported(self):
        selector, _ = self.make_selector({"key": [{
            "type": "unified_template", "template": "Hello, {{ name }}!", "loader": "str",
        }]})
        self.assertEqual(selector.get_text_by_key("bundle", "key"), "Hello, Аня!")

    def test_rendered_reply_preserves_original_jinja_semantics(self):
        selector, _ = self.make_selector({"key": ["{% if name %}{{ name|upper }}{% endif %}\n"]})
        self.assertEqual(selector.get_text_by_key("bundle", "key"), "АНЯ")

    def test_both_extended_positional_and_keyword_arguments(self):
        for positional in (True, False):
            with self.subTest(positional=positional):
                selector, user = self.make_selector({"key": ["Привет, {name}!"]})
                if positional:
                    result = selector.get_text_by_key("bundle", "key", [], 0, {"name": "Маша"})
                else:
                    result = selector.get_text_by_key(
                        "bundle", "key", reply_keys=[], freeze_random=0, reply_params={"name": "Маша"}
                    )
                self.assertEqual(result, "Привет, Маша!")
                user.parametrizer.collect.assert_not_called()

    def test_explicit_format_params_do_not_pass_through_jinja(self):
        selector, _ = self.make_selector({"key": ["{{literal}} {name}"]})
        self.assertEqual(selector.get_text_by_key("bundle", "key", reply_params={"name": "Аня"}),
                         "{literal} Аня")

    def test_empty_format_params_preserve_raw_text(self):
        selector, user = self.make_selector({"key": ["{{ name }} {other}"]})
        self.assertEqual(selector.get_text_by_key("bundle", "key", reply_params={}), "{{ name }} {other}")
        user.parametrizer.collect.assert_not_called()

    def test_missing_format_parameter_propagates(self):
        selector, _ = self.make_selector({"key": ["{missing}"]})
        with self.assertRaises(KeyError):
            selector.get_text_by_key("bundle", "key", reply_params={"name": "Аня"})

    def test_empty_bundle_and_missing_keys_preserve_existing_results(self):
        selector, user = self.make_selector({})
        self.assertEqual(selector.get_text_by_key("bundle", "missing"), "")
        self.assertEqual(selector.get_text_by_key("bundle", reply_keys=["missing"]), "")
        user.parametrizer.collect.assert_not_called()
        with self.assertRaises(KeyError):
            selector.get_text_by_key("missing")
        for bundle in ({"other": ["text"]}, {"key": []}, {"key": {}}):
            with self.subTest(bundle=bundle):
                selector, _ = self.make_selector(bundle)
                with self.assertRaisesRegex(KeyError, "Key not found"):
                    selector.get_text_by_key("bundle", "key")

    def test_male_gender_values_are_case_insensitive(self):
        for gender in ("1", "male", "MALE", "М", "м"):
            with self.subTest(gender=gender):
                selector, _ = self.make_selector({}, payload={"client_profile": {"gender": gender}})
                self.assertEqual(selector.user_gender, "male")

    def test_character_name_falls_back_to_saved_variables_then_default(self):
        saved = Variables({}, None)
        saved.set("character", {"name": "Афина"})
        for payload, variables, expected in (
                ({"character": {"name": "Джой"}}, saved, "Джой"),
                ({}, saved, "Афина"),
                ({"character": {"name": ""}}, {}, DEFAULT_CHARACTER_NAME),
        ):
            with self.subTest(expected=expected):
                selector, _ = self.make_selector({f"key.{expected}": [expected]}, payload, variables)
                self.assertEqual(selector.character_key, expected)
                self.assertEqual(selector.get_text_by_key("bundle", "key"), expected)
        self.assertEqual(DEFAULT_CHARACTER_NAME, "Сбер")

    def test_user_without_variables_remains_supported(self):
        user = SimpleNamespace(descriptions={"bundles": {}}, message=SimpleNamespace(payload={}))
        self.assertEqual(ReplySelector({}, user).character_key, "Сбер")

    def test_appeal_sources_follow_documented_priority(self):
        payload = {"assistant_settings": {"appeal": "payload_settings"}, "character": {"appeal": "payload_character"}}
        variables = {"assistant_settings": {"appeal": "saved_settings"}, "character": {"appeal": "saved_character"}}
        sources = [payload["assistant_settings"], variables["assistant_settings"],
                   payload["character"], variables["character"]]
        for source in sources:
            expected = source["appeal"]
            selector, _ = self.make_selector({f"key.{expected}": [expected]}, payload, variables)
            self.assertEqual(selector.appeal, expected)
            self.assertEqual(selector.get_text_by_key("bundle", "key"), expected)
            source.clear()
        selector, _ = self.make_selector({}, payload, variables)
        self.assertEqual(selector.appeal, "")

    def test_flat_and_nested_suffixes_use_same_priority_before_default(self):
        payload = {
            "character": {"name": "Сбер", "gender": "male"},
            "client_profile": {"gender": "female"}, "assistant_settings": {"appeal": "official"},
        }
        suffixes = [".Сбер.male_to_female", ".male_to_female", ".Сбер.female", ".official", ".Сбер", "official", ""]
        for nested in (True, False):
            replies = {suffix: [suffix or "default"] for suffix in suffixes}
            bundle = {"key": replies} if nested else {f"key{suffix}": values for suffix, values in replies.items()}
            selector, _ = self.make_selector(bundle, payload)
            for suffix in suffixes:
                with self.subTest(nested=nested, suffix=suffix):
                    self.assertEqual(selector.get_text_by_key("bundle", "key"), suffix or "default")
                    del (replies if nested else bundle)[suffix if nested else f"key{suffix}"]

    def test_flat_specific_suffix_takes_priority_over_nested_same_suffix(self):
        selector, _ = self.make_selector({"key.Сбер": ["flat"], "key": {".Сбер": ["nested"], "": ["default"]}})
        self.assertEqual(selector.get_text_by_key("bundle", "key"), "flat")

    def test_empty_specific_replies_fall_back_to_default(self):
        for bundle in ({"key.Сбер": [], "key": ["default"]}, {"key": {".Сбер": [], "": ["default"]}}):
            with self.subTest(bundle=bundle):
                selector, _ = self.make_selector(bundle)
                self.assertEqual(selector.get_text_by_key("bundle", "key"), "default")

    def test_suffix_helper_returns_raw_text_and_explicit_index(self):
        selector, user = self.make_selector({})
        text, index = selector.get_text_by_key_with_suffixes({"key": ["first", "{{ name }}"]}, "key", 1)
        self.assertEqual((text, index), ("{{ name }}", 1))
        user.parametrizer.collect.assert_not_called()

    def test_multiple_keys_share_index_and_return_raw_values(self):
        selector, user = self.make_selector({
            "text": ["text 0", "{{ name }}"], "voice": ["voice 0", "{name}"],
        })
        with patch(self.random_path, side_effect=[1, 0]):
            result = selector.get_text_by_key("bundle", "ignored", ["text", "voice"], 0, {"name": "Аня"})
        self.assertEqual(result, {"text": "{{ name }}", "voice": "{name}"})
        user.parametrizer.collect.assert_not_called()

    def test_multiple_keys_with_shorter_list_choose_valid_fallback(self):
        selector, _ = self.make_selector({"first": ["a0", "a1", "a2"], "second": ["b0"], "third": ["c0", "c1"]})
        with patch(self.random_path, side_effect=[2, 0, 1]):
            result = selector.get_text_by_key("bundle", reply_keys=["first", "second", "third"])
        self.assertEqual(result, {"first": "a2", "second": "b0", "third": "c0"})

    def test_freeze_includes_current_call_then_expires(self):
        selector, _ = self.make_selector({"key": ["zero", "one", "two"]})
        with patch(self.random_path, side_effect=[2, 0, 1, 0]):
            self.assertEqual(selector.get_text_by_key("bundle", "key", freeze_random=3), "two")
            self.assertEqual(selector.get_text_by_key("bundle", "key"), "two")
            self.assertEqual(selector.get_text_by_key("bundle", "key"), "two")
            self.assertEqual(selector.get_text_by_key("bundle", "key"), "zero")
        self.assertEqual(selector._freeze_random_times, 0)
        self.assertIsNone(selector._freeze_random_number)

    def test_multiple_keys_consume_one_frozen_selection_per_call(self):
        selector, _ = self.make_selector({"text": ["t0", "t1"], "voice": ["v0", "v1"]})
        with patch(self.random_path, side_effect=[1, 0, 0, 0, 0, 1]):
            self.assertEqual(selector.get_text_by_key("bundle", reply_keys=["text", "voice"], freeze_random=2),
                             {"text": "t1", "voice": "v1"})
            self.assertEqual(selector.get_text_by_key("bundle", reply_keys=["text", "voice"]),
                             {"text": "t1", "voice": "v1"})
            self.assertEqual(selector.get_text_by_key("bundle", reply_keys=["text", "voice"]),
                             {"text": "t0", "voice": "v0"})

    def test_frozen_index_survives_temporary_shorter_list(self):
        selector, _ = self.make_selector({"long": ["a0", "a1", "a2"], "short": ["b0"]})
        with patch(self.random_path, side_effect=[2, 0, 1]):
            self.assertEqual(selector.get_text_by_key("bundle", "long", freeze_random=3), "a2")
            self.assertEqual(selector.get_text_by_key("bundle", "short"), "b0")
            self.assertEqual(selector.get_text_by_key("bundle", "long"), "a2")

    def test_freeze_state_is_not_shared_between_users(self):
        first, _ = self.make_selector({"key": ["zero", "one"]})
        second, _ = self.make_selector({"key": ["zero", "one"]})
        with patch(self.random_path, side_effect=[1, 0, 0]):
            self.assertEqual(first.get_text_by_key("bundle", "key", freeze_random=2), "one")
            self.assertEqual(second.get_text_by_key("bundle", "key"), "zero")
            self.assertEqual(first.get_text_by_key("bundle", "key"), "one")

    def test_invalid_freeze_values_fail_before_mutating_state(self):
        for value, error in ((-1, ValueError), (1.5, TypeError), ("2", TypeError)):
            with self.subTest(value=value):
                selector, _ = self.make_selector({"key": ["reply"]})
                with self.assertRaises(error):
                    selector.get_text_by_key("bundle", "key", freeze_random=value)
                self.assertEqual(selector._freeze_random_times, 0)

    def test_unfrozen_selection_preserves_seeded_random_choice(self):
        replies = ["zero", "one", "two", "three"]
        selector, _ = self.make_selector({"key": replies})
        state = random.getstate()
        try:
            random.seed(42)
            expected = [random.choice(replies) for _ in range(10)]
            random.seed(42)
            self.assertEqual([selector.get_text_by_key("bundle", "key") for _ in range(10)], expected)
        finally:
            random.setstate(state)

    def test_selector_remains_callable_from_jinja(self):
        selector, _ = self.make_selector({"key": ["Hello, {{ name }}!"]})
        template = UnifiedTemplate("Answer: {{ gender_sensitive_text('bundle', 'key') }}")
        self.assertEqual(template.render(gender_sensitive_text=selector.get_text_by_key), "Answer: Hello, Аня!")

    def test_existing_command_params_static_methods_still_work(self):
        selector, user = self.make_selector({"key": ["Hello, {{ name }}!"]})
        for method in ("add_static_text", "add_static_voice", "add_static_text_voice"):
            with self.subTest(method=method):
                command = CommandParams()
                getattr(command, method)(user, "bundle", "key", True)
                if method != "add_static_text":
                    self.assertEqual(command.pronounce_text, "Hello, Аня!")
                    self.assertEqual(command.pronounce_text_type, "application/ssml")
                if method != "add_static_voice":
                    self.assertEqual(command.items, [{"bubble": {"text": "Hello, Аня!"}}])
