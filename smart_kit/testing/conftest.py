import asyncio
import copy
import json
import logging
import os
import pytest
import time
from functools import cached_property
from typing import Any, Dict, Optional, Sequence, Tuple

from core.configs.global_constants import LINK_BEHAVIOR_FLAG
from core.message.from_message import SmartAppFromMessage
from core.text_preprocessing.preprocessing_result import TextPreprocessingResult
from smart_kit.compatibility.commands import combine_commands
from smart_kit.configs import get_app_config
from smart_kit.message.smartapp_to_message import SmartAppToMessage
from smart_kit.request.kafka_request import SmartKitKafkaRequest
from smart_kit.testing.local import BaseCLInterface
from smart_kit.testing.smartapp_model import FallbackHandlerRespond, \
    SmartAppModel
from smart_kit.testing.utils import Settings, BaseEnvironment
from smart_kit.utils.diff import Diff



pytest_plugins = ('pytest_asyncio',)

THIS_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DATA_PATH = os.path.normpath(THIS_DIR + '/static')


def get_static_test(file_name: str | list[str]) -> dict:
    if isinstance(file_name, str):
        path_str = os.path.join(STATIC_DATA_PATH, file_name + ".json")
    else:
        file_name[-1] = file_name[-1] + ".json"
        path_str = os.path.join(STATIC_DATA_PATH, *file_name)

    with open(path_str, 'r', encoding="utf-8") as f:
        file = json.load(f)
    return file


class TestInterface(BaseCLInterface):
    __test__ = False

    def __init__(
            self,
            configs_path,
            secret_path,
            settings_cls,
            references_path,
            resources_cls,
            model_cls,
            test_case_cls,
            dialogue_manager_cls,
            user_cls,
            parametrizer_cls,
            from_msg_cls,
            app_name,
            _app_model
    ):
        super().__init__(
            configs_path,
            secret_path,
            settings_cls,
            references_path,
            resources_cls,
            model_cls,
            test_case_cls,
            dialogue_manager_cls,
            user_cls,
            parametrizer_cls,
            from_msg_cls,
            app_name,
        )
        self.environment = BaseEnvironment()
        self.lt_settings = Settings()
        self.__environment_copy = copy.copy(self.environment)
        self.__msg_counter = 0
        self.__perf = {}
        self.from_msg_cls = from_msg_cls
        self.user_cls = user_cls
        self.parametrizer_cls = parametrizer_cls

        self.app_callback_id = None
        self._app_model = _app_model

    @cached_property
    def app_model(self):
        return self._app_model

    def get_message(self):
        self.environment.message_id = self.__msg_counter
        return self.environment.as_dict

    def create_message_from(self, message: dict, headers: Optional[Sequence[Tuple[str, bytes]]]) -> SmartAppFromMessage:
        defaults = self.get_message()
        defaults.update(message)

        masking_fields = self.settings['template_settings'].get('masking_fields')
        message = self.from_msg_cls(defaults, headers=headers, masking_fields=masking_fields,
                                    validators=get_app_config().FROM_MSG_VALIDATORS)
        return message

    def _generate_answers(self, user, commands, message):
        answers = []
        commands = commands or []

        commands = combine_commands(commands, user)

        for command in commands:
            request = SmartKitKafkaRequest(id=None, items=command.request_data)
            answer = SmartAppToMessage(command=command, message=message, request=request)
            answers.append(answer)
        return answers

    def load_ner_prediction(self, filename: str, key: str) -> None:
        data = get_static_test(filename)
        if not data.get(key):
            raise ValueError("TestInterface->load_ner_prediction wrong name of key variable")
        self.environment.ner_prediction = data.get(key)

    def create_user(self, message: SmartAppFromMessage):
        return self.user_cls(self.environment.user_id, message, self.user_data, self.settings,
                             self.app_model.scenario_descriptions,
                             self.parametrizer_cls, load_error=False)

    def make_user(self, request: Dict, headers: tuple = ()):
        """Создает юзера из запроса, не прогоняя диалог — для тестов, которым нужен только user."""
        return self.create_user(self.create_message_from(request, headers))

    def process_message(self, request: Dict, headers: tuple = (), link_prev_behavior: bool = False) -> Tuple[Any, list]:
        if not link_prev_behavior:
            self.__msg_counter += 1

        if link_prev_behavior and self.app_callback_id:
            headers = ((self.from_msg_cls.CALLBACK_ID_HEADER_NAME, self.app_callback_id.encode()),)
        else:
            headers = (('kafka_correlationId', 'test_123'),)

        start_time = time.time()
        message = self.create_message_from(request, headers)
        user = self.create_user(message)

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        commands = asyncio.get_event_loop().run_until_complete(self.app_model.answer(message, user))
        answers = self._generate_answers(user, commands, message)

        self.__perf[message.incremental_id] = time.time() - start_time

        for answer in answers:
            self.app_callback_id = answer.request.values.get(
                self.from_msg_cls.CALLBACK_ID_HEADER_NAME,
                None
            )

        self.user_data = user.raw_str
        return user, answers

    def print_performance(self):
        print('message_id  processing_time')
        for message_id, processing_time in self.__perf.items():
            print(f'{message_id}: {processing_time:.3f}s')

    def get_trp_user(self) -> Tuple[Any, list]:
        message = self.create_message_from(self.get_message(), {})
        user = self.create_user(message)
        return TextPreprocessingResult.from_payload(message.payload), user


