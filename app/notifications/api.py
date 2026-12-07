from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from notifications.dispatcher import Dispatcher
from notifications.models import (
    CreatedResponse,
    CreateNotificationRequest,
    Notification,
    StatusResponse,
)
from notifications.repository import NotificationRepository
from notifications.state import TERMINAL

NOT_FOUND = "notification not found"

router = APIRouter(prefix="/v1/requests")


def get_repo(request: Request) -> NotificationRepository:
    repo: NotificationRepository = request.app.state.repo
    return repo


def get_dispatcher(request: Request) -> Dispatcher:
    dispatcher: Dispatcher = request.app.state.dispatcher
    return dispatcher


RepoDep = Annotated[NotificationRepository, Depends(get_repo)]
DispatcherDep = Annotated[Dispatcher, Depends(get_dispatcher)]


@router.post("", status_code=201)
async def create_request(body: CreateNotificationRequest, repo: RepoDep) -> CreatedResponse:
    n = Notification.new(body.to, body.message, body.type)
    await repo.add(n)
    return CreatedResponse(id=n.id)


@router.post("/{id}/process")
async def process_request(id: str, response: Response, dispatcher: DispatcherDep) -> StatusResponse:
    n = await dispatcher.request_processing(id)
    if n is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    response.status_code = 200 if n.status in TERMINAL else 202
    return StatusResponse(id=n.id, status=n.status)


@router.get("/{id}")
async def get_request(id: str, repo: RepoDep) -> StatusResponse:
    n = await repo.get(id)
    if n is None:
        raise HTTPException(status_code=404, detail=NOT_FOUND)
    return StatusResponse(id=n.id, status=n.status)
