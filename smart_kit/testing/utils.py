import inspect
import json
import logging
import types

import requests

from smart_kit.configs import get_app_config
from smart_kit.text_preprocessing.http_text_normalizer import NormalizationError


def to_bool(value):
    if str(value).lower() == "true":
        return True

    if str(value).lower() == "false":
        return False

    if str(value).isdigit():
        value = int(value)

    return bool(value)


def as_is(value):
    return value


__typecast_map = {
    bool: to_bool,
    float: float,
    int: int,
    str: str,
}

TYPECAST_MAP = types.MappingProxyType(__typecast_map)


class TypeCastByAnnotation:
    # Чет выглядит ваще как техномагия
    def items(self):
        res = []
        for var_name in self:
            res.append((var_name, getattr(self, var_name)))
        return res

    def __setattr__(self, key: str, value):
        annotations = {}
        for cls in reversed(type(self).__mro__):
            annotations.update(inspect.get_annotations(cls))
        _type = annotations.get(key)
        _type = TYPECAST_MAP.get(_type, as_is)
        value = _type(value)

        return super().__setattr__(key, value)

    def __contains__(self, item):
        return item in self.__vars__()

    def __iter__(self):
        return iter(self.__vars__())

    def __vars__(self):
        _vars = [
            k for k in self.__dir__()
            if k[:2] != '__' and type(getattr(self, k, '')).__name__ != 'method'
        ]
        return [
            var
            for var in _vars
            if not (var.startswith("_") or var == "exclude" or var in self.exclude)
        ]

    exclude = ()


class Environment(TypeCastByAnnotation):
    chat_id: str
    device_capabilities_misc: bool
    device_capabilities_screen: bool
    device_capabilities_speak: bool
    device_channel: str
    device_channel_version: str
    device_client_type: str
    device_platform_name: str
    device_platform_version: str
    device_surface_version: str
    intent: str
    message_id: int
    message_name: str
    meta_time_timestamp: int
    meta_time_timezone_id: str
    meta_time_timezone_offset_sec: int
    new_session: bool
    project_name: str
    user_channel: str
    user_id: str

    exclude = ("as_dict",)

    def __init__(self):
        self.__message = {"original_text": ""}
        self.character_appeal = "official"
        self.character_gender = "male"
        self.character_id = "sber"
        self.character_name = "Сбер"
        self.chat_id = "1"
        self.config = get_app_config()
        self.device_capabilities_misc = True
        self.device_capabilities_screen = True
        self.device_capabilities_speak = True
        self.device_channel = "MP_SBOL_IOS"
        self.device_channel_version = "9.1"
        self.device_client_type = "RETAIL"
        self.device_platform_name = "iPhone"
        self.device_platform_type = "IOS"
        self.device_platform_version = "11.1"
        self.device_surface = "SBOL"
        self.device_surface_version = "testSurfaceVersion"
        self.intent = None
        self.message_id = 0
        self.message_name = "MESSAGE_TO_SKILL"
        self.meta_time_timestamp = 1432233446145000
        self.meta_time_timezone_id = "Europe/Moscow"
        self.meta_time_timezone_offset_sec = 10800
        self.new_session = False
        self.project_name = "test_project_name"
        self.user_channel = None
        self.user_id = "local_testing_1"

    @property
    def as_dict(self):
        return {
            "messageId": self.message_id,
            "messageName": self.message_name,
            "uuid": {
                "userChannel": self.user_channel,
                "chatId": self.chat_id,
                "userId": self.user_id,
            },
            "payload": {
                "character": {
                    "id": self.character_id,
                    "name": self.character_name,
                    "gender": self.character_gender,
                    "appeal": self.character_appeal,
                },
                "device": {
                    "platformType": self.device_platform_type,
                    "platformVersion": self.device_platform_version,
                    "surface": self.device_surface,
                    "surfaceVersion": self.device_surface_version,
                    "features": {
                        "appTypes": ["DIALOG", "WEB_APP"],
                    },
                    "capabilities": {
                        "misc": {
                            "available": self.device_capabilities_misc,
                        },
                        "screen": {
                            "available": self.device_capabilities_screen,
                        },
                        "speak": {
                            "available": self.device_capabilities_speak,
                        },
                    },
                },
                "intent": self.intent,
                "message": self.__message,
                "meta": {
                    "time": {
                        "timezone_id": self.meta_time_timezone_id,
                        "timezone_offset_sec": self.meta_time_timezone_offset_sec,
                        "timestamp": self.meta_time_timestamp,
                    },
                },
                "new_session": self.new_session,
                "personInfo": {},
                "projectName": self.project_name,
            },
        }

    @property
    def text(self):
        return self.__message["original_text"]

    @text.setter
    def text(self, value):
        config = get_app_config()

        try:
            recognizer = config.NORMALIZER
            norm = json.loads(json.dumps(recognizer(value)))
            tpr = {'original_text': norm['original_text'],
                   'normalized_text': norm['normalized_text'],
                   'tokenized_elements_list': norm['tokenized_elements_list']}
        except (requests.exceptions.RequestException, NormalizationError) as exc:
            tpr = {"original_text": value}
            logging.getLogger(__file__).warning(
                f"\nError due connection to Text Normalizer Server at {self.config.NORMALIZER_ADDRESS}.\n"
                f"Result replaced with empty dict.\n"
                f"You see this warning because you have enabled debug mode at app_config.py.\n"
                f"Error: {exc}"
            )

        self.__message = tpr

    def __str__(self):
        return json.dumps(self.as_dict)


