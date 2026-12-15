from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class DeviceCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)


class DeviceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int = Field(gt=0)
    name: str
    key_prefix: str
    is_active: bool
    created_at: AwareDatetime
    revoked_at: AwareDatetime | None = None


class DeviceCreateResponse(DeviceResponse):
    """Returned once when a device is created; ``api_key`` is never retrievable again."""

    api_key: str
