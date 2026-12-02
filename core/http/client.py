"""Универсальный HTTP-клиент фреймворка: ретраи, логирование и метрики
реестра доступности (REQ_OUT_SUCCESS/REQ_OUT_ERROR, http_error, req_out_retry,
http_response_time). Сетевые и HTTP-ошибки не пробрасываются в бизнес-логику -
возвращается HttpResponse. Политика вызова - HttpPolicy; для конфигурации
навыка из коробки используется экшен http_request_with_retries."""
import asyncio
import json
import re
import sys
import time
from copy import deepcopy
from dataclasses import dataclass, replace
from http import HTTPStatus
from typing import Any, FrozenSet, Optional

import aiohttp

import core.logging.logger_constants as log_const
from core.logging.logger_utils import log
from core.monitoring.monitoring import monitoring, resolve_app_name
from core.utils.masking_message import masking

if sys.version_info >= (3, 11):
    from asyncio import timeout as _outer_timeout
else:  # pragma: no cover - py3.10
    from async_timeout import timeout as _outer_timeout

DEFAULT_HTTP_RETRIES = 3
MAX_POLICY_RETRIES = 10
DEFAULT_HTTP_TIMEOUT = 1.5
# внешний таймаут чуть позже внутреннего: aiohttp должен отвалиться сам, до сбора метрик
TIMEOUT_EPSILON = 0.01
# с меньшим остатком дедлайна попытка гарантированно упадет и породит мусорные метрики
MIN_ATTEMPT_TIME = 0.05
MAX_LOG_BODY_CHARS = 4096
MAX_RESPONSE_BYTES = 2 * 1024 * 1024

SENSITIVE_HEADERS = frozenset({
    "authorization", "proxy-authorization", "cookie", "set-cookie",
    "x-api-key", "x-auth-token", "token", "apikey", "api-key",
    "x-amz-security-key", "x-csrf-token", "secret", "signature",
    "www-authenticate", "sid",
})

# домыливаем по подстроке (access_token, api_key...); sid - только точное имя,
# как подстрока он ловит outside/consideration
SENSITIVE_NAME_PARTS = ("token", "key", "auth", "secret", "password", "credential", "session")

RETRYABLE_4XX = frozenset({HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS})


@dataclass(frozen=True)
class HttpPolicy:
    """Политика одного логического HTTP-вызова.

    retries - общее число попыток; http_error_retries - под-бюджет повторов для
    статусов из error_retry_statuses (при пустом списке применяется к любым).
    retry_statuses - whitelist статусов для ретрая (сетевые ошибки ретраятся всегда).
    Сетевые ошибки получают синтетические статусы 503/504/500, поэтому
    no_retry_statuses стоит заполнять только реальными ответными статусами.
    unexpected и too_large не ретраятся никогда.
    """
    timeout: float = DEFAULT_HTTP_TIMEOUT
    initial_timeout: Optional[float] = None
    timeout_step: float = 0.0
    retries: int = DEFAULT_HTTP_RETRIES
    total_deadline: Optional[float] = None
    http_error_retries: Optional[int] = None
    error_retry_statuses: FrozenSet[int] = frozenset()
    retry_statuses: Optional[FrozenSet[int]] = None
    retry_delay: float = 0.0
    no_retry_statuses: FrozenSet[int] = frozenset()

    @classmethod
    def from_dict(cls, data: dict) -> "HttpPolicy":
        policy = cls(
            timeout=float(data.get("timeout", DEFAULT_HTTP_TIMEOUT)),
            initial_timeout=(float(data["initial_timeout"])
                             if data.get("initial_timeout") is not None else None),
            timeout_step=float(data.get("timeout_step", 0.0)),
            retries=int(data.get("retries", DEFAULT_HTTP_RETRIES)),
            total_deadline=(float(data["total_deadline"])
                            if data.get("total_deadline") is not None else None),
            http_error_retries=(int(data["http_error_retries"])
                                if data.get("http_error_retries") is not None else None),
            error_retry_statuses=_int_set(data.get("error_retry_statuses")),
            retry_statuses=(_int_set(data["retry_statuses"])
                            if data.get("retry_statuses") is not None else None),
            retry_delay=float(data.get("retry_delay", 0.0)),
            no_retry_statuses=_int_set(data.get("no_retry_statuses")),
        )
        policy.validate()
        return policy

    def attempt_timeout(self, attempt: int) -> float:
        if self.initial_timeout is None:
            return self.timeout
        return self.initial_timeout + (attempt - 1) * self.timeout_step

    def validate(self) -> None:
        if self.timeout <= 0 or (self.initial_timeout is not None and self.initial_timeout <= 0):
            raise ValueError(f"HttpPolicy timeout must be > 0, got timeout={self.timeout}, "
                             f"initial_timeout={self.initial_timeout}")
        if self.timeout_step < 0:
            raise ValueError(f"HttpPolicy timeout_step must be >= 0, got {self.timeout_step}")
        if self.retry_delay < 0:
            raise ValueError(f"HttpPolicy retry_delay must be >= 0, got {self.retry_delay}")
        if not 1 <= self.retries <= MAX_POLICY_RETRIES:
            raise ValueError(f"HttpPolicy retries must be in [1, {MAX_POLICY_RETRIES}], got {self.retries}")
        if self.http_error_retries is not None and self.http_error_retries < 0:
            raise ValueError(f"HttpPolicy http_error_retries must be >= 0, got {self.http_error_retries}")
        for name in ("retry_statuses", "no_retry_statuses", "error_retry_statuses"):
            statuses = getattr(self, name) or ()
            bad = [s for s in statuses if not 100 <= s < 600]
            if bad:
                raise ValueError(f"HttpPolicy {name} must contain HTTP statuses 100-599, got {bad}")
        if self.total_deadline is not None and self.total_deadline <= TIMEOUT_EPSILON:
            raise ValueError(f"HttpPolicy total_deadline must be > {TIMEOUT_EPSILON}, got {self.total_deadline}")


