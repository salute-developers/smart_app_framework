from __future__ import annotations

import random
from typing import Any

import core.logging.logger_constants as log_const
from core.basic_models.actions.command import Command
from core.basic_models.requirement.basic_requirements import Requirement
from core.configs.global_constants import KAFKA
from core.logging.logger_utils import current_scenario_id, exception_text, is_new_logs_enabled, log
from core.model.base_user import BaseUser
from core.model.factory import build_factory, factory, list_factory
from core.model.registered import Registered
from core.text_preprocessing.base import BaseTextPreprocessingResult
from core.unified_template.unified_template import UnifiedTemplate

actions = Registered()
action_factory = build_factory(actions)


class Action:
    """ Базовый класс для действий в сценариях, хранящий информацию о сценарии: id, version.

    Запуск действия обеспечивается методом run. В случае ошибки выполнения вызывается метод on_run_error. Атрибут id
    используется в качестве идентификатора действия, по которому можно вызвать действие. Атрибут version используется
    для отслеживания версии объекта, например, при обновлении SmartUpdatableDescriptionsItems.
    """
    version: int | None
    id: str | None
    # Условное действие пишет свой лог перехода (log_chosen_branch); в "called action" его не дублируем
    logs_chosen_branch = False

    def __init__(self, items: dict[str, Any] | None = None, id: str | None = None):
        items = items or {}
        self.id = id
        self.version = items.get("version", -1)
        self._type_name: str | None = items.get("type")

    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None = None) -> list[Command] | None:
        raise NotImplementedError

    def on_run_error(self, text_preprocessing_result: BaseTextPreprocessingResult, user: BaseUser):
        params = {log_const.KEY_NAME: log_const.HANDLED_EXCEPTION_VALUE,
                  "masked_message": user.message.masked_value}
        if is_new_logs_enabled(user):
            params["action_id"] = get_action_log_name(self)
            params["exception"] = exception_text()
            message = "exc_handler: action %(action_id)s failed: %(exception)s. Return None."
            if (scenario_id := current_scenario_id.get()) is not None:
                params["scenario_id"] = scenario_id
                message = "exc_handler: %(scenario_id)s: action %(action_id)s failed: %(exception)s. Return None."
        else:
            message = "exc_handler: Action failed to run. Return None. MESSAGE: %(masked_message)s."
        log(message, user, params, level="ERROR", exc_info=True)
        return None


def get_action_log_name(action: Action | None) -> str | None:
    """Имя действия для логов: id из справочника, иначе type из описания, иначе имя класса."""
    if action is None:
        return None
    return action.id or getattr(action, "_type_name", None) or action.__class__.__name__


def get_requirement_log_name(requirement: Requirement) -> str:
    """Имя условия для логов: id или type из описания; у составных — вложенные условия в скобках."""
    items = getattr(requirement, "items", None)
    type_name = items.get("type") if isinstance(items, dict) else None
    name = getattr(requirement, "id", None) or type_name or requirement.__class__.__name__
    children = getattr(requirement, "requirements", None)
    if isinstance(children, list):
        return f"{name}({', '.join(get_requirement_log_name(child) for child in children)})"
    if isinstance(child := getattr(requirement, "requirement", None), Requirement):
        return f"{name}({get_requirement_log_name(child)})"
    return name