class ISearchMock:
    def __init__(self, response: dict, status: int):
        self.response = response
        self.status = status
        self.headers = {}

    async def __aenter__(self, *args, **kwargs):
        return self

    async def __aexit__(self, *error_info):
        return self

    async def read(self):
        return json.dumps(self.response)

    def raise_for_status(self) -> None:
        pass

    async def json(self, *args, **kwargs):
        return self.response


@pytest.fixture(scope="session")
def get_app_model():  # нужно для ускорения каждого теста, позволяется не инитить SmartAppModel в каждом тесте
    os.environ.setdefault('SMART_KIT_APP_CONFIG', 'app_config')
    app_config = get_app_config()
    custom_settings = app_config.SETTINGS(
        config_path=app_config.CONFIGS_PATH,
        secret_path=app_config.SECRET_PATH,
        references_path=app_config.REFERENCES_PATH,
        app_name=app_config.APP_NAME,
    )
    smart_app_model = SmartAppModel(
        resources=app_config.RESOURCES(
            source=custom_settings.get_source(),
            references_path=app_config.REFERENCES_PATH,
            settings=custom_settings,
        ),
        dialogue_manager_cls=app_config.DIALOGUE_MANAGER,
        custom_settings=custom_settings
    )

    # Patch handlers to use FallbackHandlerRespond for actions in registry
    from core.basic_models.actions.basic_actions import actions
    from smart_kit.handlers.handle_respond import HandlerRespond
    from smart_kit.names.message_names import SERVER_ACTION
    for message_name, handler in list(smart_app_model._handlers.items()):
        if message_name != SERVER_ACTION and isinstance(handler,
                                                        HandlerRespond):
            action_name = handler._action_name
            if action_name in actions:
                smart_app_model._handlers[
                    message_name] = FallbackHandlerRespond(
                    smart_app_model.app_name, action_name=action_name
                )

    return smart_app_model


@pytest.fixture
def interface(
        get_app_model
):
    os.environ.setdefault('SMART_KIT_APP_CONFIG', 'app_config')
    app_config = get_app_config()
    app_config.LOCAL_TESTING = TestInterface
    interface = app_config.LOCAL_TESTING(
        configs_path=app_config.CONFIGS_PATH, secret_path=app_config.SECRET_PATH,
        settings_cls=app_config.SETTINGS, references_path=app_config.REFERENCES_PATH,
        resources_cls=app_config.RESOURCES, model_cls=app_config.MODEL, test_case_cls=None,
        dialogue_manager_cls=app_config.DIALOGUE_MANAGER, user_cls=app_config.USER,
        parametrizer_cls=app_config.PARAMETRIZER, from_msg_cls=app_config.FROM_MSG,
        app_name=app_config.APP_NAME, _app_model=get_app_model
    )
    return interface


@pytest.fixture
def static_messages(interface: TestInterface, static_test_path: str):
    test_path, test_name = static_test_path.split('.')
    messages = get_static_test(test_path).get(test_name, {}).get('messages', [])
    return messages


def ordered(obj):
    if isinstance(obj, dict):
        new_dict = {}
        for key in sorted(obj.keys()):
            new_dict[key] = ordered(obj[key])
        return new_dict
    elif isinstance(obj, list):
        new_list = [ordered(x) for x in obj]
        new_list = sorted(new_list, key=lambda x: str(x))
        return new_list
    elif isinstance(obj, tuple):
        new_list = [ordered(x) for x in obj]
        new_list = sorted(new_list, key=lambda x: str(x))
        return tuple(new_list)
    else:
        return obj


def assert_test_files(test_interface: TestInterface, messages: list):
    for message in messages:
        request, response = message.get('request', {}), message.get('response', {})
        response_messages = response.get('messages', [])

        logging.info(f"Making request with message name: {request.get('messageName')}")
        _, answers = test_interface.process_message(request, link_prev_behavior=message.get(LINK_BEHAVIOR_FLAG, False))
        assert len(answers) == len(response_messages), 'not enough returned answers'

        for actual, expected in zip(answers, response_messages):
            actual_value = actual.as_dict
            actual_value = json.loads(json.dumps(actual_value))

            # Сравнение ответов без pytest assert :(
            # TODO: Сделать сравнение через assert
            expected = ordered(expected)
            actual_value = ordered(actual_value)
            diff = Diff.partial_diff(expected, actual_value)
            if diff:
                logging.error('\n' + str(diff))
            assert bool(diff) is False, f"answer parameter is missing or different. Различия: {diff}"


def assert_difference(expected, actual) -> bool:
    diff = Diff.partial_diff(expected, actual)
    if diff:
        logging.error('\n' + str(diff))
    return bool(diff) is False