def _int_set(value) -> FrozenSet[int]:
    """Набор статусов из конфига ("429" из YAML -> 429, скаляр -> один элемент)."""
    if value is None:
        return frozenset()
    if not isinstance(value, (list, tuple, set, frozenset)):
        value = [value]
    return frozenset(int(item) for item in value)


@dataclass(frozen=True)
class HttpResponse:
    data: Any
    status: int
    attempts: int
    # "" (успех), timeout, connection, unexpected, cancelled, deadline, too_large, http_<status>
    error_type: str = ""

    @property
    def is_ok(self) -> bool:
        # too_large дает error_type при валидном 2xx - это не успех
        return not self.error_type and HTTPStatus.OK <= self.status < HTTPStatus.BAD_REQUEST


def _is_sensitive_name(name: Any) -> bool:
    lowered = str(name).lower()
    return lowered in SENSITIVE_HEADERS or any(part in lowered for part in SENSITIVE_NAME_PARTS)


def mask_headers(headers: Any) -> dict:
    if not headers:
        return {}
    return {
        key: "***" if _is_sensitive_name(key) else value
        for key, value in dict(headers).items()
    }


def mask_cookies(cookies: Any) -> dict:
    # значение куки почти всегда сессионный креденшел - в лог идут только имена
    if not cookies:
        return {}
    return {key: "***" for key in dict(cookies)}


def _mask_query(query: str) -> str:
    masked = []
    for pair in query.split("&"):
        name, eq, value = pair.partition("=")
        masked.append(name + eq + ("***" if _is_sensitive_name(name) else value))
    return "&".join(masked)


def mask_url(url: Any) -> str:
    # красим query и user:pass@; сегменты пути не трогаем - токен не отличить от id ресурса
    text = str(url)
    match = re.match(r"(?i)^([a-z0-9+.-]+://)([^/?#]*)", text)
    if match and "@" in match.group(2):
        userinfo, _, host = match.group(2).partition("@")
        login, colon, _ = userinfo.partition(":")
        text = match.group(1) + login + (colon + "***" if colon else "") + "@" + host + text[match.end():]
    path, sep, query = text.partition("?")
    if not query:
        return path
    return path + sep + _mask_query(query)


_SECRET_PAIR_RE = re.compile(
    r"(?i)\b([a-z0-9_-]*(?:token|key|secret|password|passwd|auth|credential|session)[a-z0-9_-]*)=[^&\s\"']+")
_BEARER_RE = re.compile(r"(?i)bearer\s+[a-z0-9._~+/=-]+")
_FORM_BODY_RE = re.compile(r"^[A-Za-z0-9_.%-]+=")


def _scrub_secrets(text: str) -> str:
    # сообщения aiohttp-ошибок включают URL целиком - вычищаем креды из произвольного текста
    text = _SECRET_PAIR_RE.sub(lambda m: f"{m.group(1)}=***", text)
    return _BEARER_RE.sub("Bearer ***", text)


def mask_body(body: Any, masking_fields: dict | list | None = None) -> Any:
    if isinstance(body, bytes):
        body = body.decode("utf-8", "backslashreplace")
    if isinstance(body, (dict, list)):
        masked = masking(deepcopy(body), masking_fields)
        dumped = json.dumps(masked, ensure_ascii=False, default=str)
        return _clip(dumped) if len(dumped) > MAX_LOG_BODY_CHARS else masked
    if isinstance(body, str):
        try:
            parsed = json.loads(body)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            masked = masking(deepcopy(parsed), masking_fields)
            return json.dumps(masked, ensure_ascii=False, default=str)
        if _FORM_BODY_RE.match(body):
            return _mask_query(body)
    return _clip(body)


