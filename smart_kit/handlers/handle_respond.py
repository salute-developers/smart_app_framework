from __future__ import annotations

from time import time
from typing import Any

from core.basic_models.actions.command import Command
from core.logging.logger_utils import is_new_logs_enabled, log

from core.text_preprocessing.preprocessing_result import TextPreprocessingResult
import scenarios.logging.logger_constants as log_const
from scenarios.user.user_model import User

from smart_kit.handlers.handler_base import HandlerBase
from smart_kit.names.action_params_names import TO_MESSAGE_NAME, SEND_TIMESTAMP


class HandlerRespond(HandlerBase):
    handler_name = "HandlerRespond"

    def __init__(self, app_name: str, action_name: str | None = None):
        super().__init__(app_name)
        self._action_name = action_name

    def get_action_name(self, payload: dict[str, Any], user: User):
        return self._action_name

    def get_action_params(self, payload: dict[str, Any], user: User):
        callback_id = user.message.callback_id
        return user.behaviors.get_callback_action_params(callback_id)

    async def run(self, payload: dict[str, Any], user: User) -> list[Command]:
        commands = await super().run(payload, user)
        callback_id = user.message.callback_id
        action_params = self.get_action_params(payload, user)
        action_name = self.get_action_name(payload, user)
        params = {
            log_const.KEY_NAME: "process_time",
            log_const.BEHAVIOR_CALLBACK_ID_VALUE: callback_id,
            "process_time": self.get_processing_time(user),
            "action_name": action_name,
            "surface": user.message.device.surface,
        }

        new_logs_enabled = is_new_logs_enabled(user)
        if user.behaviors.has_callback(callback_id):
            action_params = self.get_action_params(payload, user)
            params["to_message_name"] = action_params.get(TO_MESSAGE_NAME)
            if new_logs_enabled:
                log("HandlerRespond on %(to_message_name)s: process_time %(process_time)s ms", user, params)
            else:
                log("HandlerRespond with action %(action_name)s started respond on %(to_message_name)s", user, params)
        elif new_logs_enabled:
            log("HandlerRespond without callback", user, params)
        else:
            log("HandlerRespond with action %(action_name)s started without callback", user, params)

        text_preprocessing_result = TextPreprocessingResult.from_payload(payload)

        if payload.get("message"):
            params = {
                log_const.KEY_NAME: log_const.NORMALIZED_TEXT_VALUE,
                "normalized_text": str(text_preprocessing_result.raw),
            }
            log("text preprocessing result: '%(normalized_text)s'", user, params, level="DEBUG")

        action = user.descriptions["external_actions"][action_name]
        commands.extend(await action.run(user, text_preprocessing_result, action_params) or [])
        return commands

    @staticmethod
    def get_processing_time(user: User):
        callback_id = user.message.callback_id
        process_time = None
        callback_params = user.behaviors.get_callback_action_params(callback_id) or {}
        if SEND_TIMESTAMP in callback_params:
            process_time = time() - callback_params[SEND_TIMESTAMP]
            process_time = int(process_time * 1000)
        return process_time
