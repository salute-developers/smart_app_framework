import asyncio
import sys
from functools import wraps


def _report_on_error_failure(obj, on_error_obj_method_name):
    # При new_logs_enabled (пользователь обрабатываемого сообщения известен) — в лог с message_id и traceback,
    # иначе как раньше — в stdout.
    from core.logging.logger_utils import current_log_user, log
    if current_log_user.get() is None:
        print(sys.exc_info())
        return
    log("exc_handler: %(handler)s failed while handling an error in %(class_name)s",
        params={"handler": on_error_obj_method_name, "class_name": obj.__class__.__name__},
        level="ERROR", exc_info=True)


def exc_handler(on_error_obj_method_name=None, handled_exceptions=None):
    handled_exceptions = tuple(handled_exceptions) if handled_exceptions else (Exception,)

    def exc_handler_decorator(funct):
        if asyncio.iscoroutinefunction(funct):
            @wraps(funct)
            async def _wrapper(obj, *args, **kwarg):
                result = None
                try:
                    result = await funct(obj, *args, **kwarg)
                except handled_exceptions:
                    try:
                        on_error = (
                            getattr(obj, on_error_obj_method_name)
                            if on_error_obj_method_name else (lambda *x, **y: None)
                        )
                        result = (
                            on_error(*args, **kwarg)
                            if not asyncio.iscoroutinefunction(on_error)
                            else await on_error(*args, **kwarg)
                        )
                    except Exception:
                        _report_on_error_failure(obj, on_error_obj_method_name)
                return result

            return _wrapper
        else:
            @wraps(funct)
            def _wrapper(obj, *args, **kwarg):
                result = None
                try:
                    result = funct(obj, *args, **kwarg)
                except handled_exceptions:
                    try:
                        on_error = (
                            getattr(obj, on_error_obj_method_name)
                            if on_error_obj_method_name else (lambda *x, **y: None)
                        )
                        result = on_error(*args, **kwarg)
                    except Exception:
                        _report_on_error_failure(obj, on_error_obj_method_name)
                return result

            return _wrapper

    return exc_handler_decorator