def log_chosen_branch(action: Action, user: BaseUser, chosen: Action | None,
                      passed: Requirement | None = None, failed: list[Requirement] | None = None,
                      option: int | None = None, options_count: int | None = None,
                      scenario: str | None = None) -> None:
    """Лог условного перехода (template_settings.new_logs_enabled): откуда, куда и по какому условию.

    passed — сработавшее условие (None — ветка else или ничего), failed — не прошедшие до него условия,
    option/options_count — номер сработавшего варианта в choice.
    """
    if scenario is None and isinstance(template := getattr(chosen, "scenario", None), UnifiedTemplate):
        scenario = str(template.input)
    if scenario:
        target = f"scenario {scenario}"
    elif chosen is not None:
        target = f"action {get_action_log_name(chosen)}"
    else:
        target = None
    failed_names = [get_requirement_log_name(requirement) for requirement in failed or []]

    if passed is not None:
        reason = f"{get_requirement_log_name(passed)} passed"
        details = []
        if option is not None:
            details.append(f"option {option} of {options_count}")
        if failed_names:
            details.append(f"failed before: {', '.join(failed_names)}")
        if details:
            reason += f" ({'; '.join(details)})"
    elif len(failed_names) == 1:
        reason = f"{failed_names[0]} failed"
    else:
        reason = f"no option passed (failed: {', '.join(failed_names)})"
    if passed is None:
        reason += ", else" if target else ", nothing to run"

    params = {
        log_const.KEY_NAME: "chosen_branch",
        "action": get_action_log_name(action),
        "source": current_scenario_id.get() or get_action_log_name(action),
        "target": target,
        "passed": get_requirement_log_name(passed) if passed is not None else None,
        "failed": failed_names,
        "reason": reason,
    }
    if target:
        log("%(source)s -> %(target)s: %(reason)s", user, params)
    else:
        log("%(source)s: %(reason)s", user, params)


class CommandAction(Action):
    """ Базовый класс для запроса к другому сервису, хранящий информацию о типе, методе и данных запроса.

    """
    DEFAULT_REQUEST_TYPE = KAFKA
    version: int | None
    command: str
    request_type: str | None
    request_data: dict[str, str] | None

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        items = items or {}
        self.command = items.get("command")
        self.request_type = items.get("request_type") or self.DEFAULT_REQUEST_TYPE
        self.request_data = items.get("request_data")


class DoingNothingAction(CommandAction):
    version: int | None
    command: str
    nodes: dict[str, str]

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        self.nodes = items.get("nodes") or {}

    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None = None) -> list[Command]:
        commands = []
        commands.append(Command(self.command, self.nodes, self.id, request_type=self.request_type,
                                request_data=self.request_data))
        return commands


class RequirementAction(Action):
    version: int | None
    requirement: Requirement
    internal_item: Action

    FIELD_KEY = "action"

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        self._requirement: str = items["requirement"]
        # can be used not only with actions but with every entity which implements Action interface
        # to not change statics "item" key is added
        self._item: str = items[self.FIELD_KEY]

        self.requirement = self.build_requirement()
        self.internal_item = self.build_internal_item()

    @factory(Requirement)
    def build_requirement(self) -> str:
        return self._requirement

    @factory(Action)
    def build_internal_item(self) -> str:
        return self._item

    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None = None) -> list[Command]:
        commands = []
        if self.requirement.check(text_preprocessing_result, user, params):
            commands.extend(await self.internal_item.run(user, text_preprocessing_result, params) or [])
        return commands


class ChoiceAction(Action):
    logs_chosen_branch = True
    version: int | None
    items: list[RequirementAction]
    else_item: Action | None

    FIELD_REQUIREMENT_KEY = "requirement_actions"
    FIELD_ELSE_KEY = "else_action"

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        self._requirement_items: list[str] = items[self.FIELD_REQUIREMENT_KEY]
        self._else_item: str | None = items.get(self.FIELD_ELSE_KEY)

        self.items = self.build_items()

        if self._else_item:
            self.else_item = self.build_else_item()
        else:
            self.else_item = None

    @list_factory(RequirementAction)
    def build_items(self) -> list[str]:
        return self._requirement_items

    @factory(Action)
    def build_else_item(self) -> str | None:
        return self._else_item

    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None = None) -> list[Command]:
        commands = []
        choice_is_made = False
        failed = []
        for index, item in enumerate(self.items, 1):
            checked = item.requirement.check(text_preprocessing_result, user, params)
            if checked:
                if is_new_logs_enabled(user):
                    log_chosen_branch(self, user, item.internal_item, passed=item.requirement, failed=failed,
                                      option=index, options_count=len(self.items))
                commands.extend(await item.internal_item.run(user, text_preprocessing_result, params) or [])
                choice_is_made = True
                break
            failed.append(item.requirement)
        if not choice_is_made and self._else_item:
            if is_new_logs_enabled(user):
                log_chosen_branch(self, user, self.else_item, failed=failed)
            commands.extend(await self.else_item.run(user, text_preprocessing_result, params) or [])
        elif not choice_is_made and is_new_logs_enabled(user):
            log_chosen_branch(self, user, None, failed=failed)
        return commands


