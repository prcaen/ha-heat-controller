"""Hybrid multi-room decision logic.

Voluntarily independent of Home Assistant, like `logic.py`: the pure
functions below take the settings, the house inputs, the room
configurations and the runtime room states, and return the decisions the
controller applies (splits on/off per room, boiler thermostat setpoint,
boiler demand). The controller owns the state and does the I/O.

Strategy (mild day, outdoor >= threshold; an unavailable outdoor
sensor counts as cold, so the boiler is used):
the splits regulate each room; the boiler thermostat stays at the idle
(rest) setpoint and is only raised to the demand setpoint — derived from
the general setpoint, i.e. the highest of the room targets — while a
boiler-trigger room is below its target (or a split room stalls, handled
by the caller). Cold outside, night or away: the splits are off and the
boiler follows the thermostat room's target, raised to the demand
setpoint while there is a demand. Exception: during a short absence
(the planned return is closer than `away_pac_max_hours`, and outside
the pre-heating window before the return), the splits may maintain
the away setpoint instead of the boiler. A room may opt in to
pre-heat with its own splits (the PAC) during its pre-heating
window; the other rooms keep the boiler pre-heating.

Compressor cooperation (multi-split): the splits of several rooms may
share one outdoor unit (compressor sub-entry). While the compressor
already runs for a requesting room, another room of the same compressor
whose temperature sits in the hysteresis band joins the cycle instead of
starting its own right after: it is only held (its splits aim at its
current temperature) and it stops with the requesting room.

Cooling season (summer, `cool_season` latched on the outdoor
temperature): the splits cool instead of heating — the regulation is
mirrored (start above target + hysteresis, stop below target -
hysteresis), the boiler
rests at the idle setpoint (it only heats: no demand, fallback,
pre-heating or learning in the cooling season) and the solar surplus
bonus does not apply.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from .const import WINDOW_RECLOSE_DELAY_MINUTES
from .logic import (
    SOURCE_AUTO,
    SOURCE_BOILER,
    SOURCE_HEAT_PUMP,
    Settings,
    in_day_period,
    next_day_start,
)
from .rooms import RoomConfig

MODE_DAY = "day"
MODE_NIGHT = "night"
MODE_AWAY = "away"

SOURCE_IDLE = "idle"
SOURCE_SPLITS = "splits"
SOURCE_BOILER_SOURCE = "boiler"

# Minimum temperature rise (°C) counted as progress for the boiler fallback.
PROGRESS_STEP = 0.2


@dataclass
class ClimateCommand:
    """Last command pushed to one climate entity of a room.

    Used to tell a change made by the integration apart from a manual
    one: `hvac`/`temp` are the commanded values (a None component is not
    watched, e.g. the hvac mode after a power cut, which may drop to off
    by itself), `time`/`confirmed`/`unresponsive_notified` mirror the
    power-switch command tracking.
    """

    hvac: Optional[str] = None
    temp: Optional[float] = None
    time: Optional[datetime] = None
    confirmed: bool = False
    unresponsive_notified: bool = False


@dataclass
class RoomState:
    """Runtime state of a room, owned by the controller."""

    config: RoomConfig
    temp: Optional[float] = None
    mode: str = MODE_DAY
    base_target: Optional[float] = None  # day target, follow resolved
    target: Optional[float] = None  # effective target (mode + bonus + frost)
    splits_on: bool = False  # observed state of the switches
    want_splits: bool = False  # regulation decision
    last_want: Optional[bool] = None  # last applied decision (fan commands)
    source: str = SOURCE_IDLE
    # Boiler fallback: progress tracking of a running split.
    best_temp: Optional[float] = None
    best_time: Optional[datetime] = None
    fallback: bool = False
    fallback_notify: bool = False
    # Manual override and command tracking.
    cmd_on: Optional[bool] = None  # last commanded state of the switches
    cmd_time: Optional[datetime] = None
    confirmed: bool = False  # the switches had followed the command
    unresponsive_notified: bool = False
    override_mode: Optional[str] = None  # mode during which the room is left alone
    override_since: Optional[datetime] = None  # when the manual override started
    # Last command pushed to each climate entity of the room (per entity id).
    clim_cmd: dict[str, ClimateCommand] = field(default_factory=dict)
    last_change: Optional[datetime] = None  # when the switches last changed state
    # Learned heating rate (persisted by the controller).
    session: Optional[dict] = None  # heating session in progress
    rate: Optional[float] = None  # learned °C/h
    ref_outdoor: Optional[float] = None  # outdoor temp when the rate was learned
    preheat_minutes: float = 0.0
    next_preheat: Optional[datetime] = None
    # Window cutoff: an open window stops the splits of the room.
    window_open: bool = False  # observed state of the window sensors
    window_was_open: bool = False  # previous pass (closing edge detection)
    window_closed_at: Optional[datetime] = None  # last closing instant
    window_notified: bool = False  # the cutoff notification was sent
    # Timed split block (the per-room button): the splits are prohibited
    # until this instant.
    block_until: Optional[datetime] = None
    # Held by the compressor group (previous cycle): the room runs only
    # because another room of the same compressor is requesting heat.
    cooperative: bool = False


@dataclass(frozen=True)
class HouseInputs:
    """Instantaneous house state used for the hybrid decision."""

    now: datetime
    outdoor_temp: Optional[float]  # None = unknown -> splits not allowed, the boiler is used
    away_mode: bool
    forced_source: str = SOURCE_AUTO
    production: Optional[float] = None  # W produced right now
    consumption: Optional[float] = None  # W consumed right now (None = no sensor)
    solar_bonus_active: bool = False  # latched soft overheating state
    away_end: Optional[datetime] = None  # planned return (away mode)
    forecast: Optional[float] = None  # average forecast outdoor temperature
    cool_season: bool = False  # latched: hot outside, the splits cool
    # False while the boiler demand debounce holds: the global demand
    # keeps its previous value until the minimum run/stop time has
    # passed since its last change, so a room sensor fluttering across
    # its dead band (or a transient fallback) cannot sawtooth the
    # demand (and the boiler setpoint) every minute: real min-on/min-off.
    demand_hold_expired: bool = True


def next_cool_mode(
    settings: Settings,
    outdoor_temp: Optional[float],
    previous: bool,
) -> bool:
    """Latched cooling season, with a hysteresis band on the outdoor temp.

    Cooling starts once the outdoor temperature reaches the cool
    threshold and stops only when it falls back to threshold minus the
    hysteresis, so a borderline day cannot flip the season every minute.
    An unavailable outdoor sensor keeps the latched season: a micro-cutout
    of the sensor must not switch the house back to the heat side (and
    cut the splits) until the sensor returns.
    """
    if outdoor_temp is None:
        return previous
    if outdoor_temp >= settings.outdoor_cool_threshold:
        return True
    if outdoor_temp <= settings.outdoor_cool_threshold - settings.hysteresis:
        return False
    return previous


# Hysteresis band (W) around the production threshold when no consumption
# sensor is configured, so the bonus does not flip on/off around it.
PRODUCTION_BAND_WATTS = 100.0


def next_solar_bonus(
    settings: Settings,
    production: Optional[float],
    consumption: Optional[float],
    previous: bool,
    has_consumption_sensor: bool = False,
) -> bool:
    """Soft overheating state, latched with a hysteresis band.

    With a consumption sensor: the bonus starts once the surplus
    (production - consumption) reaches the threshold and stops only when
    it falls to minus the threshold, so the splits' own consumption
    cannot flip the mode. If the sensor is configured but its value is
    unavailable, the surplus is unknown: the previous state is kept — the
    code never falls back to the production alone, which could trigger
    the bonus while the house consumes everything. Without a consumption
    sensor, the production threshold is used, with its own band so the
    bonus does not oscillate around it; an unavailable production sensor
    also keeps the previous state.
    """
    if has_consumption_sensor:
        if production is None or consumption is None:
            return previous
        surplus = production - consumption
    else:
        if production is None:
            return previous
        if production >= settings.production_threshold:
            return True
        if production <= settings.production_threshold - PRODUCTION_BAND_WATTS:
            return False
        return previous
    if surplus >= settings.surplus_threshold:
        return True
    if surplus <= -settings.surplus_threshold:
        return False
    return previous


@dataclass
class RoomDecision:
    """Decision for one room."""

    room_id: str
    mode: str
    temp: Optional[float]
    target: Optional[float]
    controllable: bool  # sensor and target known
    splits_allowed: bool  # splits may run (effective day + outdoor + override)
    want_splits: bool
    left_alone: bool  # manual override: the room is not driven
    preheating: bool  # the room is pre-heated ahead of the schedule
    preheat_minutes: float
    next_preheat: Optional[datetime]
    boiler_trigger_cold: bool  # below target - hysteresis (trigger rooms)
    source: str
    window_open: bool = False  # a window of the room is open
    window_blocked: bool = False  # the splits are blocked (open, or just closed)
    time_blocked: bool = False  # a timed split block (button) is active
    cooperative: bool = False  # held by the compressor group (not a requester)
    cool: bool = False  # cooling season: the splits cool this room

    @property
    def blocked(self) -> bool:
        """The splits of the room are cut off (open window or active block)."""
        return self.window_blocked or self.time_blocked


@dataclass
class HouseDecision:
    """Decisions for the whole house."""

    mode: str
    splits_allowed: bool
    cool_season: bool = False  # the splits cool (summer) instead of heating
    rooms: list[RoomDecision] = field(default_factory=list)
    boiler_demand: bool = False  # trigger or fallback demand (this cycle)
    trigger_demand: bool = False  # latched trigger demand for the next cycle
    boiler_setpoint: Optional[float] = None
    thermostat_room_target: Optional[float] = None
    solar_bonus: bool = False  # soft overheating active (this cycle)
    now: Optional[datetime] = None  # instant of the decision
    production: Optional[float] = None  # W produced (for the mode sensor)
    consumption: Optional[float] = None  # W consumed (for the mode sensor)

    def room(self, room_id: str) -> Optional[RoomDecision]:
        return next((d for d in self.rooms if d.room_id == room_id), None)


def resolve_target(rooms: list[RoomConfig], room: RoomConfig, depth: int = 0) -> Optional[float]:
    """Day target of a room, following another room when configured."""
    if room.target is not None:
        return room.target
    if room.follow_room and depth < 3:
        followed = next((r for r in rooms if r.id == room.follow_room), None)
        if followed is not None:
            return resolve_target(rooms, followed, depth + 1)
    return None


def resolve_cool_target(
    rooms: list[RoomConfig],
    room: RoomConfig,
    settings: Settings,
    depth: int = 0,
) -> float:
    """Cooling target of a room: its own cool target, the followed room's
    one, or the global cool setpoint as fallback."""
    if room.cool_target is not None:
        return room.cool_target
    if room.follow_room and depth < 3:
        followed = next((r for r in rooms if r.id == room.follow_room), None)
        if followed is not None:
            return resolve_cool_target(rooms, followed, settings, depth + 1)
    return settings.cool_setpoint


def house_mode(settings: Settings, inputs: HouseInputs) -> str:
    """Global mode: away wins, then the weekly day/night schedule."""
    if inputs.away_mode:
        return MODE_AWAY
    if in_day_period(settings, inputs.now):
        return MODE_DAY
    return MODE_NIGHT


def outdoor_allows(settings: Settings, inputs: HouseInputs) -> bool:
    """Manual override and outdoor threshold, mode independent.

    An unavailable outdoor sensor counts as cold: the splits are not
    allowed and the boiler is used.
    """
    if inputs.forced_source == SOURCE_BOILER:
        return False
    if inputs.forced_source == SOURCE_HEAT_PUMP:
        return True
    return inputs.outdoor_temp is not None and inputs.outdoor_temp >= settings.outdoor_threshold


def room_target(
    settings: Settings,
    mode: str,
    base_target: Optional[float],
) -> Optional[float]:
    """Effective target of a room: mode setpoint, never below frost."""
    if mode == MODE_NIGHT:
        target: Optional[float] = settings.night_setpoint
    elif mode == MODE_AWAY:
        target = settings.away_setpoint
    elif base_target is not None:
        target = base_target
    else:
        target = None
    if target is not None:
        target = max(target, settings.frost_setpoint)
    return target


def cool_room_target(
    settings: Settings,
    mode: str,
    base_target: Optional[float],
) -> float:
    """Effective cooling target: the room's cool target during the day
    period, the global cool setpoint at night and in away mode."""
    if mode == MODE_DAY and base_target is not None:
        return base_target
    return settings.cool_setpoint


def preheat_duration(
    settings: Settings,
    state: RoomState,
    base_target: Optional[float],
    forecast: Optional[float],
) -> float:
    """Pre-heating duration of a room, in minutes.

    (target - current) / learned rate, adjusted with the weather
    forecast (longer when colder than when the rate was learned),
    capped by the maximum duration. A fixed duration is used until a
    rate has been learned.
    """
    if (
        state.rate is not None
        and state.rate > 0.05
        and state.temp is not None
        and base_target is not None
    ):
        minutes = max(0.0, base_target - state.temp) / state.rate * 60
        if forecast is not None and state.ref_outdoor is not None:
            factor = 1 + WEATHER_FACTOR_PER_DEGREE * (state.ref_outdoor - forecast)
            minutes *= min(max(factor, WEATHER_FACTOR_MIN), WEATHER_FACTOR_MAX)
    else:
        minutes = settings.initial_preheat_minutes
    return min(minutes, settings.max_preheat_minutes)


def preheat_window(
    settings: Settings,
    inputs: HouseInputs,
    minutes: float,
    mode: str,
) -> tuple[bool, Optional[datetime]]:
    """Whether the pre-heating is active, and when it started."""
    delta = timedelta(minutes=minutes)
    now = inputs.now
    if mode == MODE_AWAY:
        end = inputs.away_end
        if end is None:
            return False, None
        start = end - delta
        return start <= now < end, start
    if mode == MODE_DAY:
        return False, None
    # Night: the next day period start of the weekly schedule.
    next_start = next_day_start(settings, now)
    if next_start is None:
        return False, None
    start = next_start - delta
    return start <= now < next_start, start


def compute_house(
    settings: Settings,
    inputs: HouseInputs,
    rooms: list[RoomConfig],
    states: dict[str, RoomState],
    trigger_demand: bool = False,
    fallback_demand: bool = False,
    demand: bool = False,
) -> HouseDecision:
    """Compute the hybrid decision for all the rooms and the boiler.

    `trigger_demand` is the latched demand of the previous cycle (the
    boiler keeps heating until every trigger room is back at its
    target); `fallback_demand` comes from the stall detection. `demand`
    is the latched global demand of the previous cycle: while the
    debounce window runs (`demand_hold_expired` False), the global
    demand keeps that value (minimum run/stop time on the boiler).
    """
    mode = house_mode(settings, inputs)
    cool = inputs.cool_season
    outdoor_ok = outdoor_allows(settings, inputs)
    # In the cooling season the outdoor threshold does not apply: the
    # latched season already means "hot outside", the splits cool (only a
    # forced boiler source keeps them off).
    splits_outdoor_ok = (
        inputs.forced_source != SOURCE_BOILER if cool else outdoor_ok
    )
    # Heat pump during a short absence: the splits may maintain the away
    # setpoint when the planned return is closer than the configured
    # limit. No planned return means an open-ended (long) absence: the
    # boiler keeps the house, as before. The allowance is suspended
    # during the pre-heating window before the return (bounded by the
    # maximum pre-heating duration): there the boiler does the
    # pre-heating, as before.
    away_preheating = (
        mode == MODE_AWAY
        and inputs.away_end is not None
        and inputs.away_end - timedelta(minutes=settings.max_preheat_minutes)
        <= inputs.now
        < inputs.away_end
    )
    away_pac_ok = (
        mode == MODE_AWAY
        and inputs.away_end is not None
        and not away_preheating
        and inputs.away_end - inputs.now
        < timedelta(hours=settings.away_pac_max_hours)
    )

    decisions: list[RoomDecision] = []
    for room in rooms:
        state = states.setdefault(room.id, RoomState(room))
        temp = state.temp
        # A manual override lasts `manual_override_minutes` (default 3 h)
        # from the manual action, whatever the mode transitions meanwhile.
        if (
            state.override_since is not None
            and inputs.now - state.override_since
            >= timedelta(minutes=settings.manual_override_minutes)
        ):
            state.override_mode = None
            state.override_since = None
            state.cmd_on = None
            state.confirmed = False
            state.last_want = None
            state.clim_cmd.clear()
        left_alone = state.override_mode is not None
        if cool:
            base_target: Optional[float] = resolve_cool_target(rooms, room, settings)
        else:
            base_target = resolve_target(rooms, room)
        # Pre-heating: a room switches to "day" ahead of the schedule
        # (before the day period, or before the planned return). Heating
        # only: in the cooling season there is no pre-heating.
        if cool:
            state.preheat_minutes = 0.0
            preheating, next_preheat = False, None
        else:
            state.preheat_minutes = preheat_duration(
                settings, state, base_target, inputs.forecast
            )
            preheating, next_preheat = preheat_window(
                settings, inputs, state.preheat_minutes, mode
            )
        state.next_preheat = next_preheat
        effective_mode = MODE_DAY if preheating else mode
        # Soft overheating: on a surplus, split rooms aim slightly
        # above their day target (day only, when the splits may run).
        # Heating only: a surplus never cools below the target.
        if (
            not cool
            and effective_mode == MODE_DAY
            and inputs.solar_bonus_active
            and room.has_splits
            and base_target is not None
        ):
            base_target = base_target + settings.solar_bonus
        if cool:
            target = cool_room_target(settings, effective_mode, base_target)
        else:
            target = room_target(settings, effective_mode, base_target)
        controllable = temp is not None and target is not None
        # Window cutoff: an open window stops the splits at once (the
        # minimum run/stop time is bypassed on the way down); once the
        # window is closed again, the splits may restart only after a
        # short delay (the minimum cycle time still applies on the way
        # up).
        if state.window_open:
            state.window_closed_at = None
        elif state.window_was_open:
            state.window_closed_at = inputs.now
        state.window_was_open = state.window_open
        window_blocked = state.window_open or (
            state.window_closed_at is not None
            and inputs.now - state.window_closed_at
            < timedelta(minutes=WINDOW_RECLOSE_DELAY_MINUTES)
        )
        # Timed split block (the per-room button): active until
        # `block_until`; like the window cutoff but with no restart delay
        # once it expires (the minimum cycle time still applies on the
        # way up).
        time_blocked = (
            state.block_until is not None and inputs.now < state.block_until
        )
        if state.block_until is not None and not time_blocked:
            state.block_until = None  # expired
        blocked = window_blocked or time_blocked

        # The splits do not run while pre-heating, unless the room opted
        # in: its splits (the PAC) then do the pre-heating of this room.
        # In the cooling season they may run in any mode (day, night,
        # away): the season is hot, the rooms are cooled as needed.
        if cool:
            room_allowed = splits_outdoor_ok and not blocked
        else:
            room_allowed = (
                outdoor_ok
                and (effective_mode == MODE_DAY or away_pac_ok)
                and (not preheating or room.preheat_with_splits)
                and not blocked
            )

        if room.has_splits and controllable and room_allowed and not left_alone:
            # Hysteresis regulation. Heating: start below target -
            # hysteresis, stop only back above target + hysteresis.
            # Cooling: the mirror image, start above target + hysteresis,
            # stop below target - hysteresis.
            if cool:
                if state.splits_on:
                    want = temp > target - settings.hysteresis
                else:
                    want = temp > target + settings.hysteresis
            elif state.splits_on:
                want = temp < target + settings.hysteresis
            else:
                want = temp < target - settings.hysteresis
            # Compressor protection: a non-forced change of state waits
            # for the minimum run/stop time since the last change. The
            # window/block cutoff is forced: it stops the splits
            # immediately.
            if (
                want != state.splits_on
                and state.last_change is not None
                and (inputs.now - state.last_change)
                < timedelta(minutes=settings.min_cycle_minutes)
                and not (blocked and state.splits_on)
            ):
                want = state.splits_on
        else:
            want = False

        # The boiler only heats: no trigger demand in the cooling season.
        trigger_cold = bool(
            not cool
            and room.boiler_trigger
            and controllable
            and temp < target - settings.hysteresis
        )

        decisions.append(
            RoomDecision(
                room_id=room.id,
                mode=mode,
                temp=temp,
                target=target,
                controllable=controllable,
                splits_allowed=room_allowed,
                want_splits=want,
                left_alone=left_alone,
                preheating=preheating,
                preheat_minutes=state.preheat_minutes,
                next_preheat=next_preheat,
                boiler_trigger_cold=trigger_cold,
                source=SOURCE_IDLE,
                window_open=state.window_open,
                window_blocked=window_blocked,
                time_blocked=time_blocked,
                cool=cool,
            )
        )

    # Compressor cooperation (multi-split): the splits of several rooms
    # may share one outdoor unit. While the compressor already runs for a
    # requesting room, another room of the same compressor whose
    # temperature sits in the hysteresis band joins the cycle instead of
    # starting its own right after; a held room stops with the requesting
    # room. Rooms with an open window, an active split block, a manual
    # override, no usable sensor or splits not allowed never join.
    by_compressor: dict[str, list[RoomDecision]] = {}
    for decision in decisions:
        compressor = states[decision.room_id].config.compressor
        if compressor:
            by_compressor.setdefault(compressor, []).append(decision)
    min_cycle = timedelta(minutes=settings.min_cycle_minutes)

    def beyond_band(decision: RoomDecision) -> bool:
        """The room is outside the hysteresis band on the active side
        (below it when heating, above it when cooling)."""
        if decision.temp is None or decision.target is None:
            return False
        if cool:
            return decision.temp > decision.target + settings.hysteresis
        return decision.temp < decision.target - settings.hysteresis

    def in_band(decision: RoomDecision) -> bool:
        """The room sits inside the hysteresis band around its target."""
        if decision.temp is None or decision.target is None:
            return False
        if cool:
            return (
                decision.target - settings.hysteresis
                < decision.temp
                <= decision.target + settings.hysteresis
            )
        return (
            decision.target - settings.hysteresis
            <= decision.temp
            < decision.target + settings.hysteresis
        )

    def requests_heat(decision: RoomDecision) -> bool:
        """A running room that is a genuine requester (not held)."""
        if not decision.want_splits:
            return False
        if not states[decision.room_id].cooperative:
            return True
        # A held room that left the hysteresis band asks on its own.
        return beyond_band(decision)

    for group in by_compressor.values():
        requesting = any(requests_heat(d) for d in group)
        for decision in group:
            state = states[decision.room_id]
            if requesting:
                if decision.want_splits:
                    # Still running: a held room stays held, unless it
                    # left the band and requests on its own.
                    decision.cooperative = bool(
                        state.cooperative and not beyond_band(decision)
                    )
                    continue
                if not (
                    decision.controllable
                    and decision.splits_allowed
                    and not decision.left_alone
                    and not decision.blocked
                    and in_band(decision)
                ):
                    continue
                if (
                    state.last_change is not None
                    and inputs.now - state.last_change < min_cycle
                ):
                    continue  # minimum run/stop time, like the regulation
                decision.want_splits = True
                decision.cooperative = True
            elif state.cooperative and decision.want_splits:
                # No demand left on this compressor: the held room stops
                # with the requesting room, once the minimum run/stop
                # time has passed.
                if (
                    state.last_change is not None
                    and inputs.now - state.last_change < min_cycle
                ):
                    decision.cooperative = True  # kept on by the minimum cycle
                    continue
                decision.want_splits = False
                decision.cooperative = False

    # Boiler demand: latched while any trigger room is too cold, released
    # only when all of them are back above target + hysteresis — and only once the
    # demand debounce (the minimum run/stop time) has expired, so a
    # sensor fluttering across its dead band cannot flip the demand
    # every pass.
    # Only the trigger rooms with a usable sensor take part in the
    # release: a trigger room whose sensor is unavailable keeps the
    # demand latched (an empty list would release it via all([])).
    controllable_trigger = [
        d
        for d in decisions
        if d.controllable and states[d.room_id].config.boiler_trigger
    ]
    if any(d.boiler_trigger_cold for d in controllable_trigger):
        trigger_demand = True
    elif (
        inputs.demand_hold_expired
        and controllable_trigger
        and all(
            not d.boiler_trigger_cold
            and d.temp >= d.target + settings.hysteresis  # type: ignore[operator]
            for d in controllable_trigger
        )
    ):
        trigger_demand = False
    if cool:
        # The boiler only heats: no demand at all in the cooling season.
        trigger_demand = False
        demand = False
    elif inputs.demand_hold_expired:
        demand = trigger_demand or fallback_demand
    # Otherwise the debounce holds: the global demand keeps its latched
    # value from the previous cycle (minimum run/stop time, both ways).

    # Normal boiler setpoint: the thermostat room's target.
    thermostat = next((r for r in rooms if r.thermostat_room), None)
    if thermostat is not None:
        normal = next((d.target for d in decisions if d.room_id == thermostat.id), None)
    else:
        normal = None
    targets = [d.target for d in decisions if d.target is not None]
    if normal is None:
        normal = max(targets) if targets else None
    # Demand setpoint: derived from the general setpoint (the highest of
    # the room targets), so the boiler aims at a real house setpoint
    # instead of a separate fixed temperature.
    demand_target = max(targets) if targets else normal

    # The house is in "splits mode" during the real day period when the
    # outdoor allows it; outside the day period, only while a room
    # pre-heats with its own splits (per-room opt-in). In the cooling
    # season the splits mode is simply the latched season.
    pac_preheat_ids = {
        d.room_id
        for d in decisions
        if d.preheating and d.splits_allowed and states[d.room_id].config.has_splits
    }
    if cool:
        splits_allowed = splits_outdoor_ok
        splits_first = splits_outdoor_ok
    else:
        splits_allowed = outdoor_ok and (
            mode == MODE_DAY or bool(pac_preheat_ids) or away_pac_ok
        )
        # During a pre-heating the boiler rests only when the thermostat room
        # itself pre-heats with the PAC; otherwise it does the pre-heating,
        # at the thermostat room's day target.
        splits_first = outdoor_ok and (
            mode == MODE_DAY
            or away_pac_ok
            or (thermostat is not None and thermostat.id in pac_preheat_ids)
        )
    setpoint: Optional[float]
    if splits_first:
        # Mild day: the splits do the work; the boiler only steps in on
        # a demand from a trigger room (or a stalled split), at the
        # demand setpoint derived from the general setpoint.
        setpoint = (
            demand_target
            if demand and demand_target is not None
            else settings.idle_setpoint
        )
    elif normal is not None:
        setpoint = demand_target if demand and demand_target is not None else normal
    else:
        setpoint = None

    return HouseDecision(
        mode=mode,
        splits_allowed=splits_allowed,
        cool_season=cool,
        rooms=decisions,
        boiler_demand=demand,
        trigger_demand=trigger_demand,
        boiler_setpoint=setpoint,
        thermostat_room_target=normal,
        solar_bonus=inputs.solar_bonus_active,
        now=inputs.now,
        production=inputs.production,
        consumption=inputs.consumption,
    )


# Delay before a command that was never followed is reported as
# unresponsive (the switch may legitimately take a while to switch).
UNRESPONSIVE_GRACE = timedelta(minutes=2)

# Learning of the heating rate (°C/h) per room.
LEARNING_ALPHA = 0.3  # weight of the newest heating-rate sample
MIN_SESSION = timedelta(minutes=20)  # shorter sessions are not used
MIN_RISE = 0.3  # °C: a smaller rise is not a heating session
MAX_SESSION = timedelta(hours=8)  # a longer session is finalized anyway
WEATHER_FACTOR_PER_DEGREE = 0.03  # +3 % of pre-heating per colder degree
WEATHER_FACTOR_MIN = 0.7
WEATHER_FACTOR_MAX = 1.8


def detect_manual(
    state: RoomState,
    actual_on: bool,
    now: datetime,
) -> Optional[str]:
    """Watch the switches against the last command.

    Returns "manual" when a split that had followed our command was
    changed by someone else (the room is then left alone for
    `manual_override_minutes`), "unresponsive" once when a command was
    never followed, None otherwise.
    """
    if state.cmd_on is None or state.cmd_time is None:
        return None
    if actual_on == state.cmd_on:
        state.confirmed = True
        state.unresponsive_notified = False
        return None
    if now - state.cmd_time < UNRESPONSIVE_GRACE:
        return None
    if state.confirmed:
        # It followed our command, then changed: manual action.
        set_manual_override(state, now)
        return "manual"
    if not state.unresponsive_notified:
        state.unresponsive_notified = True
        return "unresponsive"
    return None


def set_manual_override(state: RoomState, now: datetime) -> None:
    """Start a manual override: the room is left alone for
    `manual_override_minutes` (the expiry is applied in `compute_house`)."""
    state.override_mode = state.mode
    state.override_since = now
    state.cmd_on = None
    state.cmd_time = None
    state.confirmed = False
    state.last_want = None
    state.clim_cmd.clear()


def detect_manual_climate(
    cmd: ClimateCommand,
    actual_hvac: str,
    actual_temp: Optional[float],
    now: datetime,
) -> Optional[str]:
    """Watch one climate entity against the last pushed command.

    Like `detect_manual` for the power switches: returns "manual" when a
    climate that had followed our command was changed by someone else
    (setpoint or hvac mode), "unresponsive" once when a command was never
    followed, None otherwise. A None component of the command is not
    watched; an unknown actual temperature is not watched either.
    """
    if cmd.time is None:
        return None
    match = (cmd.hvac is None or actual_hvac == cmd.hvac) and (
        cmd.temp is None or actual_temp is None or actual_temp == cmd.temp
    )
    if match:
        cmd.confirmed = True
        cmd.unresponsive_notified = False
        return None
    if now - cmd.time < UNRESPONSIVE_GRACE:
        return None
    if cmd.confirmed:
        return "manual"
    if not cmd.unresponsive_notified:
        cmd.unresponsive_notified = True
        return "unresponsive"
    return None


def update_room_states(
    house: HouseDecision,
    states: dict[str, RoomState],
    boiler_heating: bool,
) -> None:
    """Fold the decision back into the runtime room states."""
    for decision in house.rooms:
        state = states.get(decision.room_id)
        if state is None:
            continue
        state.mode = decision.mode
        state.target = decision.target
        state.want_splits = decision.want_splits
        state.cooperative = decision.cooperative
        if decision.want_splits:
            state.source = SOURCE_SPLITS
        elif (
            boiler_heating
            and decision.controllable
            and decision.temp is not None
            and decision.target is not None
            and decision.temp < decision.target
        ):
            state.source = SOURCE_BOILER_SOURCE
        else:
            state.source = SOURCE_IDLE


def update_fallback(
    state: RoomState,
    decision: RoomDecision,
    settings: Settings,
    now: datetime,
) -> None:
    """Track the progress of a running split; flag the room when it stalls.

    The boiler takes over from a split that has not risen by
    PROGRESS_STEP within the fallback delay while still below its
    target; the flag clears when the target is reached (or the split
    stops).
    """
    active = bool(
        decision.splits_allowed
        and decision.want_splits
        and decision.temp is not None
        and decision.target is not None
        and decision.temp < decision.target
    )
    if not active:
        state.best_temp = None
        state.best_time = None
        state.fallback = False
        state.fallback_notify = False
        return
    assert decision.temp is not None and decision.target is not None
    if state.best_temp is None or decision.temp > state.best_temp + PROGRESS_STEP:
        state.best_temp = decision.temp
        state.best_time = now
    elif (
        not state.fallback
        and state.best_time is not None
        and now - state.best_time >= timedelta(minutes=settings.fallback_minutes)
        and decision.temp < decision.target - settings.hysteresis
    ):
        state.fallback = True


def update_learning(
    state: RoomState,
    decision: RoomDecision,
    now: datetime,
    outdoor_temp: Optional[float],
    boiler_heating: bool,
) -> bool:
    """Learn the heating rate (°C/h) of the room from heating sessions.

    Returns True when a session ended and produced (or updated) a rate:
    the caller persists the learned values.
    """
    temp = decision.temp
    target = decision.target
    heating = state.splits_on or boiler_heating
    active = bool(
        decision.controllable
        and heating
        and temp is not None
        and target is not None
        and temp < target
    )
    if active and temp is not None:
        if state.session is None:
            state.session = {
                "t0": now,
                "temp0": temp,
                "t": now,
                "temp": temp,
                "outdoor": outdoor_temp,
            }
            return False
        state.session["t"] = now
        state.session["temp"] = temp
        if now - state.session["t0"] > MAX_SESSION:
            return finalize_session(state)
        return False
    if state.session is not None:
        return finalize_session(state)
    return False


def finalize_session(state: RoomState) -> bool:
    """Fold the ongoing session into the learned rate. True when learned."""
    session = state.session
    state.session = None
    if not session:
        return False
    hours = (session["t"] - session["t0"]).total_seconds() / 3600
    rise = session["temp"] - session["temp0"]
    if hours * 60 < MIN_SESSION.total_seconds() / 60 or rise < MIN_RISE:
        return False
    sample = min(max(rise / hours, 0.1), 5.0)
    if state.rate is None:
        state.rate = sample
    else:
        state.rate = (1 - LEARNING_ALPHA) * state.rate + LEARNING_ALPHA * sample
    outdoor = session.get("outdoor")
    if outdoor is not None:
        if state.ref_outdoor is None:
            state.ref_outdoor = outdoor
        else:
            state.ref_outdoor = (
                (1 - LEARNING_ALPHA) * state.ref_outdoor + LEARNING_ALPHA * outdoor
            )
    return True
