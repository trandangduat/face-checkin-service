from typing import Annotated

from fastapi import APIRouter, Path, status

from app.api.deps import (
    AdminUserDependency,
    DeviceServiceDependency,
    get_device_service,  # noqa: F401 - re-exported for test overrides
)
from app.schemas.device import DeviceCreateRequest, DeviceCreateResponse, DeviceResponse

router = APIRouter(prefix="/devices", tags=["devices"])


@router.post("", response_model=DeviceCreateResponse, status_code=status.HTTP_201_CREATED)
def create_device(
    request: DeviceCreateRequest,
    service: DeviceServiceDependency,
    admin: AdminUserDependency,
) -> DeviceCreateResponse:
    device, raw_key = service.create_device(admin, name=request.name)
    base = DeviceResponse.model_validate(device)
    return DeviceCreateResponse(**base.model_dump(), api_key=raw_key)


@router.get("", response_model=list[DeviceResponse])
def list_devices(
    service: DeviceServiceDependency,
    admin: AdminUserDependency,
) -> list[DeviceResponse]:
    devices = service.list_devices(admin)
    return [DeviceResponse.model_validate(device) for device in devices]


@router.post("/{device_id}/revoke", response_model=DeviceResponse)
def revoke_device(
    device_id: Annotated[int, Path(gt=0)],
    service: DeviceServiceDependency,
    admin: AdminUserDependency,
) -> DeviceResponse:
    device = service.revoke_device(admin, device_id)
    return DeviceResponse.model_validate(device)