class ElseAction(Action):
    logs_chosen_branch = True
    version: int | None
    requirement: Requirement
    item: Action
    else_item: Action | None

    FIELD_ITEM_KEY = "action"
    FIELD_ELSE_KEY = "else_action"

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        self._requirement: str = items["requirement"]
        self._item: str = items[self.FIELD_ITEM_KEY]
        self._else_item: str | None = items.get(self.FIELD_ELSE_KEY)

        self.requirement = self.build_requirement()
        self.item = self.build_item()
        if self._else_item:
            self.else_item = self.build_else_item()
        else:
            self.else_item = None

    @factory(Requirement)
    def build_requirement(self) -> str:
        return self._requirement

    @factory(Action)
    def build_item(self) -> str:
        return self._item

    @factory(Action)
    def build_else_item(self) -> str | None:
        return self._else_item

    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None | None = None) -> list[Command]:
        commands = []
        if self.requirement.check(text_preprocessing_result, user, params):
            if is_new_logs_enabled(user):
                log_chosen_branch(self, user, self.item, passed=self.requirement)
            commands.extend(await self.item.run(user, text_preprocessing_result, params) or [])
        elif self._else_item:
            if is_new_logs_enabled(user):
                log_chosen_branch(self, user, self.else_item, failed=[self.requirement])
            commands.extend(await self.else_item.run(user, text_preprocessing_result, params) or [])
        elif is_new_logs_enabled(user):
            log_chosen_branch(self, user, None, failed=[self.requirement])
        return commands


class ActionOfActions(Action):
    version: int | None
    actions: list[Action]

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        self._actions: list[str] = items.get("actions") or []
        self.actions = self.build_actions()

    @list_factory(Action)
    def build_actions(self) -> list[Action]:
        return self._actions


class CompositeAction(ActionOfActions):
    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None = None) -> list[Command]:
        commands = []
        for action in self.actions:
            commands.extend(await action.run(user, text_preprocessing_result, params) or [])
        return commands


class NonRepeatingAction(ActionOfActions):
    last_action_ids_storage: str

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        self._actions_count = len(items["actions"])
        self._last_action_ids_storage = items["last_action_ids_storage"]

    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None = None) -> list[Command]:
        commands = []
        last_ids = user.last_action_ids[self._last_action_ids_storage]
        all_indexes = list(range(self._actions_count))
        max_last_ids_count = self._actions_count - 1
        # get last_actions_ids slice with max_len of max_last_ids_count
        last_actions_ids = last_ids.get_list()[-max_last_ids_count:]
        available_indexes = list(set(all_indexes) - set(last_actions_ids))
        action_index = random.choice(available_indexes)
        action = self.actions[action_index]
        last_ids.add(action_index)
        commands.extend(await action.run(user, text_preprocessing_result, params) or [])
        return commands


class RandomAction(Action):
    actions: list[Action]

    def __init__(self, items: dict[str, Any], id: str | None = None):
        super().__init__(items, id)
        self._raw_actions: list[str] = items["actions"]
        self.actions = self.build_actions()

    @list_factory(Action)
    def build_actions(self) -> list[Action]:
        return self._raw_actions

    async def run(self, user: BaseUser, text_preprocessing_result: BaseTextPreprocessingResult,
                  params: dict[str, str | float | int] | None = None) -> list[Command]:
        commands = []
        pos = random.randint(0, len(self._raw_actions) - 1)
        action = self.actions[pos]
        commands.extend(await action.run(user, text_preprocessing_result, params=params) or [])
        return commands
