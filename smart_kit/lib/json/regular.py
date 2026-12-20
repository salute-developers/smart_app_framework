from typing import Optional


def card_json(body: dict) -> Optional[dict]:
    return {"card": body} if body else None


def bubble_json(text: str) -> Optional[dict]:
    if not text:
        return None
    if text.endswith('</speak>'):
        text = text.replace('<speak>', '').replace('</speak>', '').replace("'", "").removesuffix('.')
    text = text.replace("'", "")
    return {"bubble": {"text": text}} if text else None


def server_action_json(system_name: str, action_id: str, parameters: dict = None) -> Optional[dict]:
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
