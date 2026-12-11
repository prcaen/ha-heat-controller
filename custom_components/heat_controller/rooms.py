"""Room model of the heat controller.

A room is described by a config sub-entry (`SUBENTRY_ROOM`): name, room
temperature sensor, day target (or the room it follows), whether it may
request the boiler, whether the boiler thermostat lives in it, the
splits that heat it (power switches, climate entities, fans) and,
optionally, the compressor (`SUBENTRY_COMPRESSOR`) its splits are
connected to.

This module is voluntarily independent of Home Assistant: the room
configuration is built from duck-typed sub-entries so the decision logic
stays unit-testable. The hybrid regulation built on top of the rooms lives
in `rooms_logic`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import AbstractSet, Any, Mapping, Optional

from .const import (
    CONF_ROOM_CLIMATES,
    CONF_ROOM_COMPRESSOR,
    CONF_ROOM_FANS,
    CONF_ROOM_FAN_PRESET,
    CONF_ROOM_FOLLOW_ROOM,
    CONF_ROOM_NAME,
    CONF_ROOM_PREHEAT_WITH_SPLITS,
    CONF_ROOM_SWITCHES,
    CONF_ROOM_TARGET,
    CONF_ROOM_TARGET_COOL,
    CONF_ROOM_TEMP_SENSOR,
    CONF_ROOM_THERMOSTAT_ROOM,
    CONF_ROOM_WINDOW_SENSORS,
    ROOM_FAN_PRESET_INHERIT,
    SPLIT_FAN_PRESET_OPTIONS,
    SUBENTRY_COMPRESSOR,
    SUBENTRY_ROOM,
)


@dataclass(frozen=True)
class RoomConfig:
    """Static configuration of a room (from a config sub-entry)."""

    id: str
    name: str
    sensor: str
    target: Optional[float] = None
    cool_target: Optional[float] = None  # cooling target; None = global cool_setpoint
    follow_room: Optional[str] = None
    thermostat_room: bool = False
    switches: tuple[str, ...] = field(default_factory=tuple)
    climates: tuple[str, ...] = field(default_factory=tuple)
    fans: tuple[str, ...] = field(default_factory=tuple)
    fan_preset: str = ROOM_FAN_PRESET_INHERIT  # per-room override, "inherit" = global
    preheat_with_splits: bool = False  # the PAC (splits) may pre-heat this room
    window_sensors: tuple[str, ...] = field(default_factory=tuple)  # open = on
    # The compressor (outdoor unit) the room's splits are connected to: the
    # rooms sharing a compressor join a running cycle (see rooms_logic).
    compressor: Optional[str] = None

    @property
    def has_splits(self) -> bool:
        return bool(self.switches)

    def fan_preset_or(self, fallback: str) -> str:
        """The room's fan preset, or the global setting when inherited."""
        if self.fan_preset in SPLIT_FAN_PRESET_OPTIONS:
            return self.fan_preset
        return fallback

    @property
    def boiler_trigger(self) -> bool:
        """A room without splits has only the boiler to heat it: only
        those rooms may request it on mild days (the split rooms fall
        back to the boiler automatically after the fallback delay)."""
        return not self.has_splits


def _target(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _entities(value: Any) -> tuple[str, ...]:
    if not value:
        return ()
    if isinstance(value, str):
        return (value,)
    return tuple(str(item) for item in value)


def _fan_preset(value: Any) -> str:
    """Normalize the stored preset: unknown or missing values inherit."""
    preset = str(value) if value else ""
    if preset in SPLIT_FAN_PRESET_OPTIONS:
        return preset
    return ROOM_FAN_PRESET_INHERIT


def room_from_subentry(
    subentry: Any, compressors: Optional[AbstractSet[str]] = None
) -> Optional[RoomConfig]:
    """Build a room from a config sub-entry (None if malformed).

    `compressors` is the set of the configured compressor sub-entry ids:
    a stored compressor reference that no longer exists (deleted sub-entry)
    is dropped.
    """
    data: Mapping[str, Any] = getattr(subentry, "data", None) or {}
    sensor = str(data.get(CONF_ROOM_TEMP_SENSOR) or "")
    if not sensor:
        return None
    compressor = data.get(CONF_ROOM_COMPRESSOR)
    if compressor and compressors is not None and str(compressor) not in compressors:
        compressor = None
    return RoomConfig(
        id=str(getattr(subentry, "subentry_id", "")),
        name=str(data.get(CONF_ROOM_NAME) or getattr(subentry, "title", "") or ""),
        sensor=sensor,
        target=_target(data.get(CONF_ROOM_TARGET)),
        cool_target=_target(data.get(CONF_ROOM_TARGET_COOL)),
        follow_room=(str(data[CONF_ROOM_FOLLOW_ROOM]) if data.get(CONF_ROOM_FOLLOW_ROOM) else None),
        thermostat_room=bool(data.get(CONF_ROOM_THERMOSTAT_ROOM, False)),
        switches=_entities(data.get(CONF_ROOM_SWITCHES)),
        climates=_entities(data.get(CONF_ROOM_CLIMATES)),
        fans=_entities(data.get(CONF_ROOM_FANS)),
        fan_preset=_fan_preset(data.get(CONF_ROOM_FAN_PRESET)),
        preheat_with_splits=bool(data.get(CONF_ROOM_PREHEAT_WITH_SPLITS, False)),
        window_sensors=_entities(data.get(CONF_ROOM_WINDOW_SENSORS)),
        compressor=(str(compressor) if compressor else None),
    )


def rooms_from_subentries(subentries: Any) -> list[RoomConfig]:
    """All the room sub-entries of a config entry, in a stable order."""
    subs = subentries or {}
    compressor_ids = {
        str(subentry_id)
        for subentry_id, subentry in subs.items()
        if getattr(subentry, "subentry_type", None) == SUBENTRY_COMPRESSOR
    }
    rooms = []
    for subentry in subs.values():
        if getattr(subentry, "subentry_type", None) != SUBENTRY_ROOM:
            continue
        room = room_from_subentry(subentry, compressor_ids)
        if room is not None:
            rooms.append(room)
    return rooms


def rooms_signature(rooms: list[RoomConfig]) -> tuple:
    """Comparable snapshot of the room configuration (update listener)."""
    return tuple(
        (
            room.id,
            room.name,
            room.sensor,
            room.target,
            room.cool_target,
            room.follow_room,
            room.boiler_trigger,
            room.thermostat_room,
            room.switches,
            room.climates,
            room.fans,
            room.fan_preset,
            room.preheat_with_splits,
            room.window_sensors,
            room.compressor,
        )
        for room in rooms
    )
