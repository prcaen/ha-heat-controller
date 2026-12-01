"""Per-room button: block the splits of the room for 1 hour.

One `button.<room>_block_split_1h` entity per room with splits, to add on
the room's dashboard card. Pressing it prohibits the split heating of the
room for SPLIT_BLOCK_MINUTES: a running split is cut at once (like the
window cutoff) and the splits may run again once the block has expired
(the minimum run/stop time still applies on restart). The block survives
restarts (persisted) and is exposed as the `blocked_until` attribute.
"""

from __future__ import annotations

from typing import Optional

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .controller import HeatController
from .entity import HeatRoomEntity
from .rooms import RoomConfig
from .state import HeatState


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    shared: HeatState = data["shared"]
    controller: HeatController = data["controller"]
    for room in controller.rooms:
        if room.has_splits:
            async_add_entities(
                [HeatRoomBlockSplitButton(entry, shared, controller, room)],
                config_subentry_id=room.id,
            )


class HeatRoomBlockSplitButton(HeatRoomEntity, ButtonEntity):
    """Block the split heating of the room for 1 hour (one press = 1 h)."""

    _attr_icon = "mdi:heat-pump-off"

    def __init__(
        self,
        entry: ConfigEntry,
        shared: HeatState,
        controller: HeatController,
        room: RoomConfig,
    ) -> None:
        super().__init__(entry, shared, controller, room, "block_split_1h")

    @property
    def available(self) -> bool:
        return True

    @property
    def extra_state_attributes(self) -> dict[str, Optional[str]]:
        state = self.room_state
        until = state.block_until if state is not None else None
        return {"blocked_until": until.isoformat() if until else None}

    async def async_press(self) -> None:
        await self._controller.async_block_split(self._room.id)
