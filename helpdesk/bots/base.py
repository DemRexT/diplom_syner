"""Структуры сообщений и кнопок бота."""
import json
from dataclasses import dataclass, field


@dataclass
class Button:
    label: str
    payload: dict
    color: str = "secondary"

    def payload_json(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, separators=(",", ":"))


@dataclass
class Reply:
    text: str
    keyboard: list[list[Button]] = field(default_factory=list)


def parse_payload(raw) -> dict:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (TypeError, ValueError):
        return {}
