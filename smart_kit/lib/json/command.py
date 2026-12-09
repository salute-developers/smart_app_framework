from typing import Dict, List, Optional


def smart_app_data_json(body: dict) -> Optional[dict]:
    """
    Возвращает json объект для команды smart_app_data
    Args:
       body: тело smart_app_data

    Returns:
        {"command"``:`` {type``:``...}}
    """
    return {"command": {"type": "smart_app_data", "smart_app_data": body}} if body else None


def do_nothing_json() -> dict:
    """
    Возвращает json объект для команды smart_app_data

    Returns:
        {"command"``:`` {type``:`` "do_nothing"}}
    """
    return {"command": {"type": "do_nothing"}}


def smart_app_error_json(code: int, description: str) -> Optional[Dict[int, str]]:
    """
    Возвращает json объект для команды smart_app_error

    Args:
        code: Код ошибки
        description: Описание

    Returns:
        {"command"``:`` {type``:`` "smart_app_error", "smart_app_error"``:`` ...}}
    """
    return {"command": {"type": "smart_app_error", "smart_app_error": {"code": code, "description": description}}}


def close_app_json() -> dict:
    """
    Возвращает json объект для команды close_app

    Returns:
        {"command"``:`` {"type"``:`` "close_app"}}
    """
    return {"command": {"type": "close_app"}}


def request_permissions_json(permissions: List[str]) -> Optional[dict]:
    """
    Возвращает json объект для {"command": {"type": "request_permissions", "permissions":[...]}}
    Args:
       permissions: список пермишенов

    Returns:
        {"command": {"type": "request_permissions", "permissions":[...]}}
    """
    return {
        "command": {
            "type": "request_permissions",
            "permissions": permissions
        }
    } if permissions else None


def override_frontend_endpoint_json(url: str) -> Optional[dict]:
    """
    Возвращает json объект для {"app_info": {"frontendEndpoint": url}}
    Args:
       url: новый урл

    Returns:
        {"app_info": {"frontendEndpoint": url}}
    """
    return {"app_info": {"frontendEndpoint": url}} if url else None
