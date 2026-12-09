import json
from typing import Any, Dict, List, Optional
from pydantic import BaseModel

from core.names.field import AUTO_LISTENING, FINISHED, INTENT, ITEMS, PRONOUNCE_TEXT, SERVER_ACTION, SYSTEM_NAME, \
    PROJECT_ID
from scenarios.user.user_model import User
from smart_kit.names.field_names import ACTIVATE_APP_INFO, APPLICATION_SSML, CONSUMER, DIRECT_ANSWER_TO_USER, \
    EXPAND_POLICY, \
    FUNCTION_RESULT, IR_HINTS, LED_DISPLAY, MEMORY, PRONOUNCE_TEXT_TYPE, REACTIVITY_CONTENT, ROOT_NODES, SEQUENCE, \
    SKILL_REACTIVITY_CONTENT, SUGGESTIONS, APP_INFO
from smart_kit.lib.json import bubble_json, server_action_json, smart_app_data_json


class CommandParams:
    __slots__ = (
        "pronounce_text",
        "pronounce_text_type",
        "items",
        "finished",
        "auto_listening",
        "server_action",
        "memory",
        "root_nodes",
        "consumer",
        "expand_policy",
        "ir_hints",
        "intent",
        "suggestions",
        "function_result",
        "direct_answer_to_user",
        "reactivity_content",
        "skill_reactivity_content",
        "led_display",
        "activate_app_info"
    )

    def __init__(self, items: Optional[Dict[str, Any]] = None):
        if items is None:
            items = {}
        self.pronounce_text = items.get(PRONOUNCE_TEXT)
        self.pronounce_text_type = items.get(PRONOUNCE_TEXT_TYPE)
        self.items = items.get(ITEMS, [])
        self.finished = items.get(FINISHED)
        self.auto_listening = items.get(AUTO_LISTENING)
        self.server_action = items.get(SERVER_ACTION, {})
        self.memory = items.get(MEMORY, [])
        self.root_nodes = items.get(ROOT_NODES, [])
        self.consumer = items.get(CONSUMER, [])
        self.expand_policy = items.get(EXPAND_POLICY)
        self.ir_hints = items.get(IR_HINTS, [])
        self.intent = items.get(INTENT, "")
        self.suggestions = items.get(SUGGESTIONS, [])
        self.function_result = items.get(FUNCTION_RESULT, {})
        self.direct_answer_to_user = items.get(DIRECT_ANSWER_TO_USER)
        self.reactivity_content = items.get(REACTIVITY_CONTENT)
        self.skill_reactivity_content = items.get(SKILL_REACTIVITY_CONTENT)
        self.led_display = items.get(LED_DISPLAY, {})
        self.activate_app_info = items.get(ACTIVATE_APP_INFO)

    def add_text_voice(self, text: str, is_ssml: bool = False) -> None:
        self.add_voice(text, is_ssml)
        self.add_text(text, is_ssml)

    def add_voice(self, text: str, is_ssml: bool = False) -> None:
        if not text:
            raise ValueError(f"add_voice function with wrong text value: {text}, is_ssml: {is_ssml}")
        self.pronounce_text = text
        if "'" in text or "<speak>" in text or is_ssml:
            self.pronounce_text_type = APPLICATION_SSML

    def add_text(self, text: str, is_ssml: bool = False) -> None:
        text = text.replace("'", "")

        bubble_obj = bubble_json(text)
        if not bubble_obj:
            raise ValueError(f"add_text function with wrong text value: {text}, is_ssml: {is_ssml}")
        self.items.append(bubble_obj)

    def add_static_text_voice(
            self,
            user: User,
            bundle_name: str,
            bundle_key: str | list[str],
            freeze_random: int = 0,
            reply_params: dict[str, str] | None = None,
            is_ssml: bool = False
    ) -> None:
        if isinstance(bundle_key, list):
            bundle_keys = bundle_key
        else:
            bundle_keys = []
        self.add_text_voice(
            user.gender_selector.get_text_by_key(
                bundle_name, bundle_key, bundle_keys, freeze_random, reply_params
            ), is_ssml
        )

    def add_static_voice(
            self,
            user: User,
            bundle_name: str,
            bundle_key: str | list[str],
            freeze_random: int = 0,
            reply_params: dict[str, str] | None = None,
            is_ssml: bool = False
    ) -> None:
        if isinstance(bundle_key, list):
            bundle_keys = bundle_key
        else:
            bundle_keys = []
        self.add_voice(
            user.gender_selector.get_text_by_key(
                bundle_name, bundle_key, bundle_keys, freeze_random, reply_params
            ), is_ssml
        )

    def add_static_text(
            self,
            user: User,
            bundle_name: str,
            bundle_key: str | list[str],
            freeze_random: int = 0,
            reply_params: dict[str, str] | None = None,
            is_ssml: bool = False,
    ) -> None:
        if isinstance(bundle_key, list):
            bundle_keys = bundle_key
        else:
            bundle_keys = []
        self.add_text(
            user.gender_selector.get_text_by_key(
                bundle_name, bundle_key, bundle_keys, freeze_random, reply_params
            ), is_ssml
        )

    def add_item(self, item: Dict[str, Any]) -> None:
        self.items.append(item)

    def add_led_item_file(self, file: str, sha256_hash: str, duration=None):
        if not self.led_display.get(SEQUENCE):
            self.led_display = {SEQUENCE: []}

        animation = {
            "type": "file",
            "file": file,
            "sha256_hash": sha256_hash
        }
        if duration is not None:
            animation["duration"] = duration

        self.led_display[SEQUENCE].append(animation)

    def add_led_item_text(self, text: str, duration):
        if not self.led_display.get(SEQUENCE):
            self.led_display = {SEQUENCE: []}
        self.led_display[SEQUENCE].append({
            "type": "text",
            "duration": duration,
            "text": text
        })

    def add_led_item(self, item: Dict[str, Any]) -> None:
        if not (item.get("type") and item.get("duration")):
            # Точно ли duration обязательный?
            raise ValueError("\"type\" and \"duration\" fields is required for payload.led_display.sequence")

        if item.get("type") == "text" and item.get("text"):
            self.add_led_item_text(item.get("text"), item.get("duration"))
            return
        if item.get("type") == "file" and item.get("file") and item.get("sha256_hash"):
            self.add_led_item_file(item.get("file"), item.get("sha256_hash"), item.get("duration"))
            return
        raise ValueError(f"Wrong add led item {item}")

    def set_memory(self, data: dict) -> None:
        self.memory[0]["partitionData"][0]["action"]["params"]["data"] = json.dumps(data)

    def add_smart_app_data(self, body: Dict[str, Any]) -> None:
        self.items.append(smart_app_data_json(body))

    def add_led_sequence(self, sequence:  List[Dict]) -> None:
        for sequence_item in sequence:
            self.add_led_item(sequence_item)

    def add_server_action(self, system_name: str, action_id: str, parameters: dict = None) -> None:
        server_action = server_action_json(system_name, action_id, parameters)
        if not server_action:
            raise ValueError(
                f"add_server_action function with wrong parameters: "
                f"system_name: {system_name}, action_id: {action_id},"
                f"parameters: {parameters}"
            )
        self.server_action = server_action

    def add_smart_app_data_error(self):
        return self.add_smart_app_data({
            "command": "ERROR",
            "error": "internal"
        })

    def send_policy_run_app(self, system_name: str, action_id: str, parameters: dict = None):
        self.add_server_action(system_name, action_id, parameters)
        self.finished = True

    def add_function_result(self, function_name: str, content: dict | BaseModel) -> None:
        if isinstance(content, BaseModel):
            content = content.model_dump(exclude_unset=True, exclude_none=True)
        self.function_result = {
            "name": function_name,
            "content": json.dumps(content, ensure_ascii=False)
        }

    def add_policy_app_info(self, system_name: str = None, project_id: str = None) -> None:
        if not system_name and not project_id:
            return
        self.server_action[APP_INFO] = {}
        if system_name:
            self.server_action[APP_INFO][SYSTEM_NAME] = system_name
        if project_id:
            self.server_action[APP_INFO][PROJECT_ID] = project_id

    def add_policy_run_app_parameters(self, action_id: str = None, parameters: dict = None):
        if not action_id and not parameters:
            return
        if action_id:
            self.server_action["action_id"] = action_id
        if parameters:
            self.server_action["parameters"] = parameters

    @property
    def raw(self) -> dict:
        result = {}
        if self.pronounce_text:
            result[PRONOUNCE_TEXT] = self.pronounce_text
            if self.pronounce_text_type:
                result[PRONOUNCE_TEXT_TYPE] = self.pronounce_text_type
        if self.items:
            result[ITEMS] = self.items
        if self.finished is not None:
            result[FINISHED] = self.finished
        if self.auto_listening is not None:
            result[AUTO_LISTENING] = self.auto_listening
        if self.server_action:
            result[SERVER_ACTION] = self.server_action
        if self.memory:
            result[MEMORY] = self.memory
        if self.root_nodes:
            result[ROOT_NODES] = self.root_nodes
        if self.consumer:
            result[CONSUMER] = self.consumer
        if self.expand_policy:
            result[EXPAND_POLICY] = self.expand_policy
        if self.suggestions:
            result[SUGGESTIONS] = self.suggestions
        if self.ir_hints:
            result[IR_HINTS] = self.ir_hints
        if self.intent:
            result[INTENT] = self.intent
        if self.function_result:
            result[FUNCTION_RESULT] = self.function_result
        if self.direct_answer_to_user:
            result[DIRECT_ANSWER_TO_USER] = self.direct_answer_to_user
        if self.led_display:
            result[LED_DISPLAY] = self.led_display
        if self.reactivity_content:
            result[REACTIVITY_CONTENT] = self.reactivity_content
        if self.skill_reactivity_content:
            result[SKILL_REACTIVITY_CONTENT] = self.skill_reactivity_content
        if self.activate_app_info is not None:
            result[ACTIVATE_APP_INFO] = self.activate_app_info
        return result
