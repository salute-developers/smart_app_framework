import random
from typing import Any, Dict, List, Tuple, Union

from core.model.base_user import BaseUser as User
from core.unified_template.unified_template import UnifiedTemplate
from smart_kit.names.static_variables import ASSISTANT_SETTINGS, CHARACTER


DEFAULT_CHARACTER_NAME = "Сбер"


class ReplySelector:
    """Select replies with optional shared indices and runtime parameters."""

    __gender_male = ["1", "male", "м"]

    def get_user_gender(self) -> str:
        if self._user_gender.lower() in self.__gender_male:
            return "male"
        else:
            return "female"

    def __init__(self, items: dict[str, Any], user: User):
        self._user = user
        self._bundles: dict = user.descriptions["bundles"]
        self._user_gender: str = str(user.message.payload.get("client_profile", {}).get("gender") or "")
        self.user_gender: str = self.get_user_gender()
        self.character_gender: str = str(user.message.payload.get("character", {}).get("gender") or "")
        self.character_key: str = str(
            (user.message.payload.get("character", {}).get("name") or False)
            or (user.variables.get(CHARACTER, {}).get("name") or DEFAULT_CHARACTER_NAME)
        )
        self.appeal: str = str(
            (user.message.payload.get("assistant_settings", {}).get("appeal") or "") or
            (user.variables.get(ASSISTANT_SETTINGS, {}).get("appeal") or "") or
            (user.message.payload.get("character", {}).get("appeal") or "") or
            (user.variables.get(CHARACTER, {}).get("appeal") or "")
        )
        self.__suffix = [
            f".{self.character_key}.{self.character_gender}_to_{self.user_gender}",
            f".{self.character_gender}_to_{self.user_gender}",
            f".{self.character_key}.{self.user_gender}",
            f".{self.appeal}",
            f".{self.character_key}",
            f"{self.appeal}",
            ""
        ]
        self._freeze_random_times = 0
        self._freeze_random_number = None

    def _get_reply_list(self, bundle: dict, key: str) -> list:
        nested_replies = bundle.get(key, {})
        for suffix in self.__suffix:
            reply_list = bundle.get(f"{key}{suffix}")
            # At the empty suffix, bundle[key] may be a suffix dictionary,
            # rather than the list of alternatives itself.
            if reply_list and not isinstance(reply_list, dict):
                return reply_list
            if isinstance(nested_replies, dict):
                reply_list = nested_replies.get(suffix)
                if reply_list:
                    return reply_list
        raise KeyError("Key not found")

    def get_text_by_key_with_suffixes(
            self, bundle: dict, key: str, index: int | None = None,
    ) -> Tuple[str, int]:
        """Return a raw reply and its index; only an omitted index uses a freeze."""
        reply_list = self._get_reply_list(bundle, key)
        random_index = random.randint(0, len(reply_list) - 1)
        if index is None:
            if self._freeze_random_times:
                self._freeze_random_times -= 1
                if self._freeze_random_number is None:
                    self._freeze_random_number = random_index
                index = self._freeze_random_number
                if self._freeze_random_times == 0:
                    self._freeze_random_number = None
            else:
                index = random_index
        if index >= len(reply_list):
            index = random_index
        return reply_list[index], index

    def get_text_by_key(
            self,
            bundle_name: str,
            reply_key="",
            reply_keys: List[str] | None = None,
            freeze_random: int = 0,
            reply_params: dict[str, str] | None = None,
    ) -> Union[str, Dict[str, str]]:
        bundle = self._bundles[bundle_name]
        if freeze_random:
            self._freeze_random_times = freeze_random
        if not bundle:
            return ""
        if reply_keys:
            result = {}
            index = None
            for key in reply_keys:
                result[key], index = self.get_text_by_key_with_suffixes(bundle, key, index)
            return result

        result, _ = self.get_text_by_key_with_suffixes(bundle, reply_key)
        if reply_params is not None:
            return result.format(**reply_params) if reply_params else result
        return UnifiedTemplate(result).render(self._user.parametrizer.collect())

    @property
    def raw(self) -> None:
        return None
