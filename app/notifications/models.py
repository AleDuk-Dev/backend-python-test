from dataclasses import dataclass
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field

NotificationType = Literal["email", "sms", "push"]


class Status(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    SENT = "sent"
    FAILED = "failed"


@dataclass
class Notification:
    id: str
    to: str
    message: str
    type: NotificationType
    status: Status = Status.QUEUED
    attempts: int = 0
    enqueued: bool = False
    provider_id: str | None = None
    last_error: str | None = None

    @classmethod
    def new(cls, to: str, message: str, type: NotificationType) -> "Notification":
        return cls(id=uuid4().hex, to=to, message=message, type=type)


class CreateNotificationRequest(BaseModel):
    to: str = Field(min_length=1)
    message: str = Field(min_length=1)
    type: NotificationType


class CreatedResponse(BaseModel):
    id: str


class StatusResponse(BaseModel):
    id: str
    status: Status
