from typing import Dict, List, Optional


def smart_app_data_json(body: dict) -> Optional[dict]:
    return {"command": {"type": "smart_app_data", "smart_app_data": body}} if body else None


def do_nothing_json() -> dict:
    return {"command": {"type": "do_nothing"}}


def smart_app_error_json(code: int, description: str) -> Optional[Dict[int, str]]:
    return {"command": {"type": "smart_app_error", "smart_app_error": {"code": code, "description": description}}}


def close_app_json() -> dict:
    return {"command": {"type": "close_app"}}


def request_permissions_json(permissions: List[str]) -> Optional[dict]:
    return {
        "command": {
            "type": "request_permissions",
            "permissions": permissions
        }
    } if permissions else None


def override_frontend_endpoint_json(url: str) -> Optional[dict]:
    return {"app_info": {"frontendEndpoint": url}} if url else None
