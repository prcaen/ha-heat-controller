"""Climate Controller: reads state, decides, applies.

Multi-room hybrid regulation: the splits heat the rooms on mild days,
the boiler rests at the idle setpoint and answers the demands of the
trigger rooms; cold days, nights and absences switch to the boiler
following the thermostat room's target. In the cooling season (hot
outside, latched on the outdoor temperature) the splits cool the rooms
and the boiler rests all summer.

One pass per minute and on every watched sensor change: the decisions
are idempotent and protected by hysteresis.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping, Optional

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.components import logbook
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_ACCESSORY_FANS,
    CONF_AWAY_PAC_MAX_HOURS,
    CONF_AWAY_SETPOINT,
    CONF_BOILER_CLIMATE,
    CONF_CONSUMPTION_SENSOR,
    CONF_COOL_SETPOINT,
    CONF_DAY_END_WEEK,
    CONF_DAY_END_WEEKEND,
    CONF_DAY_START,
    CONF_DAY_START_WEEK,
    CONF_DAY_START_WEEKEND,
    CONF_FALLBACK_MINUTES,
    CONF_FROST_SETPOINT,
    CONF_HYSTERESIS,
    CONF_IDLE_SETPOINT,
    CONF_NIGHT_SETPOINT,
    CONF_NIGHT_START,
    CONF_OUTDOOR_TEMP_SENSOR,
    CONF_OUTDOOR_COOL_THRESHOLD,
    CONF_OUTDOOR_THRESHOLD,
    CONF_PRODUCTION_SENSOR,
    CONF_PRODUCTION_THRESHOLD,
    CONF_RETURN_TIME,
    CONF_SOLAR_BONUS,
    CONF_SPLIT_FAN_PRESET,
    CONF_SPLIT_OFFSET,
    CONF_SURPLUS_THRESHOLD,
    CONF_FALLBACK_MINUTES,
    CONF_MIN_CYCLE_MINUTES,
    CONF_INITIAL_PREHEAT_MINUTES,
    CONF_MANUAL_OVERRIDE_MINUTES,
    CONF_MAX_PREHEAT_MINUTES,
    CONF_WEATHER_ENTITY,
    CONF_NOTIFY_SERVICE,
    CONF_NOTIFY_TARGET,
    CONF_NOTIFICATIONS_ENABLED,
    DAY_END_WEEKEND_FALLBACK,
    DAY_END_WEEK_FALLBACK,
    DAY_START_WEEKEND_FALLBACK,
    DAY_START_WEEK_FALLBACK,
    DOMAIN,
    SETTING_DEFAULTS,
    HVAC_MODE_DELAY_SECONDS,
    SPLIT_BLOCK_MINUTES,
    POLL_INTERVAL_SECONDS,
    SERVICE_TIMEOUT_SECONDS,
    STARTUP_DELAY_SECONDS,
    SWITCH_WAIT_TIMEOUT_SECONDS,
)
from .logic import (
    Decision,
    Settings,
    next_time_of_day,
    parse_time,
    target_temperature,
)
from .rooms import RoomConfig, rooms_from_subentries, rooms_signature
from .rooms_logic import (
    ClimateCommand,
    HouseDecision,
    HouseInputs,
    RoomDecision,
    RoomState,
    compute_house,
    detect_manual,
    detect_manual_climate,
    next_cool_mode,
    next_solar_bonus,
    resolve_target,
    set_manual_override,
    update_fallback,
    update_learning,
    update_room_states,
)
from .state import HeatState

_LOGGER = logging.getLogger(__name__)

HVAC_HEAT = "heat"
HVAC_COOL = "cool"
HVAC_OFF = "off"

STORAGE_VERSION = 1  # learned heating rates
FORECAST_CACHE_MINUTES = 30

NOTIFICATION_TITLE = "Heat Controller"
NOTIFICATIONS: dict[str, dict[str, str]] = {
    "en": {
        "away_start": "Away mode enabled. Planned return: {when}.",
        "away_start_open": "Away mode enabled (no return planned).",
        "away_end": "Away mode ended. Back to the normal schedule.",
        "fallback": "The splits in {room} are not reaching the target: "
        "the boiler takes over.",
        "unresponsive": "The splits in {room} are not responding.",
        "manual_override": "The splits in {room} were changed by hand: the "
        "room is left alone for {minutes} min.",
        "surplus": "Solar surplus in use ({surplus} W): the split rooms are "
        "heated above their target (+{bonus} °C).",
        "window_open": "A window is open in {room}: its splits are stopped "
        "until it is closed.",
        "split_blocked": "Split heating is blocked in {room} for 1 hour "
        "(until {when}).",
        "heating_start": "Heating started in {rooms} — source: {source}, "
        "target {target} °C (outdoor {outdoor} °C).",
        "heating_stop": "Heating stopped in {rooms}.",
        "cooling_start": "Cooling started in {rooms} — target {target} °C "
        "(outdoor {outdoor} °C).",
        "cooling_stop": "Cooling stopped in {rooms}.",
        "source_heat_pump": "heat pump (splits)",
        "source_boiler": "boiler",
    },
    "fr": {
        "away_start": "Mode absence activé. Retour prévu : {when}.",
        "away_start_open": "Mode absence activé (aucun retour prévu).",
        "away_end": "Mode absence terminé. Retour au planning normal.",
        "fallback": "Les splits de {room} n'atteignent pas la cible : "
        "la chaudière prend le relais.",
        "unresponsive": "Le split de {room} ne répond pas.",
        "manual_override": "Les splits de {room} ont été modifiés à la main : "
        "la pièce est laissée tranquille pendant {minutes} min.",
        "surplus": "Surplus solaire utilisé ({surplus} W) : les pièces avec "
        "splits sont chauffées au-dessus de leur consigne (+{bonus} °C).",
        "window_open": "Une fenêtre est ouverte dans {room} : ses splits sont "
        "arrêtés jusqu'à sa fermeture.",
        "split_blocked": "Chauffage par le split interdit dans {room} pendant "
        "1 h (jusqu'à {when}).",
        "heating_start": "Chauffage enclenché dans {rooms} — source : {source}, "
        "consigne {target} °C (extérieur {outdoor} °C).",
        "heating_stop": "Chauffage arrêté dans {rooms}.",
        "cooling_start": "Climatisation enclenchée dans {rooms} — consigne "
        "{target} °C (extérieur {outdoor} °C).",
        "cooling_stop": "Climatisation arrêtée dans {rooms}.",
        "source_heat_pump": "pompe à chaleur (splits)",
        "source_boiler": "chaudière",
    },
}


def _as_float(state: Optional[State], default: Optional[float] = None) -> Optional[float]:
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return default
    try:
        return float(state.state)
    except (TypeError, ValueError):
        return default


def settings_from_config(config: Mapping[str, Any]) -> Settings:
    """Build the settings from the entry configuration."""

    def number(key: str) -> float:
        try:
            return float(config.get(key, SETTING_DEFAULTS[key]))
        except (TypeError, ValueError):
            return float(SETTING_DEFAULTS[key])

    def moment(key: str) -> timedelta:
        # `parse_time` returns timedelta(0) for "00:00:00": falsy but valid,
        # so only an actual parse failure falls back to the default.
        parsed = parse_time(config.get(key, SETTING_DEFAULTS[key]))
        return parsed if parsed is not None else parse_time(SETTING_DEFAULTS[key])

    def day_moment(key: str, fallbacks: tuple[str, ...]) -> timedelta:
        # Week/weekend schedule key. Older entries carry the per-weekday
        # keys of the intermediate schedule (most recent, tried first) or
        # the legacy single day_start/night_start pair; an explicit but
        # invalid value falls back to the default, like `moment`.
        if key in config:
            parsed = parse_time(config[key])
        else:
            parsed = None
            for fallback in fallbacks:
                if fallback in config:
                    parsed = parse_time(config[fallback])
                    if parsed is not None:
                        break
        if parsed is not None:
            return parsed
        return parse_time(SETTING_DEFAULTS[key])

    return Settings(
        outdoor_threshold=number(CONF_OUTDOOR_THRESHOLD),
        outdoor_cool_threshold=number(CONF_OUTDOOR_COOL_THRESHOLD),
        cool_setpoint=number(CONF_COOL_SETPOINT),
        night_setpoint=number(CONF_NIGHT_SETPOINT),
        away_setpoint=number(CONF_AWAY_SETPOINT),
        away_pac_max_hours=number(CONF_AWAY_PAC_MAX_HOURS),
        idle_setpoint=number(CONF_IDLE_SETPOINT),
        frost_setpoint=number(CONF_FROST_SETPOINT),
        hysteresis=number(CONF_HYSTERESIS),
        production_threshold=number(CONF_PRODUCTION_THRESHOLD),
        day_start_week=day_moment(
            CONF_DAY_START_WEEK, (DAY_START_WEEK_FALLBACK, CONF_DAY_START)
        ),
        day_end_week=day_moment(
            CONF_DAY_END_WEEK, (DAY_END_WEEK_FALLBACK, CONF_NIGHT_START)
        ),
        day_start_weekend=day_moment(
            CONF_DAY_START_WEEKEND, (DAY_START_WEEKEND_FALLBACK, CONF_DAY_START)
        ),
        day_end_weekend=day_moment(
            CONF_DAY_END_WEEKEND, (DAY_END_WEEKEND_FALLBACK, CONF_NIGHT_START)
        ),
        return_time=moment(CONF_RETURN_TIME),
        split_offset=number(CONF_SPLIT_OFFSET),
        solar_bonus=number(CONF_SOLAR_BONUS),
        surplus_threshold=number(CONF_SURPLUS_THRESHOLD),
        fallback_minutes=number(CONF_FALLBACK_MINUTES),
        min_cycle_minutes=number(CONF_MIN_CYCLE_MINUTES),
        initial_preheat_minutes=number(CONF_INITIAL_PREHEAT_MINUTES),
        max_preheat_minutes=number(CONF_MAX_PREHEAT_MINUTES),
        manual_override_minutes=number(CONF_MANUAL_OVERRIDE_MINUTES),
        split_fan_preset=str(config.get(CONF_SPLIT_FAN_PRESET, SETTING_DEFAULTS[CONF_SPLIT_FAN_PRESET])),
        notifications_enabled=bool(
            config.get(
                CONF_NOTIFICATIONS_ENABLED, SETTING_DEFAULTS[CONF_NOTIFICATIONS_ENABLED]
            )
        ),
    )


class HeatController:
    """Drive the climate units, the fans and the heat source."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        config: Mapping[str, Any],
        shared: HeatState,
    ) -> None:
        self.hass = hass
        self.entry_id = entry.entry_id
        self.shared = shared
        self.config: dict[str, Any] = dict(config)
        self.settings = settings_from_config(self.config)

        self.outdoor_sensor: str = config.get(CONF_OUTDOOR_TEMP_SENSOR, "")
        self.production_sensor: str = config.get(CONF_PRODUCTION_SENSOR, "")
        self.consumption_sensor: str = config.get(CONF_CONSUMPTION_SENSOR, "")

        self.boiler_climate: str = config.get(CONF_BOILER_CLIMATE, "")
        self.accessory_fans: list[str] = list(config.get(CONF_ACCESSORY_FANS, []))

        # Rooms (config sub-entries): the hybrid multi-room regulation.
        self.rooms: list[RoomConfig] = rooms_from_subentries(
            getattr(entry, "subentries", None)
        )
        self.rooms_signature: tuple = rooms_signature(self.rooms)
        self.room_states: dict[str, RoomState] = {
            room.id: RoomState(room) for room in self.rooms
        }
        self._trigger_demand = False  # latched trigger demand (trigger rooms)
        self._demand = False  # latched global boiler demand (trigger + fallback)
        self._demand_changed_at: Optional[datetime] = None  # for the min-on/min-off
        self._solar_bonus = False  # latched soft overheating state
        self._cool_mode = False  # latched cooling season (hot outside)
        # The decisions and the virtual thermostat follow the thermostat
        # room (the first room by default).
        thermostat_room = next(
            (r for r in self.rooms if r.thermostat_room), self.rooms[0] if self.rooms else None
        )
        self.thermostat_room_id: Optional[str] = (
            thermostat_room.id if thermostat_room else None
        )
        self.indoor_sensor: str = thermostat_room.sensor if thermostat_room else ""

        self._lock = asyncio.Lock()
        self._cancel: list[Callable] = []
        self._first_run = True
        self._update_pending = False  # an event arrived during a pass
        self._background_tasks: set[asyncio.Task] = set()  # push notifications
        self._away_last = shared.away_mode  # no away notification on startup
        self._heating_last: Optional[bool] = None  # no heating notification on startup
        self._heating_rooms: list[str] = []  # rooms of the last heating pass (stop notification)
        self._cooling_last: Optional[bool] = None  # no cooling notification on startup
        self._cooling_rooms: list[str] = []  # rooms of the last cooling pass
        # Learned heating rates: persisted store + forecast cache.
        self._store = None  # created in async_start (needs a real hass)
        self._forecast_temp: Optional[float] = None
        self._forecast_time: Optional[datetime] = None

    # --- Lifecycle -----------------------------------------------------------

    async def async_start(self) -> None:
        """Start listening and heartbeat, then first pass."""
        self._store = Store(self.hass, STORAGE_VERSION, f"{DOMAIN}.{self.entry_id}")
        await self._load_room_state()
        watched = [
            entity
            for entity in (
                self.outdoor_sensor,
                self.production_sensor,
                self.consumption_sensor,
            )
            if entity
        ]
        watched.extend(room.sensor for room in self.rooms if room.sensor)
        for room in self.rooms:
            watched.extend(sensor for sensor in room.window_sensors if sensor)
        self._cancel.append(
            async_track_state_change_event(self.hass, watched, self._on_state_change)
        )
        self._cancel.append(
            async_track_time_interval(
                self.hass,
                self._on_heartbeat,
                timedelta(seconds=POLL_INTERVAL_SECONDS),
            )
        )
        self._cancel.append(
            async_call_later(
                self.hass,
                STARTUP_DELAY_SECONDS,
                self._on_first_run,
            )
        )

    async def async_stop(self) -> None:
        for cancel in self._cancel:
            cancel()
        self._cancel.clear()

    @callback
    def update_config(self, config: Mapping[str, Any]) -> None:
        """Apply new settings live, without reloading the entry."""
        self.config = dict(config)
        self.settings = settings_from_config(self.config)
        self.request_update()

    @callback
    def request_update(self) -> None:
        """Request a control pass (user action, setting change)."""
        self.hass.async_create_task(self.async_update())

    async def async_block_split(self, room_id: str) -> None:
        """Block the splits of a room for SPLIT_BLOCK_MINUTES (the per-room
        button): the block is persisted and a control pass is requested,
        which cuts a running split at once."""
        state = self.room_states.get(room_id)
        if state is None:
            return
        until = dt_util.now() + timedelta(minutes=SPLIT_BLOCK_MINUTES)
        state.block_until = until
        self._save_room_state()
        await self._notify(
            "split_blocked",
            room=state.config.name,
            when=dt_util.as_local(until).strftime("%H:%M"),
        )
        self.request_update()

    @callback
    def _on_state_change(self, event: Event) -> None:
        if (new_state := event.data.get("new_state")) is None:
            return
        old_state = event.data.get("old_state")
        if old_state is not None and old_state.state == new_state.state:
            return
        self.hass.async_create_task(self.async_update())

    @callback
    def _on_heartbeat(self, now) -> None:
        self.hass.async_create_task(self.async_update())

    @callback
    def _on_first_run(self, now) -> None:
        self.hass.async_create_task(self.async_update())

    # --- Decision ------------------------------------------------------------

    async def async_update(self) -> None:
        """Full pass: decision then application (serialized).

        An event arriving during a pass is not dropped: it schedules one
        more pass right after the current one, so a window opening is
        handled at the end of the current pass at the latest instead of
        waiting for the next heartbeat.
        """
        if self._lock.locked():
            self._update_pending = True
            return
        async with self._lock:
            try:
                await self._update_locked()
                while self._update_pending:
                    self._update_pending = False
                    await self._update_locked()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Error during the control pass")
            finally:
                self._first_run = False

    def thermostat_room(self) -> Optional[RoomConfig]:
        """The room the boiler thermostat lives in."""
        return next((r for r in self.rooms if r.id == self.thermostat_room_id), None)

    def thermostat_room_target(self) -> float:
        """Day target of the thermostat room (for the thermostat card)."""
        room = self.thermostat_room()
        if room is None:
            return self.settings.night_setpoint
        target = resolve_target(self.rooms, room)
        return target if target is not None else self.settings.night_setpoint

    def _away_end(self) -> Optional[datetime]:
        """Effective end of the absence: the planned return, or the next
        occurrence of the daily return time as a fallback (tomorrow if it
        has already passed today)."""
        now = dt_util.now()
        if self.shared.away_until is not None:
            return self.shared.away_until
        if self.shared.away_mode:
            return next_time_of_day(now, self.settings.return_time)
        return None

    async def _update_locked(self) -> None:
        shared = self.shared
        if not shared.active:
            # Control disabled: no decision is valid any more.
            if shared.decision is not None:
                shared.set_decision(None)
            if shared.house is not None:
                shared.set_house(None)
            self._heating_last = None
            return

        # Away mode start/end notifications (whatever triggered them).
        if shared.away_mode != self._away_last:
            if shared.away_mode:
                # The effective end is always known in away mode (planned
                # return, else the next daily return time): the notification
                # always announces when the absence ends.
                away_end = self._away_end()
                if away_end is not None:
                    when = dt_util.as_local(away_end).strftime("%d/%m %H:%M")
                    await self._notify("away_start", when=when)
                else:
                    await self._notify("away_start_open")
            else:
                await self._notify("away_end")
            self._away_last = shared.away_mode

        # Return time exceeded: end of away mode (as in the YAML).
        away_end = self._away_end()
        return_passed = shared.away_mode and away_end is not None and dt_util.now() >= away_end
        if return_passed:
            shared.set_away_mode(False)
            shared.set_away_until(None)

        if not self.rooms:
            _LOGGER.warning(
                "No room is configured on this entry: nothing is controlled. "
                "Add rooms on the integration page."
            )
            if shared.decision is not None:
                shared.set_decision(None)
            if shared.house is not None:
                shared.set_house(None)
            self._heating_last = None
            return

        await self._update_rooms(return_passed)

    # --- Application ---------------------------------------------------------

    async def _call(self, domain: str, service: str, entity_id: str, **data: Any) -> None:
        payload = {ATTR_ENTITY_ID: entity_id, **data}
        try:
            await asyncio.wait_for(
                self.hass.services.async_call(domain, service, payload, blocking=True),
                SERVICE_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            _LOGGER.warning("Timeout of service %s.%s on %s", domain, service, entity_id)
        except Exception:  # noqa: BLE001 - missing service or entity
            _LOGGER.warning(
                "Failure of service %s.%s on %s", domain, service, entity_id, exc_info=True
            )

    def _is_on(self, entity_id: Optional[str]) -> bool:
        if not entity_id:
            return False
        return self.hass.states.is_state(entity_id, STATE_ON)

    @staticmethod
    def _valid(state: Optional[State]) -> bool:
        return state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)

    async def _wait_switch_on(self, entity_id: str, timeout: int) -> bool:
        """Wait for the power switch to turn on, like the YAML wait_template."""
        waited = 0.0
        while waited < timeout:
            if self._is_on(entity_id):
                return True
            await asyncio.sleep(1)
            waited += 1
        return self._is_on(entity_id)

    async def _power_on(self, switch: str, clim: str) -> bool:
        """Power a heat pump unit on, before any climate command."""
        if self._is_on(switch):
            return True
        if self.hass.states.get(switch) is None:
            _LOGGER.warning(
                "Power switch %s does not exist in this instance; "
                "check the integration configuration. %s is not driven",
                switch,
                clim,
            )
            return False
        await self._call("switch", "turn_on", switch)
        if not await self._wait_switch_on(switch, SWITCH_WAIT_TIMEOUT_SECONDS):
            _LOGGER.warning(
                "Power switch %s did not confirm ON within %s s; "
                "%s is not driven. Verify the switch is the unit's real "
                "power relay and that it responds to switch.turn_on",
                switch,
                SWITCH_WAIT_TIMEOUT_SECONDS,
                clim,
            )
            return False
        return True

    async def _power_off(self, switch: str) -> None:
        """Power a heat pump unit off (its climate mode is never touched)."""
        if self._is_on(switch):
            await self._call("switch", "turn_off", switch)

    async def _enforce_accessory_fans(self, on: bool) -> None:
        """Re-align the accessory fans with the active source."""
        for fan in self.accessory_fans:
            if on and not self._is_on(fan):
                await self._call("fan", "turn_on", fan)
            elif not on and self._is_on(fan):
                await self._call("fan", "turn_off", fan)

    def _clamped_setpoint(self, clim: str, setpoint: float) -> Optional[float]:
        """The setpoint clamped to the climate's own bounds, None if unavailable."""
        state = self.hass.states.get(clim)
        if not self._valid(state):
            return None
        attributes = state.attributes if state else {}  # type: ignore[union-attr]
        return target_temperature(
            setpoint,
            step=float(attributes.get("target_temp_step") or 0.5),
            minimum=float(attributes.get("min_temp") or 5.0),
            maximum=float(attributes.get("max_temp") or 30.0),
        )

    async def _push_setpoint(
        self, clim: str, setpoint: float
    ) -> tuple[Optional[float], bool]:
        """Set a climate's temperature, clamped to its own bounds.

        Returns (clamped target, whether a command was sent): the caller
        records the command to tell a later change apart from a manual one.
        """
        target = self._clamped_setpoint(clim, setpoint)
        if target is None:
            return None, False
        state = self.hass.states.get(clim)
        current = self._current_temperature(state.attributes if state else {})
        if current != target:
            await self._call("climate", "set_temperature", clim, temperature=target)
            return target, True
        return target, False

    @staticmethod
    def _current_temperature(attributes: Mapping[str, Any]) -> float:
        try:
            return float(attributes.get("temperature") or 0)
        except (TypeError, ValueError):
            return 0.0

    # --- Hybrid multi-room regulation ----------------------------------------

    async def _update_rooms(self, return_passed: bool) -> None:
        """One hybrid pass: rooms first, then the boiler."""
        shared = self.shared
        # Observe the rooms: temperatures and actual switch states.
        for room in self.rooms:
            state = self.room_states.setdefault(room.id, RoomState(room))
            state.temp = _as_float(self.hass.states.get(room.sensor))
            actual_on = any(self._is_on(switch) for switch in room.switches)
            if state.splits_on != actual_on:
                state.last_change = dt_util.now()  # for the minimum run/stop time
            state.splits_on = actual_on
            state.base_target = resolve_target(self.rooms, room)
            # Window sensors: any "on" means open; an unavailable or
            # unknown sensor counts as closed (the splits may run).
            window_open = any(
                self.hass.states.is_state(sensor, STATE_ON)
                for sensor in room.window_sensors
            )
            state.window_open = window_open
            if window_open and actual_on and not state.window_notified:
                # A running split is cut because of an open window.
                state.window_notified = True
                await self._notify("window_open", room=room.name)
            if not window_open:
                state.window_notified = False
            # A split changed by someone else (power switch, climate
            # setpoint or hvac mode): leave the room alone for
            # `manual_override_minutes`. A command never followed is
            # reported once as unresponsive.
            now = dt_util.now()
            event = detect_manual(state, state.splits_on, now)
            if event is None:
                # Watch the climate entities against the last pushed
                # command, like the switches above.
                for clim in room.climates:
                    climate_state = self.hass.states.get(clim)
                    if not self._valid(climate_state):
                        continue
                    cmd = state.clim_cmd.get(clim)
                    if cmd is None:
                        continue
                    raw_temp = climate_state.attributes.get("temperature")
                    try:
                        actual_temp = (
                            float(raw_temp) if raw_temp is not None else None
                        )
                    except (TypeError, ValueError):
                        actual_temp = None
                    event = detect_manual_climate(
                        cmd, climate_state.state, actual_temp, now
                    )
                    if event == "manual":
                        set_manual_override(state, now)
                    if event is not None:
                        break
            if event == "manual":
                minutes = int(self.settings.manual_override_minutes)
                _LOGGER.info(
                    "The splits of room %s were changed manually; the room "
                    "is left alone for %d min",
                    room.name,
                    minutes,
                )
                await self._notify(
                    "manual_override", room=room.name, minutes=minutes
                )
            elif event == "unresponsive":
                _LOGGER.warning(
                    "The splits of room %s are not following the commands",
                    room.name,
                )
                await self._notify("unresponsive", room=room.name)
        # Soft overheating: latched on the solar surplus (or, without a
        # consumption sensor, on the existing production threshold).
        production = _as_float(self.hass.states.get(self.production_sensor))
        consumption = (
            _as_float(self.hass.states.get(self.consumption_sensor))
            if self.consumption_sensor
            else None
        )
        previous_bonus = self._solar_bonus
        self._solar_bonus = next_solar_bonus(
            self.settings,
            production,
            consumption,
            self._solar_bonus,
            has_consumption_sensor=bool(self.consumption_sensor),
        )
        if self._solar_bonus and not previous_bonus:
            # The surplus starts being used: notify once, on the rising edge.
            surplus = (
                production - consumption
                if production is not None and consumption is not None
                else production
            )
            await self._notify(
                "surplus",
                surplus=f"{round(surplus):+d}" if surplus is not None else "0",
                bonus=self.settings.solar_bonus,
            )
        away_end = self._away_end()
        outdoor_temp = _as_float(self.hass.states.get(self.outdoor_sensor))
        # Cooling season: latched on the outdoor temperature (hot outside),
        # with hysteresis so a borderline day does not flip every minute.
        self._cool_mode = next_cool_mode(self.settings, outdoor_temp, self._cool_mode)
        house = compute_house(
            self.settings,
            HouseInputs(
                now=dt_util.now(),
                outdoor_temp=outdoor_temp,
                away_mode=shared.away_mode,
                forced_source=shared.forced_source,
                solar_bonus_active=self._solar_bonus,
                production=production,
                consumption=consumption,
                away_end=away_end,
                cool_season=self._cool_mode,
                forecast=await self._forecast_temperature(),
                # Boiler demand debounce: while the minimum run/stop
                # time has not passed since the last demand change,
                # the global demand keeps its previous value (min-on
                # and min-off, so the boiler does not short-cycle).
                demand_hold_expired=(
                    self._demand_changed_at is None
                    or dt_util.now() - self._demand_changed_at
                    >= timedelta(minutes=self.settings.min_cycle_minutes)
                ),
            ),
            self.rooms,
            self.room_states,
            trigger_demand=self._trigger_demand,
            fallback_demand=any(state.fallback for state in self.room_states.values()),
            demand=self._demand,
        )
        if house.boiler_demand != self._demand:
            # Global demand changed now: the min-on/min-off window restarts.
            self._demand_changed_at = dt_util.now()
        self._demand = house.boiler_demand
        self._trigger_demand = house.trigger_demand
        shared.set_house(house)

        # Global decision feeding the entities, built from the house.
        cool = house.cool_season
        cooling_needed = cool and any(
            decision.want_splits for decision in house.rooms
        )
        heating_needed = not cool and (
            house.boiler_demand or any(
                decision.want_splits for decision in house.rooms
            )
        )
        any_preheating = not cool and any(decision.preheating for decision in house.rooms)
        frost = not cool and any(
            decision.temp is not None
            and decision.temp <= self.settings.frost_setpoint
            for decision in house.rooms
        )
        target = house.thermostat_room_target
        decision = Decision(
            in_day_period=house.mode == "day",
            in_solar_period=house.solar_bonus,
            preheating_minutes=int(
                max((d.preheat_minutes for d in house.rooms), default=0)
            ),
            return_passed=return_passed,
            away_mode_active=shared.away_mode,
            preheating=any_preheating,
            target_setpoint=target
            if target is not None
            else (self.settings.cool_setpoint if cool else self.settings.night_setpoint),
            heating_needed=heating_needed or frost,
            cooling_needed=cooling_needed,
            cool_season=cool,
            should_use_heat_pump=house.splits_allowed,
            changeover=house.splits_allowed != shared.heat_pump_source,
            frost_protection=frost,
        )
        shared.set_decision(decision)
        shared.set_demand(decision.heating_needed)
        shared.set_preheating(any_preheating)

        heating_rooms = self._heating_room_names(house) if decision.heating_needed else []
        if self._heating_last is not None and decision.heating_needed != self._heating_last:
            if decision.heating_needed:
                outdoor = _as_float(self.hass.states.get(self.outdoor_sensor))
                await self._notify(
                    "heating_start",
                    rooms=", ".join(heating_rooms),
                    source=self._source_label(decision.should_use_heat_pump),
                    target=f"{decision.target_setpoint:g}",
                    outdoor=f"{outdoor:g}" if outdoor is not None else "?",
                )
            else:
                await self._notify("heating_stop", rooms=", ".join(self._heating_rooms))
        self._heating_last = decision.heating_needed
        self._heating_rooms = heating_rooms

        cooling_rooms = (
            [room.name for room, d in zip(self.rooms, house.rooms) if d.want_splits]
            if cooling_needed
            else []
        )
        if self._cooling_last is not None and cooling_needed != self._cooling_last:
            if cooling_needed:
                await self._notify(
                    "cooling_start",
                    rooms=", ".join(cooling_rooms),
                    target=f"{decision.target_setpoint:g}",
                    outdoor=f"{outdoor_temp:g}" if outdoor_temp is not None else "?",
                )
            else:
                await self._notify(
                    "cooling_stop", rooms=", ".join(self._cooling_rooms)
                )
        self._cooling_last = cooling_needed
        self._cooling_rooms = cooling_rooms

        boiler_heating = self._boiler_heating()
        update_room_states(house, self.room_states, boiler_heating)

        # Stall detection: a running split that does not progress asks
        # the boiler for help (from the next cycle on, until the target
        # is reached again).
        learned = False
        for decision in house.rooms:
            state = self.room_states.get(decision.room_id)
            if state is None:
                continue
            update_fallback(
                state, decision, self.settings, house.now or dt_util.now()
            )
            if state.fallback and not state.fallback_notify:
                state.fallback_notify = True
                _LOGGER.warning(
                    "The splits of room %s are not reaching the target: the "
                    "boiler is asked to take over",
                    state.config.name,
                )
                await self._notify("fallback", room=state.config.name)
            # Heating rate learning (splits or boiler heating the room).
            if update_learning(
                state,
                decision,
                house.now or dt_util.now(),
                outdoor_temp,
                boiler_heating,
            ):
                learned = True
        if learned:
            self._save_room_state()

        for room, decision in zip(self.rooms, house.rooms):
            await self._apply_room(room, decision)

        await self._apply_hybrid_boiler(house)
        # Accessory fans follow the active source, as in the single-zone
        # changeover: on with the splits, off with the boiler.
        await self._enforce_accessory_fans(house.splits_allowed)

        shared.set_heat_pump_source(house.splits_allowed)

    def _boiler_heating(self) -> bool:
        state = self.hass.states.get(self.boiler_climate)
        return (
            state is not None
            and state.attributes.get("hvac_action") == "heating"
        )

    async def _load_room_state(self) -> None:
        """Restore the learned rates and the split blocks from the store."""
        if self._store is None:
            return
        data = await self._store.async_load() or {}
        for room_id, values in (data.get("rooms") or {}).items():
            state = self.room_states.get(room_id)
            if state is None:
                continue
            state.rate = values.get("rate")
            state.ref_outdoor = values.get("ref_outdoor")
            block_until = values.get("block_until")
            if block_until:
                state.block_until = dt_util.parse_datetime(block_until)

    def _save_room_state(self) -> None:
        """Persist the learned rates and split blocks (delayed)."""
        if self._store is None:
            return
        self._store.async_delay_save(
            (
                lambda: {
                    "rooms": {
                        room_id: {
                            "rate": state.rate,
                            "ref_outdoor": state.ref_outdoor,
                            "block_until": (
                                state.block_until.isoformat()
                                if state.block_until
                                else None
                            ),
                        }
                        for room_id, state in self.room_states.items()
                    }
                }
            ),
            10,
        )

    async def _forecast_temperature(self) -> Optional[float]:
        """Average outdoor temperature of the next hours (cached)."""
        entity = str(self.config.get(CONF_WEATHER_ENTITY, "") or "")
        if not entity:
            return None
        now = dt_util.utcnow()
        if (
            self._forecast_time is not None
            and now - self._forecast_time < timedelta(minutes=FORECAST_CACHE_MINUTES)
        ):
            return self._forecast_temp
        self._forecast_time = now
        self._forecast_temp = None
        for forecast_type, count in (("hourly", 6), ("daily", 1)):
            try:
                response = await asyncio.wait_for(
                    self.hass.services.async_call(
                        "weather",
                        "get_forecasts",
                        {"type": forecast_type},
                        target={"entity_id": entity},
                        blocking=True,
                        return_response=True,
                    ),
                    SERVICE_TIMEOUT_SECONDS,
                )
            except TimeoutError:
                _LOGGER.warning("Timeout of the weather.get_forecasts call")
                continue
            except Exception:  # noqa: BLE001 - no weather service or entity
                continue
            items = ((response or {}).get(entity) or {}).get("forecast", [])
            temps = [
                item["temperature"]
                for item in items[:count]
                if item.get("temperature") is not None
            ]
            if temps:
                self._forecast_temp = sum(temps) / len(temps)
                break
        return self._forecast_temp

    def _logbook_entity_id(self) -> Optional[str]:
        """Entity the logbook entries are attached to.

        The Activity feed only shows entries bound to an entity, so the
        events are linked to the heating state sensor of this entry.
        """
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{self.entry_id}_heating_state"
        )
        return entity_id if isinstance(entity_id, str) else None

    def _notification_catalog(self) -> dict[str, str]:
        """Notification messages in the configured language."""
        language = str(getattr(self.hass.config, "language", "en") or "en")
        return NOTIFICATIONS.get("fr" if language.startswith("fr") else "en")

    def _source_label(self, heat_pump: bool) -> str:
        """Localized name of a heat source."""
        catalog = self._notification_catalog()
        return catalog["source_heat_pump" if heat_pump else "source_boiler"]

    def _heating_room_names(self, house: HouseDecision) -> list[str]:
        """Names of the rooms heated by this decision (splits, boiler or frost)."""
        names = {room.id: room.name for room in self.rooms}
        ids: list[str] = []
        for room_decision in house.rooms:
            if (
                room_decision.want_splits
                or room_decision.boiler_trigger_cold
                or (
                    room_decision.temp is not None
                    and room_decision.temp <= self.settings.frost_setpoint
                )
            ):
                ids.append(room_decision.room_id)
        ids.extend(
            room_id for room_id, state in self.room_states.items() if state.fallback
        )
        if not ids:
            thermostat = self.thermostat_room()
            if thermostat is not None:
                ids.append(thermostat.id)
        return [names[room_id] for room_id in dict.fromkeys(ids) if room_id in names]

    def _spawn(self, coro) -> None:
        """Run a coroutine in a background task (fire and forget)."""
        task = asyncio.ensure_future(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _notify(self, key: str, **kwargs: Any) -> None:
        """Record the event in the logbook; push a notification if enabled.

        The push runs in a background task bounded by
        SERVICE_TIMEOUT_SECONDS: a notify service that does not answer
        cannot block the control pass (and the passes after it).
        """
        message = self._notification_catalog()[key].format(**kwargs)
        logbook.async_log_entry(
            self.hass,
            name=NOTIFICATION_TITLE,
            message=message,
            domain=DOMAIN,
            entity_id=self._logbook_entity_id(),
        )
        if not self.settings.notifications_enabled:
            return
        service = str(self.config.get(CONF_NOTIFY_SERVICE, "") or "")
        if not service:
            return
        self._spawn(self._push_notification(key, service, message))

    async def _push_notification(self, key: str, service: str, message: str) -> None:
        """Send one push notification, bounded by a timeout."""
        payload: dict[str, Any] = {
            "title": NOTIFICATION_TITLE,
            "message": message,
        }
        call_kwargs: dict[str, Any] = {"blocking": True}
        target = str(self.config.get(CONF_NOTIFY_TARGET, "") or "")
        if target:
            call_kwargs["target"] = {ATTR_ENTITY_ID: target}
        try:
            await asyncio.wait_for(
                self.hass.services.async_call(
                    "notify",
                    service.removeprefix("notify."),
                    payload,
                    **call_kwargs,
                ),
                SERVICE_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            _LOGGER.warning("Timeout of the %s notification", key)
        except Exception:  # noqa: BLE001 - missing service or entity
            _LOGGER.warning("Could not send the %s notification", key, exc_info=True)

    @staticmethod
    def _release_climate_hvac(state: RoomState, room: RoomConfig) -> None:
        """Stop watching the climates' hvac mode after a power cut.

        The setpoint is still watched (it survives an hvac off), but the
        hvac mode may drop to off by itself when the power is cut: that is
        not a manual action.
        """
        for clim in room.climates:
            cmd = state.clim_cmd.get(clim)
            if cmd is not None:
                cmd.hvac = None

    async def _apply_room(self, room: RoomConfig, decision: RoomDecision) -> None:
        """Apply the splits decision of one room."""
        if not room.has_splits:
            return
        state = self.room_states[room.id]
        now = dt_util.now()

        if decision.blocked:
            # Open (or just closed) window, or active split block:
            # everything off, like switching the heating off — power
            # switches, climate modes and fans. Safety first, even over
            # a manual override.
            for switch in room.switches:
                await self._power_off(switch)
            for clim in room.climates:
                climate_state = self.hass.states.get(clim)
                if climate_state is not None and climate_state.state != HVAC_OFF:
                    await self._call(
                        "climate", "set_hvac_mode", clim, hvac_mode=HVAC_OFF
                    )
                    cmd = state.clim_cmd.setdefault(clim, ClimateCommand())
                    cmd.hvac = HVAC_OFF
                    cmd.time = now
                    cmd.confirmed = False
            for fan in room.fans:
                if self._is_on(fan):
                    await self._call("fan", "turn_off", fan)
            if state.last_want is not False:
                # New command: the switches must follow it (the
                # confirmation is checked on the next passes).
                state.cmd_on = False
                state.cmd_time = now
                state.confirmed = False
            state.last_want = False
            return

        if decision.left_alone:
            # Manual override: the room is not driven — even when the
            # splits are not allowed (cold outside, night, away, forced
            # boiler): a split turned on or set by hand keeps running
            # until the override expires (manual_override_minutes).
            _LOGGER.debug("Room %s left alone (manual override)", room.name)
            return

        if not decision.splits_allowed:
            # Forced stop (night, away, cold outside): only through the
            # power switches, whatever the room sensor says.
            for switch in room.switches:
                await self._power_off(switch)
            self._release_climate_hvac(state, room)
            if state.last_want is not False:
                # New command: the switches must follow it (the
                # confirmation is checked on the next passes).
                state.cmd_on = False
                state.cmd_time = now
                state.confirmed = False
            state.last_want = False
            return

        if not decision.controllable:
            # Sensor unavailable: the room is simply ignored.
            _LOGGER.debug("Room %s ignored: no usable sensor or target", room.name)
            return

        if not decision.want_splits:
            for switch in room.switches:
                await self._power_off(switch)
            self._release_climate_hvac(state, room)
            if state.last_want is not False:
                state.cmd_on = False
                state.cmd_time = now
                state.confirmed = False
            state.last_want = False
            return

        # Safe start: every power switch must confirm ON, and every
        # climate entity must be available, before any command.
        for switch in room.switches:
            if not await self._power_on(switch, room.name):
                return  # retried on the next pass
        if any(not self._valid(self.hass.states.get(clim)) for clim in room.climates):
            _LOGGER.warning(
                "A climate entity of room %s is not available after the "
                "splits went on; commands are skipped this cycle and "
                "retried on the next pass",
                room.name,
            )
            return

        # Cooling season: the splits cool; heating season: they heat.
        hvac = HVAC_COOL if decision.cool else HVAC_HEAT
        # The split setpoint sits on the active side of the target: above
        # it when heating, below it when cooling.
        offset = -self.settings.split_offset if decision.cool else self.settings.split_offset

        for clim in room.climates:
            climate_state = self.hass.states.get(clim)
            hvac_sent = False
            if climate_state is not None and climate_state.state != hvac:
                await self._call("climate", "set_hvac_mode", clim, hvac_mode=hvac)
                await asyncio.sleep(HVAC_MODE_DELAY_SECONDS)
                hvac_sent = True
            if decision.cooperative and decision.temp is not None:
                # Held by the compressor group: aim at the current
                # temperature, not at the target.
                setpoint = decision.temp + offset
            else:
                setpoint = (decision.target or 0.0) + offset
            clamped, temp_sent = await self._push_setpoint(clim, setpoint)
            # Record the command pushed to this climate: a later change
            # that we did not send is a manual action (override).
            cmd = state.clim_cmd.setdefault(clim, ClimateCommand())
            if hvac_sent or temp_sent:
                cmd.time = now
                cmd.confirmed = False
            else:
                cmd.confirmed = True  # the climate already sits at the command
                if cmd.time is None:
                    cmd.time = now  # adopt the current state as the baseline
            cmd.hvac = hvac
            cmd.temp = clamped

        # The fan preset is (re)applied on each start; it may be
        # overridden per room ("inherit" uses the global one). The swing
        # direction (up/down) is left to a manual setting on the splits.
        if state.last_want is not True:
            preset = room.fan_preset_or(self.settings.split_fan_preset)
            for fan in room.fans:
                await self._call(
                    "fan",
                    "set_preset_mode",
                    fan,
                    preset_mode=preset,
                )
        # New command only on the off -> on transition; the switches
        # must follow it (checked on the next passes).
        if state.last_want is not True:
            state.cmd_on = True
            state.cmd_time = now
            state.confirmed = False
        state.last_want = True

    async def _apply_hybrid_boiler(self, house: HouseDecision) -> None:
        """Drive the boiler thermostat: rest setpoint, or demand."""
        if not self.boiler_climate or house.boiler_setpoint is None:
            return
        state = self.hass.states.get(self.boiler_climate)
        if not self._valid(state):
            return
        # The HVAC mode is never touched in hybrid mode: many boiler
        # thermostats (Netatmo) only support off/heat, the boiler must
        # be able to answer a demand at any time, and a mode set by
        # hand (e.g. off for the summer) is respected. Only the
        # setpoint is driven.
        await self._push_setpoint(self.boiler_climate, house.boiler_setpoint)