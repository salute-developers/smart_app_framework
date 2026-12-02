import asyncio
import json
import typing
from collections import defaultdict
from wsgiref.simple_server import make_server

import scenarios.logging.logger_constants as log_const
from core.basic_models.actions.command import Command
from core.configs.global_constants import CALLBACK_ID_HEADER
from core.logging.logger_utils import log
from core.message.from_message import SmartAppFromMessage, basic_error_message
from core.monitoring.monitoring import monitoring
from core.utils.stats_timer import StatsTimer
from smart_kit.compatibility.commands import combine_commands
from smart_kit.message.smartapp_to_message import SmartAppToMessage
from smart_kit.names import message_names
from smart_kit.start_points.base_main_loop import BaseMainLoop


class BaseHttpMainLoop(BaseMainLoop):
    HEADER_START_WITH = "HTTP_SMART_APP_"
    BAD_REQUEST_COMMAND = Command(message_names.ERROR, {"code": -1, "description": "Invalid Request Message"})
    NO_ANSWER_COMMAND = Command(message_names.NOTHING_FOUND)
    BAD_ANSWER_COMMAND = Command(message_names.ERROR, {"code": -1, "description": "Invalid Answer Message"})

    def run(self):
        raise NotImplementedError

    def stop(self, signum, frame):
        raise NotImplementedError

    @staticmethod
    def _req_in_labels(message: SmartAppFromMessage) -> tuple:
        """Безопасно достает метки (message_name, channel) для REQ_IN-метричек."""
        try:
            message_name = message.message_name
        except Exception:
            message_name = None
        try:
            channel = message.channel
        except Exception:
            channel = None
        return message_name, channel

    @staticmethod
    def _ensure_serializable(answer_message: SmartAppToMessage) -> None:
        # as_dict/value кэшируются: проверяем до учёта успеха, в iterate сериализация уже не упадет
        answer_message.as_dict
        if answer_message.command.loader == "json.dumps":
            answer_message.value

    def handle_message(self, message: SmartAppFromMessage) -> tuple[int, str, SmartAppToMessage]:
        if not message.validate():
            try:
                result = 400, "BAD REQUEST", SmartAppToMessage(
                    self.BAD_REQUEST_COMMAND,
                    message=message,
                    request=None,
                )
                try:
                    result[2].as_dict
                except (json.JSONDecodeError, KeyError):
                    result = 400, "BAD REQUEST", SmartAppToMessage(
                        self.BAD_REQUEST_COMMAND,
                        message=basic_error_message,
                        request=None,
                    )
            except Exception:
                monitoring.counter_req_in_error(self.app_name, "invalid", "")
                raise
            # лейблы из невалидного payload не берем - это кардинальность метрик
            monitoring.counter_req_in_error(self.app_name, "invalid", "")
            return result

        try:
            answer, stats = self.process_message(message)
        except (Exception, asyncio.CancelledError):
            monitoring.counter_req_in_error(self.app_name, *self._req_in_labels(message))
            raise
        if not answer:
            # 204 - успех по реестру (error = исключение/битый ответ), иначе NOTHING_FOUND дует error-rate
            no_answer = SmartAppToMessage(self.NO_ANSWER_COMMAND, message=message, request=None)
            try:
                self._ensure_serializable(no_answer)
            except (Exception, asyncio.CancelledError):
                monitoring.counter_req_in_error(self.app_name, *self._req_in_labels(message))
                raise
            monitoring.counter_req_in_success(self.app_name, *self._req_in_labels(message))
            return 204, "NO CONTENT", no_answer

        try:
            answer_message = SmartAppToMessage(
                answer, message, request=None,
                validators=self.to_msg_validators)
        except (Exception, asyncio.CancelledError):
            monitoring.counter_req_in_error(self.app_name, *self._req_in_labels(message))
            raise
        if answer_message.validate():
            try:
                self._ensure_serializable(answer_message)
            except (Exception, asyncio.CancelledError):
                monitoring.counter_req_in_error(self.app_name, *self._req_in_labels(message))
                raise
            monitoring.counter_req_in_success(self.app_name, *self._req_in_labels(message))
            return 200, "OK", answer_message
        else:
            monitoring.counter_req_in_error(self.app_name, *self._req_in_labels(message))
            return 500, "BAD ANSWER", SmartAppToMessage(self.BAD_ANSWER_COMMAND, message=message, request=None)

    def process_message(self, message: SmartAppFromMessage, *args, **kwargs):
        stats = ""
        log("INCOMING DATA: %(masked_message)s",
            params={
                log_const.KEY_NAME: "incoming_policy_message",
                "masked_message": message.masked_value,
                "message_id": message.incremental_id,
            })

        db_uid = message.db_uid
        with StatsTimer() as load_timer:
            user = self.loop.run_until_complete(self.load_user(db_uid, message))
        monitoring.sampling_load_time(self.app_name, load_timer.secs)
        stats += f"Loading time: {load_timer.msecs} msecs\n"
        with StatsTimer() as script_timer:
            commands = asyncio.get_event_loop().run_until_complete(self.model.answer(message, user))
            if commands:
                answer = self._generate_answers(user, commands, message)
            else:
                answer = None

        stats += f"Script time: {script_timer.msecs} msecs\n"
        with StatsTimer() as save_timer:
            self.loop.run_until_complete(self.save_user(db_uid, user, message))
        monitoring.sampling_save_time(self.app_name, save_timer.secs)
        stats += f"Saving time: {save_timer.msecs} msecs\n"
        log(stats, user=user, params={log_const.KEY_NAME: "timings"})
        self.loop.run_until_complete(self.postprocessor.postprocess(user, message))
        return answer, stats

    def _get_headers(self, environ):
        return [(key, value) for key, value in environ.items() if key.startswith(self.HEADER_START_WITH)]

    # noinspection PyMethodMayBeStatic
    def _get_outgoing_headers(self, incoming_headers, command=None):
        headers = {"CONTENT_TYPE": "application/json"}
        headers.update(incoming_headers)

        if command:
            callback_id = command.request_data.get(CALLBACK_ID_HEADER)
            if callback_id:
                headers[CALLBACK_ID_HEADER] = callback_id

        return list(headers.items())

    def _generate_answers(self, user, commands, message, **kwargs):
        """ Метод генерирует ответы """
        commands = combine_commands(commands, user)
        if len(commands) > 1:
            raise ValueError("Используется несколько команд, а взаимодействие предполагает только один ответ. "
                             "Скорее всего, вы использовали ANSWER_TO_USER и другую команду, например, "
                             "GET_RUNTIME_PERMISSIONS. Попробуйте использовать только одну команду на сценарий "
                             "+ behavior, продолжающий сценарий.")
        answer = commands.pop() if commands else None

        return answer


