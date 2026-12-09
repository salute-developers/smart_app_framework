import sys
import traceback

from core.basic_models.actions.command import Command
from core.descriptions.descriptions import Descriptions
from core.logging.logger_utils import exception_text, is_new_logs_enabled, log, user_logging
from core.message.from_message import SmartAppFromMessage
from core.utils.exception_handlers import exc_handler

import scenarios.logging.logger_constants as log_const
from nlpf_statemachine.models import PronounceTextType
from scenarios.user.user_model import User
from smart_kit.handlers.handle_close_app import HandlerCloseApp
from smart_kit.handlers.handle_fallback_respond import FallbackHandlerRespond
from smart_kit.handlers.handle_take_runtime_permissions import HandlerTakeRuntimePermissions
from smart_kit.handlers.handler_base import HandlerBase
from smart_kit.handlers.handler_take_profile_data import HandlerTakeProfileData
from smart_kit.names.message_names import MESSAGE_TO_SKILL, LOCAL_TIMEOUT, RUN_APP, SERVER_ACTION, CLOSE_APP, \
    TAKE_PROFILE_DATA, TAKE_RUNTIME_PERMISSIONS, ANSWER_TO_USER
from smart_kit.handlers.handler_run_app import HandlerRunApp
from smart_kit.handlers.handle_respond import HandlerRespond
from smart_kit.handlers.handler_text import HandlerText
from smart_kit.handlers.handler_timeout import HandlerTimeout
from smart_kit.handlers.handle_server_action import HandlerServerAction
from smart_kit.resources import SmartAppResources
from smart_kit.utils import get_callback_action_params, set_debug_info
from core.monitoring.monitoring import monitoring


class SmartAppModel:
    # additional_handlers format:
    # {"MESSAGE_NAME": {"handler": HandlerText, "params": {"dialogue_manager": custom_dialogue_manager}}}
    # "params" are passed as kwargs to handler.__init__(), optional
    additional_handlers = {}

    def __init__(self, resources: SmartAppResources, dialogue_manager_cls, custom_settings, **kwargs):
        log(
            f"{self.__class__.__name__}.__init__ started.", params={log_const.KEY_NAME: log_const.STARTUP_VALUE}
        )
        self.resources = resources
        self.scenario_descriptions = Descriptions(self.resources.registered_repositories)
        self.template_settings = custom_settings["template_settings"]
        self.app_name = custom_settings.app_name
        self.dialogue_manager = dialogue_manager_cls(scenario_descriptions=self.scenario_descriptions,
                                                     app_name=self.app_name)

        self._handlers = {
            MESSAGE_TO_SKILL: HandlerText(self.app_name, dialogue_manager=self.dialogue_manager),
            RUN_APP: HandlerRunApp(self.app_name, dialogue_manager=self.dialogue_manager),
            LOCAL_TIMEOUT: HandlerTimeout(self.app_name),
            SERVER_ACTION: HandlerServerAction(self.app_name),
            CLOSE_APP: HandlerCloseApp(self.app_name),
            TAKE_PROFILE_DATA: HandlerTakeProfileData(self.app_name),
            TAKE_RUNTIME_PERMISSIONS: HandlerTakeRuntimePermissions(self.app_name),
        }
        self._handlers.update({
            message_name: HandlerRespond(self.app_name, action_name=action_name)
            for message_name, action_name in self.resources.get("responses", {}).items()
        })
        self.init_additional_handlers()
        for message_name, handler in list(self._handlers.items()):
            if message_name != SERVER_ACTION and isinstance(handler,
                                                            HandlerRespond):
                self._handlers[message_name] = FallbackHandlerRespond(
                    self.app_name, action_name=handler._action_name
                )

        log(
            f"{self.__class__.__name__}.__init__ finished.", params={log_const.KEY_NAME: log_const.STARTUP_VALUE}
        )

    def get_handler(self, message_type) -> HandlerBase:
        return self._handlers[message_type]

    def init_additional_handlers(self):
        self._handlers.update({
            message_name: handler_dict["handler"](self.app_name, **handler_dict.get("params", {}))
            for message_name, handler_dict in self.additional_handlers.items()
        })

    @exc_handler(on_error_obj_method_name="on_answer_error")
    async def answer(self, message: SmartAppFromMessage, user: User) -> list[Command] | None:
        user.expire()
        user.message_vars.clear()
        handler = self.get_handler(message.type)

        if not user.load_error:
            with user_logging(user):
                commands = await handler.run(message.payload, user)
        else:
            log("Error in loading user data", user, level="ERROR", exc_info=True)
            raise Exception("Error in loading user data")
        self._ensure_ssml_pronounce(commands)
        return commands

    async def on_answer_error(self, message, user):
        user.do_not_save = True
        monitoring.counter_exception(self.app_name)
        params = {log_const.KEY_NAME: log_const.DIALOG_ERROR_VALUE,
                  "message_id": user.message.incremental_id,
                  "masked_message": user.message.masked_value}

        if is_new_logs_enabled(user):
            params["message_name"] = user.message.type
            params["exception"] = exception_text()
            message = "exc_handler: Failed to process message %(message_name)s: %(exception)s"
        else:
            message = "exc_handler: Failed to process message. Exception occurred. Fail in MESSAGE: %(masked_message)s"
        log(message, user, params, level="ERROR", exc_info=True)

        callback_action_params = get_callback_action_params(user)
        exc_type, exc_value, exc_traceback = sys.exc_info()
        error = '\n'.join(traceback.format_exception(exc_type, exc_value, exc_traceback))
        if user.settings["template_settings"].get("debug_info"):
            set_debug_info(self.app_name, callback_action_params, error)
        exception_action = user.descriptions["external_actions"]["exception_action"]
        commands = await exception_action.run(user=user, text_preprocessing_result=None,
                                              params=callback_action_params)
        return commands

    def _ensure_ssml_pronounce(self, commands):
        """Единая точка: любой ANSWER_TO_USER с pronounceTextType=application/ssml
        обязан иметь корневой тег <speak>, иначе SmartSpeech не сможет синтезировать речь."""
        for command in commands or []:
            if command.name == ANSWER_TO_USER:
                self.ensure_speak_payload(command.payload)

    @staticmethod
    def ensure_speak(text: str) -> str:
        """Гарантирует наличие корневого тега <speak> у SSML-текста (идемпотентно)."""
        if text and not text.lstrip().startswith("<speak>"):
            return f"<speak>{text}</speak>"
        return text

    def ensure_speak_payload(self, payload: dict) -> None:
        """Оборачивает pronounceText в <speak>, если ответ помечен как SSML, но тегов нет.

        Без корневого тега SmartSpeech падает с "XML parse error: Start tag expected".
        """
        if not payload:
            return
        pronounce_text = payload.get("pronounceText")
        if (payload.get("pronounceTextType") == PronounceTextType.SSML and
                isinstance(pronounce_text, str) and
                pronounce_text):
            payload["pronounceText"] = self.ensure_speak(pronounce_text)


