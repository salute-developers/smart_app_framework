from nlpf_statemachine.models import PronounceTextType


def ensure_speak(text: str) -> str:
    """Гарантирует наличие корневого тега <speak> у SSML-текста (идемпотентно)."""
    if text and not text.lstrip().startswith("<speak>"):
        return f"<speak>{text}</speak>"
    return text


def ensure_speak_payload(payload: dict) -> None:
    """Оборачивает pronounceText в <speak>, если ответ помечен как SSML, но тегов нет.

    Без корневого тега SmartSpeech падает с "XML parse error: Start tag expected".
    """
    if not payload:
        return
    pronounce_text = payload.get("pronounceText")
    if (
            payload.get("pronounceTextType") == PronounceTextType.SSML and
            isinstance(pronounce_text, str) and
            pronounce_text
    ):
        payload["pronounceText"] = ensure_speak(pronounce_text)
