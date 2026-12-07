# coding: utf-8

from core.basic_models.actions.basic_actions import actions
from core.basic_models.actions.string_actions import ANSWER_TO_USER
from core.logging.logger_utils import log
from nlpf_statemachine.models import PronounceTextType
from scenarios.logging import logger_constants as log_const
from smart_kit.handlers.handle_respond import HandlerRespond
from smart_kit.models.smartapp_model import SmartAppModel as BaseSmartAppModel
from smart_kit.names.message_names import SERVER_ACTION


def ensure_speak(text: str) -> str:
    """Гарантирует наличие корневого тега <speak> у SSML-текста (идемпотентно)."""
    if text and not text.lstrip().startswith("<speak>"):
        return f"<speak>{text}</speak>"
    return text


def ensure_speak_payload(payload: dict) -> None:
    """Оборачивает pronounceText в <speak>, если ответ помечен как SSML, но тегов нет.

    Без корневого тега SmartSpeech падает с "XML parse error: Start tag expected".
    """
    if not payload:
        return
    pronounce_text = payload.get("pronounceText")
    if (
            payload.get("pronounceTextType") == PronounceTextType.SSML
            and isinstance(pronounce_text, str)
            and pronounce_text
    ):
        payload["pronounceText"] = ensure_speak(pronounce_text)


class SmartAppModel(BaseSmartAppModel):
    """Patched SmartAppModel с fallback к actions registry в HandlerRespond."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Patch handlers created from responses.json
        for message_name, handler in list(self._handlers.items()):
            if message_name != SERVER_ACTION and isinstance(handler,
                                                            HandlerRespond):
                self._handlers[message_name] = FallbackHandlerRespond(
                    self.app_name, action_name=handler._action_name
                )

    async def answer(self, message, user):
        commands = await super().answer(message, user)
        self._ensure_ssml_pronounce(commands)
        return commands

    @staticmethod
    def _ensure_ssml_pronounce(commands):
        """Единая точка: любой ANSWER_TO_USER с pronounceTextType=application/ssml
        обязан иметь корневой тег <speak>, иначе SmartSpeech не сможет синтезировать речь."""
        for command in commands or []:
            if command.name == ANSWER_TO_USER:
                ensure_speak_payload(command.payload)


class FallbackHandlerRespond(HandlerRespond):
    """HandlerRespond с fallback к actions registry."""

    async def run(self, payload, user):
        from core.text_preprocessing.preprocessing_result import \
            TextPreprocessingResult

        # Сначала пытаемся запустить как обычно
        try:
            return await super().run(payload, user)
        except KeyError as e:
            action_name = self.get_action_name(payload, user)
            # Fallback: ищем в actions registry и запускаем напрямую
            action_cls = actions.get(action_name)
            if action_cls:
                log("FallbackHandlerRespond using actions registry for %(action_name)s",
                    user,
                    {log_const.KEY_NAME: "fallback",
                     "action_name": action_name})

                action = action_cls(items={})
                commands = await action.run(
                    user,
                    TextPreprocessingResult.from_payload(payload),
                    None
                )
                return commands if commands else []
            raise
