"""What every entity of the integration shares: the last data stay on the card."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import SupplierCoordinator

FETCHED_ATTRIBUTE = "pobrano"


class KeptDataEntity[C: SupplierCoordinator[Any]](CoordinatorEntity[C]):
    """The data come once a day, so one call without an answer does not make them old:
    the last values stay until the supplier needs a new login of the person."""

    @property
    def available(self) -> bool:
        return self.coordinator.has_current_data

    def _with_fetched(self, attributes: dict[str, Any] | None) -> dict[str, Any]:
        """The attributes and when the data were downloaded."""

        data = self.coordinator.data
        fetched = data.fetched_at if data is not None else None
        return {**(attributes or {}), FETCHED_ATTRIBUTE: fetched.isoformat() if fetched else None}