class HttpMainLoop(BaseHttpMainLoop):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._server = None
        self.location_maper = defaultdict(lambda: self.iterate)
        self.location_maper["/health"] = self.get_health_check

    def __call__(self, environ, start_response):
        location = environ.get('PATH_INFO')
        location_handler = self.location_maper[location]
        return location_handler(environ, start_response)

    def get_health_check(self, environ, start_response):
        status, reason, answer = 200, "OK", "ok"
        start_response(f"{status} {reason}", self._get_outgoing_headers({}))
        return [answer.encode()]

    def iterate(self, environ, start_response):
        try:
            content_length = int(environ.get('CONTENT_LENGTH', '0'))
            body = environ["wsgi.input"].read(content_length).decode()
            headers = self._get_headers(environ)
        except Exception as error:
            log("Error in request data", level="ERROR", exc_info=True)
            monitoring.counter_req_in_error(self.app_name, "invalid", "")
            raise Exception("Error in request data") from error

        try:
            message = SmartAppFromMessage(json.loads(body), headers=headers, headers_required=False,
                                          validators=self.from_msg_validators)
        except Exception:
            monitoring.counter_req_in_error(self.app_name, "invalid", "")
            raise

        status, reason, answer = self.handle_message(message)

        start_response(f"{status} {reason}", self._get_outgoing_headers(headers, answer.command))
        return [answer.value.encode()]

    def run(self):
        self._server = make_server('0.0.0.0', 8000, self.iterate)
        log(
            '''
                Application start via "python manage.py run_app" recommended only for local testing.
                For production it is recommended to start using "gunicorn --config wsgi_config.py 'wsgi:create_app()'
            ''',
            level="WARNING")
        self._server.serve_forever()

    def stop(self, signum, frame):
        if self._server:
            self._server.server_close()
        exit(0)