class Settings(TypeCastByAnnotation):
    DISPLAY_RAW: bool = False


class BaseEnvironment(Environment):
    """Базовый Environment, который используется в тестах и локальном тестировании"""
    def __init__(self):
        super().__init__()
        self.__message = {
            "original_text": "",
            "normalized_text": "",
            "tokenized_elements_list": []
        }
        self.alarms = []
        self.timers = []
        self.playing = None
        self.music_alarm = {}
        self.battery = {}
        self.screen_enabled = None
        self.system_name = ""
        self.application_id = ""
        self.project_id = ""
        self.frontend_endpoint = ""
        self.current_app_app_info = {
            "systemName": "",
            "applicationId": "",
            "frontendEndpoint": "",
            "frontendType": "",
        }
        self.current_app_state = {}
        self.device_additional_info_sdk_version = None
        self.background_apps = []
        self.feature_launcher = {}
        self.ui_family = ""
        self.frontend_type = ""
        self.inner_entities = []
        self.server_action_id = None
        self.server_action_parameters = None
        self.ner_prediction = []
        self.text_preprocessing_result = None
        self.capabilities_state = {}
        self.character_appeal = "no_official"
        self.character_gender = "female"
        self.character_id = "joy"
        self.character_name = "Джой"
        self.intent = "weather"
        self.device_surface = ""
        self.device_id = "303042325001000010310c11"
        self.device_model = ""
        self.device_capabilities_led_display_available = False
        self.led_display_turned_on = False
        self.soundbar_active = None
        self.soundbar_members = []
        self.inner_entities = []
        self.function_call_name = ""
        self.function_call_arguments = {}
        self.function_call_processed_arguments = {}
        self.gigachat_func = None
        self.location = {
            "accuracy": 11.8159999847412,
            "lat": 43.481281,
            "lon": 43.5747739,
            "source": "fused",
            "timestamp": 1720774947143,
        }
        self.reverse_geocoding = {
            "city": "Нальчик",
            "city_id": 23572330,
            "country": "Россия",
            "region": "Кабардино-Балкарская Республика",
            "region_id": 23026561,
            "subregion": "Нальчик",
            "subregion_id": 23570786,
        }
        self.meta_time_timezone_id = "Europe/Moscow"
        self.meta_time_timezone_offset_sec = 10800
        self.meta_time = {}
        self.meta_permissions = {}
        self.reminders_playing = False
        self.reminders_playing_ids = []
        self.user_sub = ""
        self.uuid_uuid = "some uuid.uuid"
        self.baby_monitor_type = "parent"
        self.baby_monitor_monitor_enabled = False
        self.baby_monitor_confirmation_required = False
        self.baby_monitor_remote_devices = []

    @property
    def as_dict(self):
        as_dict_result = super().as_dict
        if self.message_name == "SERVER_ACTION" or all([
                self.server_action_id is not None,
                self.server_action_parameters is not None
        ]):
            as_dict_result["payload"]["server_action"] = {
                "action_id": self.server_action_id,
                "parameters": self.server_action_parameters,
            }
        if self.gigachat_func:
            as_dict_result["payload"]["function_call"] = self.gigachat_func
        if not self.meta_time:
            self.meta_time = {
                "timezone_id": self.meta_time_timezone_id,
                "timezone_offset_sec": self.meta_time_timezone_offset_sec,
                "timestamp": self.meta_time_timestamp,
            }
        as_dict_result["payload"]["feature_launcher"] = self.feature_launcher
        as_dict_result["payload"]["app_info"] = {
            "systemName": self.system_name,
            "applicationId": self.application_id,
            "projectId": self.project_id,
            "frontendEndpoint": self.frontend_endpoint,
            "frontendType": self.frontend_type,
        }
        as_dict_result["payload"]["annotations"] = {"ner_prediction": self.ner_prediction}
        as_dict_result["payload"]["device"].update({
            "additionalInfo": {
                "sdk_version": self.device_additional_info_sdk_version,
                "uiFamily": self.ui_family,
            },
            "deviceModel": self.device_model,
            "deviceId": self.device_id,
            "capabilities": {
                "led_display": {
                    "available": self.device_capabilities_led_display_available
                }
            }
        })
        as_dict_result["payload"]["inner_entities"] = self.inner_entities
        as_dict_result["payload"]["meta"].update({
            "location": self.location,
            "battery": self.battery,
            "alarm": {
                "alarms": self.alarms,
                "alarmsCounter": 0,
                "clocks": [],
                "playing": self.playing,
                "timers": self.timers,
                "music_alarm": self.music_alarm
            },
            "features": {
                "screen": {
                    "enabled": self.screen_enabled
                }
            },
            "current_app": {
                "app_info": self.current_app_app_info,
                "state": self.current_app_state,
            },
            "time": self.meta_time,
            "background_apps": self.background_apps,
            "deviceGroups": {
                "soundBar": {
                    "id": "3d2ca7b1-1560-4966-8be3-ad22346c98c4",
                    "members": self.soundbar_members,
                    "properties": {
                        "active": self.soundbar_active
                    }
                }
            },
            "permissions": self.meta_permissions
        })
        as_dict_result["payload"]["reverseGeocoding"] = self.reverse_geocoding

        if self.function_call_name:
            as_dict_result["payload"]["function_call"] = {
                "name": self.function_call_name,
                "arguments": self.function_call_arguments,
                "processed_arguments": self.function_call_processed_arguments
            }
        return as_dict_result
