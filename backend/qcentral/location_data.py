"""Validate approximate agent data without ever changing confirmed assignments."""
import ipaddress
import time
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class LocationSuggestion(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source: Literal["public_ip"]
    ip: str = Field(max_length=45)
    city: str = Field(default="", max_length=255)
    region: str = Field(default="", max_length=255)
    country: str = Field(default="", max_length=255)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    observed_at: int = Field(gt=0)

    @field_validator("ip")
    @classmethod
    def public_address(cls, value):
        if not ipaddress.ip_address(value).is_global:
            raise ValueError("A public IP is required")
        return value


def clean_suggestion(value):
    if not isinstance(value, dict):
        return None
    try:
        row = LocationSuggestion.model_validate(value)
        # Expired data and future timestamps cannot masquerade as current position.
        if not -300 <= time.time() - row.observed_at <= 48 * 3600:
            return None
        return row.model_dump()
    except (ValueError, TypeError):
        return None
