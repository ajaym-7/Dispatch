import re
from html.parser import HTMLParser

from pydantic import BaseModel, ConfigDict, Field, field_validator


class InboundEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1, max_length=200)
    sender_email: str = Field(min_length=3, max_length=255)
    subject: str = Field(default="", max_length=200)
    body: str = Field(min_length=1, max_length=100_000)
    content_type: str = Field(default="text/plain")
    attachments: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("message_id")
    @classmethod
    def message_id_is_trimmed(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("message_id must not be blank")
        return normalized

    @field_validator("sender_email")
    @classmethod
    def sender_email_is_valid(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", normalized):
            raise ValueError("sender_email must be a valid email address")
        return normalized


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._blocked_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.casefold() in {"script", "style"}:
            self._blocked_depth += 1
        elif tag.casefold() in {"br", "p", "div", "li"} and not self._blocked_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() in {"script", "style"} and self._blocked_depth:
            self._blocked_depth -= 1
        elif tag.casefold() in {"p", "div", "li"} and not self._blocked_depth:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._blocked_depth:
            self.parts.append(data)


def _strip_markup(value: str) -> str:
    parser = _TextExtractor()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts)


_REPLY_MARKERS = re.compile(
    r"(?im)^(?:-{2,}\s*(?:original message|forwarded message)\s*-{2,}"
    r"|on .{1,200}wrote:|from:\s|begin forwarded message:).*$"
)
_EMAIL_ADDRESS = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
_PHONE_NUMBER = re.compile(r"(?<![\w-])\+?\d[\d(). -]{6,}\d(?![\w-])")


def _strip_quoted_text(value: str) -> str:
    result: list[str] = []
    for line in value.splitlines():
        if line.lstrip().startswith(">") or _REPLY_MARKERS.match(line.strip()):
            break
        if line.strip().casefold() in {
            "--",
            "sent from my phone",
            "sent from my iphone",
        }:
            break
        result.append(line)
    return "\n".join(result)


def normalize_email(email: InboundEmail) -> tuple[str, str]:
    subject = re.sub(r"\s+", " ", _strip_markup(email.subject)).strip()
    body = (
        _strip_markup(email.body)
        if "html" in email.content_type.casefold()
        else email.body
    )
    body = _strip_quoted_text(body)
    body = _EMAIL_ADDRESS.sub("[EMAIL]", body)
    body = _PHONE_NUMBER.sub("[PHONE]", body)
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if not body:
        raise ValueError("Email body is empty after normalization")
    return subject[:200], body[:20_000]
