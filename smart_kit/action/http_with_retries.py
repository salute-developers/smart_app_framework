from aiohttp import ClientTimeout

from core.logging.logger_utils import log
from core.http import DEFAULT_HTTP_TIMEOUT, MIN_ATTEMPT_TIME, HttpPolicy, http_request
from smart_kit.action.http import HTTPRequestAction, get_metric_app_name


class HTTPRequestActionWithRetries(HTTPRequestAction):
    """HTTPRequestAction с перезапросом (type "http_request_with_retries").

    Цикл ретраев - единый, в core.http.http_request; здесь только маппинг
    template_settings в HttpPolicy и возврат legacy-семантики TIMEOUT/CONNECTION.
    Сетевые ошибки ретраятся всегда, по статусу - только http_request_retry_statuses.
    Внимание: хук _on_response (сохранение cookies у HTTPRequestActionWithCookie)
    в этом экшене не вызывается - cookie-интеграции на ретраи не переводятся.

    Настройки в template_settings:
      http_request_max_attempts    — общее число попыток, по умолчанию 3;
      http_request_retry_statuses  — статусы для перезапроса, по умолчанию [429, 502, 503, 504];
      http_request_retry_delay     — пауза перед повтором (сек), по умолчанию 0;
      http_request_timeout         — таймаут одной попытки, по умолчанию 1.5;
      http_request_total_deadline  — общий бюджет всех попыток, по умолчанию 4.5.

    Example:
        {
            "type": "http_request_with_retries",
            "params": {
                "integration_name": "isearch",
                "method": "POST",
                "url": "https://some_url.com/...",
                ...
            },
            "store": "...",    // переменная user.variables для результата
            "behavior": "..."  // behavior, вызываемый после запроса
        }
    """

    DEFAULT_MAX_ATTEMPTS = 3
    MAX_ATTEMPTS_LIMIT = 5
    # 500 не ретраим по дефолту: приложение могло отработать до ошибки
    DEFAULT_RETRY_STATUSES = (429, 502, 503, 504)
    DEFAULT_RETRY_DELAY = 0
    DEFAULT_TOTAL_DEADLINE = 4.5

    # REQ_OUT-метрики и sent_http_request/got_http_response логи отсылает core.http
    req_out_emitted_by_client = True
    log_request_before_send = False

    @staticmethod
    def _get_template_settings(user) -> dict:
        settings = getattr(user, "settings", None)
        if settings is None:
            return {}
        try:
            return settings["template_settings"] or {}
        except (KeyError, TypeError):
            return {}

    def _get_max_attempts(self, user) -> int:
        value = self._get_template_settings(user).get("http_request_max_attempts", self.DEFAULT_MAX_ATTEMPTS)
        try:
            attempts = int(value)
        except (TypeError, ValueError):
            log(f"{self.__class__.__name__}: invalid http_request_max_attempts value %(value)s, "
                f"using default %(default)s", user=user,
                params={"value": value, "default": self.DEFAULT_MAX_ATTEMPTS}, level="WARNING")
            return self.DEFAULT_MAX_ATTEMPTS
        if not 1 <= attempts <= self.MAX_ATTEMPTS_LIMIT:
            log(f"{self.__class__.__name__}: http_request_max_attempts %(value)s out of "
                f"[1, %(limit)s], using %(clamped)s", user=user,
                params={"value": attempts, "limit": self.MAX_ATTEMPTS_LIMIT,
                        "clamped": min(max(attempts, 1), self.MAX_ATTEMPTS_LIMIT)}, level="WARNING")
            attempts = min(max(attempts, 1), self.MAX_ATTEMPTS_LIMIT)
        return attempts

    def _get_retry_statuses(self, user) -> tuple:
        statuses = self._get_template_settings(user).get(
            "http_request_retry_statuses", self.DEFAULT_RETRY_STATUSES)
        if statuses is None:
            # YAML-ключ без значения = пропуск настройки, не пустой whitelist
            return self.DEFAULT_RETRY_STATUSES
        # скаляр или список; явный [] выключает статусные ретраи
        if not isinstance(statuses, (list, tuple, set, frozenset)):
            statuses = [statuses]
        normalized = []
        for status in statuses:
            try:
                status = int(status)
            except (TypeError, ValueError):
                log(f"{self.__class__.__name__}: invalid http_request_retry_statuses value %(value)s ignored",
                    user=user, params={"value": status}, level="WARNING")
                continue
            if not 100 <= status < 600:
                log(f"{self.__class__.__name__}: http_request_retry_statuses %(value)s is not an HTTP status, ignored",
                    user=user, params={"value": status}, level="WARNING")
                continue
            normalized.append(status)
        if statuses and not normalized:
            return self.DEFAULT_RETRY_STATUSES
        return tuple(normalized)

    def _get_retry_delay(self, user) -> float:
        value = self._get_template_settings(user).get("http_request_retry_delay", self.DEFAULT_RETRY_DELAY)
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            log(f"{self.__class__.__name__}: invalid http_request_retry_delay value %(value)s, "
                f"using default %(default)s", user=user,
                params={"value": value, "default": self.DEFAULT_RETRY_DELAY}, level="WARNING")
            return self.DEFAULT_RETRY_DELAY

    def _get_total_deadline(self, user) -> float:
        value = self._get_template_settings(user).get("http_request_total_deadline", self.DEFAULT_TOTAL_DEADLINE)
        try:
            value = float(value)
        except (TypeError, ValueError):
            value = -1
        if value < MIN_ATTEMPT_TIME:
            log(f"{self.__class__.__name__}: invalid http_request_total_deadline value %(value)s, "
                f"using default %(default)s", user=user,
                params={"value": value, "default": self.DEFAULT_TOTAL_DEADLINE}, level="WARNING")
            return self.DEFAULT_TOTAL_DEADLINE
        return value

    def _get_attempt_timeout(self, user, request_parameters: dict) -> float:
        # timeout behavior (300с) съедает весь дедлайн: явный из params - как есть, иначе настройка навыка
        if self.method_params.get("timeout") is not None:
            timeout = request_parameters.get("timeout")
            if isinstance(timeout, ClientTimeout):
                timeout = timeout.total
            try:
                timeout = float(timeout)
            except (TypeError, ValueError):
                timeout = -1
            if timeout >= MIN_ATTEMPT_TIME:
                return timeout
            log(f"{self.__class__.__name__}: invalid params timeout value %(value)s, "
                f"using http_request_timeout", user=user, params={"value": timeout}, level="WARNING")
        value = self._get_template_settings(user).get("http_request_timeout", DEFAULT_HTTP_TIMEOUT)
        try:
            return max(MIN_ATTEMPT_TIME, float(value))
        except (TypeError, ValueError):
            log(f"{self.__class__.__name__}: invalid http_request_timeout value %(value)s, "
                f"using default %(default)s", user=user,
                params={"value": value, "default": DEFAULT_HTTP_TIMEOUT}, level="WARNING")
            return DEFAULT_HTTP_TIMEOUT

    async def _make_response(self, request_parameters: dict, user) -> tuple:
        timeout_total = self._get_attempt_timeout(user, request_parameters)
        request_parameters.pop("timeout", None)
        total_deadline = self._get_total_deadline(user)
        if timeout_total >= total_deadline:
            log(f"{self.__class__.__name__}: http_request_timeout %(timeout)s eats the whole "
                f"http_request_total_deadline %(deadline)s, retries will not fit", user=user,
                params={"timeout": timeout_total, "deadline": total_deadline}, level="WARNING")
        policy = HttpPolicy(
            timeout=timeout_total,
            retries=self._get_max_attempts(user),
            retry_statuses=frozenset(self._get_retry_statuses(user)),
            retry_delay=self._get_retry_delay(user),
            total_deadline=total_deadline,
        )
        result = await http_request(
            method=request_parameters.pop("method", self.DEFAULT_METHOD),
            url=request_parameters.pop("url"),
            integration_name=self.integration_name,
            app_name=get_metric_app_name(user),
            policy=policy,
            masking_fields=self._get_template_settings(user).get("masking_fields"),
            user=user,
            **request_parameters,
        )
        if result.is_ok:
            return result.data, None
        error = self.TIMEOUT if result.error_type in ("timeout", "deadline") else self.CONNECTION
        return None, error
