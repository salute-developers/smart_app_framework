from typing import Optional


def card_json(body: dict) -> Optional[dict]:
    """
    Возвращает json объект для {"card": body}
    Args:
       body: тело карточки

    Returns:
        {"card"``:`` body}
    """
    return {"card": body} if body else None


def bubble_json(text: str) -> Optional[dict]:
    """
    Возвращает json объект для {"bubble": {"text": ...}}
    Args:
       text: текст ответа

    Returns:
        {"bubble"``:`` {"text"``:`` ...}}
    """
    if not text:
        return None
    if text.endswith('</speak>'):
        text = text.replace('<speak>', '').replace('</speak>', '').replace("'", "").removesuffix('.')
    text = text.replace("'", "")
    return {"bubble": {"text": text}} if text else None


def server_action_json(system_name: str, action_id: str, parameters: dict = None) -> Optional[dict]:
    """
    Возвращает json объект для server_action {"app_info": {"systemName": str}, "action_id": str, "parameters": dict }

    Args:
       system_name: system_name навыка из аппдира
       action_id: action_id
       parameters: параметры server_action
    Returns:
        {"app_info"``:`` {"systemName": system_name}, "action_id"``:`` action_id, "parameters"``:`` parameters }
    """
    if not system_name or not action_id:
        return None
    server_action = {
        "app_info": {
            "systemName": system_name
        },
        "action_id": action_id
    }
    if parameters:
        server_action["parameters"] = parameters
    return server_action