def _clip(value: Any) -> Any:
    if isinstance(value, str) and len(value) > MAX_LOG_BODY_CHARS:
        return value[:MAX_LOG_BODY_CHARS] + f"...[truncated, total {len(value)} chars]"
    return value


def _parse_body(raw: bytes, content_type: str) -> tuple:
    if not raw:
        return None, False
    text = raw.decode("utf-8", "backslashreplace")
    try:
        return json.loads(text), False
    except ValueError:
        return text, "json" in (content_type or "")


async def http_request(
        method: str,
        url: str,
        integration_name: str,
        *,
        timeout: Optional[float] = None,
        retries: Optional[int] = None,
        policy: Optional[HttpPolicy] = None,
        session: Optional[aiohttp.ClientSession] = None,
        app_name: Optional[str] = None,
        masking_fields: dict | list | None = None,
        user=None,
        **kwargs: Any,
) -> HttpResponse:
    """Выполняет HTTP-запрос с ретраями, логированием и REQ_OUT-метриками.
    Сетевые и HTTP-ошибки не пробрасываются - возвращается HttpResponse.

    integration_name - имя интеграции для логов и метрик (разрез REQ_OUT).
    policy - HttpPolicy целиком; timeout/retries - разовые переопределения.
    session - переиспользуемая ClientSession (для частых вызовов сохраняет
        keep-alive); по умолчанию одна на логический вызов.
    masking_fields - поля для маскировки в логах по правилам навыка.
    kwargs уходят в ClientSession.request как есть (json, data, headers...);
    имена timeout/retries/policy/session/app_name/masking_fields/user зарезервированы.

    По умолчанию ретраятся и не-идемпотентные POST (сетевая ошибка возможна уже
    после обработки запроса сервером) - для платежей задавайте retries=1, узкий
    retry_statuses или ключ идемпотентности.
    """
    app_name = resolve_app_name(app_name)
    policy = policy or HttpPolicy()
    if isinstance(timeout, aiohttp.ClientTimeout):
        timeout = timeout.total
    if timeout is not None:
        policy = replace(policy, timeout=timeout, initial_timeout=None)
    if retries is not None:
        policy = replace(policy, retries=retries)
    policy.validate()

    request_body = kwargs.get("json") if kwargs.get("json") is not None else kwargs.get("data")
    try:
        masked_request_body = mask_body(request_body, masking_fields)
    except Exception:
        masked_request_body = "<masking failed>"
    body_key = "json" if kwargs.get("json") is not None else "data"

    own_session = session is None
    if own_session:
        session = aiohttp.ClientSession()

    status: Optional[int] = None
    data: Any = None
    attempts = 0
    http_error_retries_used = 0
    last_error_type = ""
    started_total = time.monotonic()
    try:
        while attempts < policy.retries:
            remaining = None
            if policy.total_deadline is not None:
                remaining = policy.total_deadline - (time.monotonic() - started_total)
                if remaining < MIN_ATTEMPT_TIME:
                    break
            if attempts:
                if policy.retry_delay > 0:
                    if remaining is not None and remaining <= policy.retry_delay:
                        # пауза не влезает в дедлайн: долбить сервер без паузы хуже, чем не ретраить
                        break
                    await asyncio.sleep(policy.retry_delay)
                    if remaining is not None:
                        remaining = policy.total_deadline - (time.monotonic() - started_total)
                        if remaining < MIN_ATTEMPT_TIME:
                            break
                monitoring.counter_req_out_retry(app_name, integration_name, last_error_type)
            attempts += 1
            attempt_timeout = policy.attempt_timeout(attempts)
            if remaining is not None:
                attempt_timeout = min(attempt_timeout, remaining)
            try:
                log_params = {
                    log_const.KEY_NAME: "sent_http_request",
                    "integration_name": integration_name,
                    "method": method,
                    "url": mask_url(url),
                    "attempt": attempts,
                    "timeout": attempt_timeout,
                    "headers": mask_headers(kwargs.get("headers")),
                }
                if request_body is not None:
                    log_params[body_key] = masked_request_body
                if isinstance(kwargs.get("params"), dict):
                    log_params["params"] = mask_headers(kwargs["params"])
                elif isinstance(kwargs.get("params"), str):
                    log_params["params"] = _mask_query(kwargs["params"])
                if kwargs.get("cookies"):
                    log_params["cookies"] = mask_cookies(kwargs["cookies"])
                if kwargs.get("proxy"):
                    log_params["proxy"] = mask_url(kwargs["proxy"])
                log(
                    "OUTGOING HTTP REQUEST: %(method)s %(url)s",
                    user=user,
                    params=log_params,
                )
            except Exception as error:
                log("HTTP REQUEST LOG FAILED: %(error)s", user=user, level="ERROR",
                    params={log_const.KEY_NAME: "http_log_failed", "integration_name": integration_name,
                            "error": type(error).__name__})
            started = time.monotonic()
            error_type = ""
            server_replied = False
            too_large = False
            try:
                async with _outer_timeout(attempt_timeout):
                    async with session.request(
                            method=method, url=url,
                            timeout=aiohttp.ClientTimeout(
                                total=max(attempt_timeout - TIMEOUT_EPSILON, 0.001)),
                            **kwargs
                    ) as response:
                        status = int(response.status)
                        raw = await response.content.read(MAX_RESPONSE_BYTES + 1)
                        too_large = len(raw) > MAX_RESPONSE_BYTES
                        if too_large:
                            data, parse_failed = None, False
                        else:
                            data, parse_failed = _parse_body(raw, response.content_type)
                server_replied = True
                try:
                    log(
                        "INCOMING HTTP RESPONSE: %(status)s",
                        user=user,
                        params={
                            log_const.KEY_NAME: "got_http_response",
                            "integration_name": integration_name,
                            "method": method,
                            "url": mask_url(url),
                            "attempt": attempts,
                            "status": status,
                            "headers": mask_headers(response.headers),
                            "cookie": mask_cookies(response.cookies),
                            "body": mask_body(data, masking_fields),
                        },
                    )
                except Exception as error:
                    # логирование не должно превращать успешный ответ в ретрай
                    log("HTTP RESPONSE LOG FAILED: %(error)s", user=user, level="ERROR",
                        params={log_const.KEY_NAME: "http_log_failed", "integration_name": integration_name,
                                "error": type(error).__name__})
                if not HTTPStatus.OK <= status < HTTPStatus.BAD_REQUEST:
                    error_type = f"http_{status}" if 100 <= status < 600 else "http_other"
                elif too_large:
                    error_type = "too_large"
                elif parse_failed:
                    monitoring.counter_http_error(app_name, integration_name, "parse")
            except asyncio.CancelledError:
                monitoring.counter_http_error(app_name, integration_name, "cancelled")
                raise
            except (asyncio.TimeoutError, TimeoutError, aiohttp.ServerTimeoutError) as error:
                status, data, error_type = int(HTTPStatus.GATEWAY_TIMEOUT), None, "timeout"
                _log_attempt_error(user, method, url, integration_name, attempts, error)
            except aiohttp.ClientError as error:
                status, data, error_type = int(HTTPStatus.SERVICE_UNAVAILABLE), None, "connection"
                _log_attempt_error(user, method, url, integration_name, attempts, error)
            except Exception as error:
                status, data, error_type = int(HTTPStatus.INTERNAL_SERVER_ERROR), None, "unexpected"
                _log_attempt_error(user, method, url, integration_name, attempts, error)
            finally:
                # длительность фиксируем для всех попыток, включая упавшие
                monitoring.sampling_http_response_time(app_name, integration_name, time.monotonic() - started)

            if not error_type:
                monitoring.counter_req_out_success(app_name, integration_name)
                return HttpResponse(data=data, status=status, attempts=attempts)

            monitoring.counter_http_error(app_name, integration_name, error_type)
            last_error_type = error_type
            if error_type in ("unexpected", "too_large"):
                # повтор их не лечит, только сжигает дедлайн
                break
            if server_replied and status in policy.no_retry_statuses:
                # сетевые ошибки носят синтетические статусы - whitelist только для ответов
                break
            if policy.retry_statuses is not None:
                if server_replied and status not in policy.retry_statuses:
                    break
            elif server_replied and HTTPStatus.BAD_REQUEST <= status < HTTPStatus.INTERNAL_SERVER_ERROR and \
                    status not in RETRYABLE_4XX:
                break
            if not policy.error_retry_statuses or status in policy.error_retry_statuses:
                if policy.http_error_retries is not None and http_error_retries_used >= policy.http_error_retries:
                    break
                http_error_retries_used += 1
    except asyncio.CancelledError:
        monitoring.counter_req_out_error(app_name, integration_name)
        raise
    finally:
        if own_session:
            await session.close()

    monitoring.counter_req_out_error(app_name, integration_name)
    if status is None:
        status, last_error_type = int(HTTPStatus.GATEWAY_TIMEOUT), "deadline"
    return HttpResponse(data=data, status=status, attempts=attempts, error_type=last_error_type)


def _log_attempt_error(user, method, url, integration_name, attempt, error: Exception) -> None:
    log(
        "HTTP REQUEST ERROR: %(error)s",
        user=user,
        level="ERROR",
        params={
            log_const.KEY_NAME: "sent_http_request_error",
            "integration_name": integration_name,
            "method": method,
            "url": mask_url(url),
            "attempt": attempt,
            "error": _scrub_secrets(f"{type(error).__name__}: {error}"),
        },
    )
