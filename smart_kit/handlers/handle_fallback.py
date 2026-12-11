from core.basic_models.actions.basic_actions import actions
from core.logging.logger_utils import log
from scenarios.logging import logger_constants as log_const
from smart_kit.handlers.handle_respond import HandlerRespond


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
