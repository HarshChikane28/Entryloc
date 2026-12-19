"""Request models shared by the API's routers."""
from __future__ import annotations

from pydantic import BaseModel, model_validator

from .auth import CURRENT_USER


class Signed(BaseModel):
    """A request a person signs (reviews, approvals, settings). The name recorded is always the signed-in user's,
    whatever the request says, so nobody can act under someone else's name."""

    @model_validator(mode="before")
    @classmethod
    def _signed_in_user(cls, data):
        user = CURRENT_USER.get()
        if user is not None and isinstance(data, dict):
            data = {**data, "reviewer": user.display_name}
        return data
