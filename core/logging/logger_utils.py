from __future__ import annotations

import inspect
import logging
import re
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from unittest.mock import Mock

import timeout_decorator

import core.basic_models.classifiers.classifiers_constants as cls_const
import core.logging.logger_constants as log_const
import scenarios.logging.logger_constants as scenarios_log_const
from core.basic_models.classifiers.basic_classifiers import Classifier
from core.configs.global_constants import KAFKA_REPLY_TOPIC
from core.utils.masking_message import masking
from core.utils.stats_timer import StatsTimer

MESSAGE_ID_STR = "message_id"
UID_STR = "uid"
LOGGING_UUID = "logging_uuid"
CLASS_NAME = "class_name"
LOG_STORE_FOR = "log_store_for"
HEADERS = "headers"
FIELD_KEY = "field_key"
NEW_LOGS_ENABLED = "new_logs_enabled"

# Поле формы, которое сейчас заполняет филлер: при включённом new_logs_enabled его кладёт FormFillingScenario,
# а log() добавляет в params всех логов филлера.
current_field_key: ContextVar[str | None] = ContextVar("current_field_key", default=None)
# Сценарий, действия которого сейчас выполняются (при new_logs_enabled): источник перехода в логе веток.
current_scenario_id: ContextVar[str | None] = ContextVar("current_scenario_id", default=None)
# Пользователь обрабатываемого сообщения (при new_logs_enabled): log() без user берёт его, чтобы запись
# получила message_id и её было видно в ленте запроса.
current_log_user: ContextVar[Any] = ContextVar("current_log_user", default=None)


@contextmanager
def field_key_logging(field_key: str | None, enabled: bool = True):
    """Логи внутри блока получают field_key (только при включённом new_logs_enabled)."""
    if not enabled:
        yield
        return
    token = current_field_key.set(field_key)
    try:
        yield
    finally:
        current_field_key.reset(token)


def is_new_logs_enabled(user=None, template_settings: dict[str, Any] | None = None) -> bool:
    """template_settings.new_logs_enabled: новые логи вместо старых. По умолчанию выключено — логи прежние."""
    try:
        if template_settings is None:
            template_settings = user.settings["template_settings"]
        return template_settings.get(NEW_LOGS_ENABLED) is True
    except Exception:
        return False


class LoggerMessageCreator:
    LOGGER_HEADERS = [KAFKA_REPLY_TOPIC, "app_callback_id"]
    ART_NAMES = [
        "channel", "type", "device_channel", "device_channel_version", "device_platform", "group",
        "device_platform_version", "device_platform_client_type", "csa_profile_id", "test_deploy"
    ]

    @classmethod
    def update_user_params(cls, user, params):
        message = user.message
        for name in cls.ART_NAMES:
            param = getattr(message, name, None)
            if param:
                params[name] = param

    @classmethod
    def update_other_params(cls, user, params, cls_name='', log_store_for=1):
        message_id, uuid, logging_uuid = None, None, None
        if user:
            message = user.message
            message_id = message.incremental_id
            uuid = user.id
            logging_uuid = message.logging_uuid
        params.setdefault(UID_STR, uuid)
        params.setdefault(MESSAGE_ID_STR, message_id)
        params.setdefault(LOGGING_UUID, logging_uuid)
        params[CLASS_NAME] = cls_name
        params[LOG_STORE_FOR] = log_store_for

    @classmethod
    def escape(cls, string):
        return re.sub(r"(%[^\(])", r"%\1", string)

    @classmethod
    def make_message(cls, user=None, params=None, cls_name='', log_store_for=1):
        params = params or {}
        cls.filter_headers(params)
        if HEADERS in params:
            params[HEADERS] = str(params[HEADERS])
        if user:
            cls.update_user_params(user, params)
        masked_params = masking(params)
        cls.update_other_params(user, masked_params, cls_name, log_store_for)
        return masked_params

    @classmethod
    def filter_headers(cls, params: dict):
        if HEADERS in params:
            if isinstance(params[HEADERS], list):
                params[HEADERS] = [(key, value) for key, value in params[HEADERS] if key in cls.LOGGER_HEADERS]



def exception_text() -> str | None:
    """Тип и текст обрабатываемого исключения для текста лога (traceback остаётся в exc_info)."""
    exc = sys.exc_info()[1]
    return f"{type(exc).__name__}: {exc}" if exc is not None else None


@contextmanager
def user_logging(user):
    """Логи без user внутри блока пишутся от имени user (только при включённом new_logs_enabled)."""
    if not is_new_logs_enabled(user):
        yield
        return
    token = current_log_user.set(user)
    try:
        yield
    finally:
        current_log_user.reset(token)


default_logger = logging.getLogger()


def log(message, user=None, params=None, level="INFO", exc_info=None, log_store_for=1):
    try:
        level_name = logging.getLevelName(level)
        current_frame = inspect.currentframe()
        previous_frame = current_frame.f_back
        module_name = previous_frame.f_globals["__name__"]
        logger = logging.getLogger(module_name)
        if not logger.isEnabledFor(level_name):
            return

        instance = previous_frame.f_locals.get('self', None)
        if user is None:
            user = current_log_user.get()

        from smart_kit.configs import get_app_config
        try:
            message_maker = get_app_config().LOGGER_MESSAGE_CREATOR
            if isinstance(message_maker, Mock):
                raise AttributeError
        except AttributeError:
            message_maker = LoggerMessageCreator

        log_store_for_map = getattr(logging, "log_store_for_map", None)
        if log_store_for_map is not None and params is not None:
            log_store_for = log_store_for_map.get(params.get(log_const.KEY_NAME), log_store_for)

        if instance is not None:
            params = message_maker.make_message(user, params, instance.__class__.__name__, log_store_for)
        else:
            params = message_maker.make_message(user, params, log_store_for=log_store_for)

        if (field_key := current_field_key.get()) is not None:
            params.setdefault(FIELD_KEY, field_key)

        # эскейпим сишное форматирование логгера,
        # см. tests.core_tests.test_utils.test_logger.TestLogger.test_escaping
        message = message_maker.escape(message)

        logger.log(level_name, message, params, exc_info=exc_info, stacklevel=2)
    except timeout_decorator.TimeoutError:
        raise
    except Exception:
        default_logger.log(logging.getLevelName("ERROR"), "Failed to write a log. Exception occurred",
                           params, exc_info=True, stack_info=True)


def log_classifier_result(classification_res: list[dict[str, str | float | bool]], user,
                          classifier: Classifier, timer: StatsTimer | None = None) -> None:
    classifier_name = classifier.settings.get("classifier", "intent_recognizer")
    score_key = cls_const.INTENT_RECOGNIZER_ANSWER_DISTANCE_KEY if classifier_name == "intent_recognizer" \
        else cls_const.SCORE_KEY
    params = {
        log_const.KEY_NAME: scenarios_log_const.CLASSIFIER_VALUE,
        "classifier_name": classifier_name,
        "result": [el[cls_const.ANSWER_KEY] for el in classification_res],
        "score": [el[score_key] for el in classification_res]
    }
    if timer:
        params["time"] = timer.msecs

    log(scenarios_log_const.CLASSIFIER_MESSAGE, user, params)


# backward naming_compatibility
behaviour_log = log
