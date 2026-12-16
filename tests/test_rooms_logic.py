"""Hybrid multi-room decision tests (no homeassistant needed)."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta

from pure_loader import load_pure, unload_pure

logic = load_pure("logic")
rooms_logic = load_pure("rooms_logic")
rooms_module = load_pure("rooms")

Settings = logic.Settings
RoomConfig = rooms_module.RoomConfig
RoomState = rooms_logic.RoomState
HouseInputs = rooms_logic.HouseInputs
compute_house = rooms_logic.compute_house
update_fallback = rooms_logic.update_fallback
detect_manual = rooms_logic.detect_manual
detect_manual_climate = rooms_logic.detect_manual_climate
ClimateCommand = rooms_logic.ClimateCommand
update_learning = rooms_logic.update_learning
update_room_states = rooms_logic.update_room_states

NOW = datetime(2026, 10, 21, 12, 0, 0)  # a Wednesday, within the day period


def settings(**kwargs) -> Settings:
    base = dict(
        outdoor_threshold=3.0,
        night_setpoint=16.0,
        away_setpoint=12.0,
        idle_setpoint=12.0,
        frost_setpoint=7.0,
        hysteresis=0.3,
        split_offset=2.0,
    )
    base.update(
        day_start_week=timedelta(hours=7),
        day_end_week=timedelta(hours=22),
        day_start_weekend=timedelta(hours=7),
        day_end_weekend=timedelta(hours=22),
    )
    base.update(kwargs)
    return Settings(**base)


def room(room_id: str, name: str, sensor: str, **kwargs) -> RoomConfig:
    return RoomConfig(id=room_id, name=name, sensor=sensor, **kwargs)


def house_inputs(**kwargs) -> HouseInputs:
    base = dict(now=NOW, outdoor_temp=8.0, away_mode=False, forced_source="auto")
    base.update(kwargs)
    return HouseInputs(**base)


def states_of(rooms, temps):
    """Room states keyed by id, with the given temperatures."""
    return {
        r.id: RoomState(r, temp=temps.get(r.id))
        for r in rooms
    }


class TestScheduleKeys(unittest.TestCase):
    def test_week_weekend_keys_are_settings_and_time_entities(self):
        const = load_pure("const")
        s = Settings()
        for key in (
            "day_start_week",
            "day_end_week",
            "day_start_weekend",
            "day_end_weekend",
        ):
            self.assertTrue(hasattr(s, key), key)
            self.assertIn(key, const.SETTING_TIMES)
        self.assertIn("return_time", const.SETTING_TIMES)


class TestHouseMode(unittest.TestCase):
    def test_day_then_night_then_away(self):
        s = settings()
        self.assertEqual(rooms_logic.house_mode(s, house_inputs()), "day")
        night = house_inputs(now=datetime(2026, 10, 21, 23, 0))
        self.assertEqual(rooms_logic.house_mode(s, night), "night")
        away = house_inputs(away_mode=True)
        self.assertEqual(rooms_logic.house_mode(s, away), "away")

    def test_weekend_window(self):
        s = settings(day_start_weekend=timedelta(hours=9), day_end_weekend=timedelta(hours=23))
        sat_early = house_inputs(now=datetime(2026, 10, 24, 8, 0))  # Saturday 08:00
        self.assertEqual(rooms_logic.house_mode(s, sat_early), "night")
        sat = house_inputs(now=datetime(2026, 10, 24, 10, 0))
        self.assertEqual(rooms_logic.house_mode(s, sat), "day")
        wed = house_inputs(now=datetime(2026, 10, 21, 10, 0))  # Wednesday: week window
        self.assertEqual(rooms_logic.house_mode(s, wed), "day")

    def test_inverted_window_is_always_night(self):
        s = settings(day_start_week=timedelta(hours=23), day_end_week=timedelta(hours=22))
        self.assertEqual(rooms_logic.house_mode(s, house_inputs()), "night")  # Wednesday
        sat = house_inputs(now=datetime(2026, 10, 24, 12, 0))  # weekend window untouched
        self.assertEqual(rooms_logic.house_mode(s, sat), "day")


class TestSplitsAllowed(unittest.TestCase):
    def test_mild_day(self):
        house = compute_house(settings(), house_inputs(), [], {})
        self.assertTrue(house.splits_allowed)

    def test_cold_outside(self):
        house = compute_house(
            settings(), house_inputs(outdoor_temp=1.0), [], {}
        )
        self.assertFalse(house.splits_allowed)

    def test_unknown_outdoor_uses_the_boiler(self):
        house = compute_house(settings(), house_inputs(outdoor_temp=None), [], {})
        self.assertFalse(house.splits_allowed)

    def test_night_and_away_block_the_splits(self):
        night = house_inputs(now=datetime(2026, 10, 21, 23, 0))
        self.assertFalse(
            compute_house(settings(), night, [], {}).splits_allowed
        )
        away = house_inputs(away_mode=True)
        self.assertFalse(
            compute_house(settings(), away, [], {}).splits_allowed
        )

    def test_manual_override(self):
        rooms = [room("s1", "Salon", "sensor.s1", target=19.5, switches=("sw1",), climates=("cl1",))]
        forced_pump = house_inputs(outdoor_temp=1.0, forced_source="heat_pump")
        self.assertTrue(
            compute_house(settings(), forced_pump, rooms, states_of(rooms, {"s1": 19.0})).splits_allowed
        )
        forced_boiler = house_inputs(forced_source="boiler")
        self.assertFalse(
            compute_house(settings(), forced_boiler, rooms, states_of(rooms, {"s1": 19.0})).splits_allowed
        )


class TestAwayHeatPump(unittest.TestCase):
    """Short absence (planned return < away_pac_max_hours): the splits
    may maintain the away setpoint; otherwise the boiler does."""

    def setUp(self):
        self.rooms = [
            room("s1", "Salon", "sensor.s1", target=19.5,
                 thermostat_room=True, switches=("sw1",), climates=("cl1",)),
        ]
        self.states = states_of(self.rooms, {"s1": 11.0})

    def test_short_absence_allows_the_pac(self):
        inputs = house_inputs(away_mode=True, away_end=NOW + timedelta(hours=6))
        house = compute_house(settings(idle_setpoint=10.0), inputs, self.rooms, self.states)
        self.assertTrue(house.splits_allowed)
        self.assertTrue(house.room("s1").splits_allowed)
        self.assertTrue(house.room("s1").want_splits)  # 11.0 < 12.0 - 0.3
        # The boiler rests at the idle setpoint, not at the away setpoint.
        self.assertEqual(house.boiler_setpoint, 10.0)

    def test_long_absence_keeps_the_boiler(self):
        inputs = house_inputs(away_mode=True, away_end=NOW + timedelta(hours=20))
        house = compute_house(settings(idle_setpoint=10.0), inputs, self.rooms, self.states)
        self.assertFalse(house.splits_allowed)
        self.assertFalse(house.room("s1").want_splits)
        self.assertEqual(house.boiler_setpoint, 12.0)  # away setpoint

    def test_open_ended_absence_keeps_the_boiler(self):
        house = compute_house(
            settings(), house_inputs(away_mode=True), self.rooms, self.states
        )
        self.assertFalse(house.splits_allowed)

    def test_boundary_is_strict(self):
        at_limit = house_inputs(away_mode=True, away_end=NOW + timedelta(hours=12))
        self.assertFalse(
            compute_house(settings(), at_limit, self.rooms, self.states).splits_allowed
        )
        just_under = house_inputs(away_mode=True, away_end=NOW + timedelta(hours=11, minutes=59))
        self.assertTrue(
            compute_house(settings(), just_under, self.rooms, self.states).splits_allowed
        )

    def test_cold_outside_blocks_the_pac_even_in_a_short_absence(self):
        inputs = house_inputs(
            away_mode=True, away_end=NOW + timedelta(hours=6), outdoor_temp=1.0
        )
        house = compute_house(settings(), inputs, self.rooms, self.states)
        self.assertFalse(house.splits_allowed)

    def test_zero_limit_disables_the_pac_in_away(self):
        inputs = house_inputs(away_mode=True, away_end=NOW + timedelta(hours=6))
        house = compute_house(
            settings(away_pac_max_hours=0.0), inputs, self.rooms, self.states
        )
        self.assertFalse(house.splits_allowed)

    def test_preheat_window_before_the_return_suspends_the_pac(self):
        """A short absence whose return is inside the pre-heating window
        (max_preheat_minutes before the return) keeps the boiler doing
        the pre-heating: the splits stay off."""
        inputs = house_inputs(away_mode=True, away_end=NOW + timedelta(minutes=30))
        house = compute_house(settings(idle_setpoint=10.0), inputs, self.rooms, self.states)
        self.assertFalse(house.splits_allowed)
        self.assertFalse(house.room("s1").splits_allowed)
        # Outside the window (earlier in the same short absence) the PAC
        # maintains the away setpoint.
        earlier = house_inputs(
            away_mode=True, away_end=NOW + timedelta(hours=6)
        )
        house = compute_house(settings(idle_setpoint=10.0), earlier, self.rooms, self.states)
        self.assertTrue(house.splits_allowed)


class TestRoomRegulation(unittest.TestCase):
    def setUp(self):
        self.rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5,
                 thermostat_room=True, switches=("sw1", "sw2"),
                 climates=("cl1", "cl2"), fans=("f1", "f2")),
            room("cleo", "Chambre de Cleo", "sensor.cleo", target=18.0,
                 switches=("sw3",), climates=("cl3",)),
        ]

    def test_split_starts_below_target_minus_hysteresis(self):
        states = states_of(self.rooms, {"salon": 19.0, "cleo": 17.8})
        states["cleo"].splits_on = False
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertFalse(house.room("cleo").want_splits)  # 17.8 > 18 - 0.3
        states["cleo"].temp = 17.5
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("cleo").want_splits)

    def test_split_stops_above_target_plus_hysteresis(self):
        states = states_of(self.rooms, {"salon": 19.0, "cleo": 18.0})
        states["cleo"].splits_on = True
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("cleo").want_splits)  # at target: keep heating
        states["cleo"].temp = 18.2  # still below target + hysteresis
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("cleo").want_splits)
        states["cleo"].temp = 18.3  # target + hysteresis: stop
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertFalse(house.room("cleo").want_splits)

    def test_follow_room_target(self):
        rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5),
            room("cuisine", "Cuisine", "sensor.cuisine", follow_room="salon"),
        ]
        states = states_of(rooms, {"salon": 19.0, "cuisine": 18.0})
        house = compute_house(settings(), house_inputs(), rooms, states)
        self.assertEqual(house.room("cuisine").target, 19.5)

    def test_sensor_unavailable_room_is_ignored(self):
        states = states_of(self.rooms, {"salon": 19.0})
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        cleo = house.room("cleo")
        self.assertFalse(cleo.controllable)
        self.assertFalse(cleo.want_splits)


class TestBoiler(unittest.TestCase):
    def setUp(self):
        self.rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5, thermostat_room=True,
                 switches=("sw1",), climates=("cl1",)),
            room("cuisine", "Cuisine", "sensor.cuisine", follow_room="salon"),
            room("bain", "Salle de bain", "sensor.bain", follow_room="salon"),
        ]

    def test_mild_day_boiler_at_rest(self):
        states = states_of(self.rooms, {"salon": 19.0, "cuisine": 19.5, "bain": 19.5})
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertFalse(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 12.0)  # idle/rest setpoint

    def test_trigger_room_raises_the_boiler_until_all_recovered(self):
        states = states_of(self.rooms, {"salon": 19.0, "cuisine": 19.0, "bain": 18.5})
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 19.5)  # highest room target
        self.assertTrue(house.trigger_demand)
        # The demand latches: cuisine warms up but bain has not.
        states["bain"].temp = 18.9
        states["cuisine"].temp = 19.4
        house = compute_house(
            settings(), house_inputs(), self.rooms, states, trigger_demand=True
        )
        self.assertTrue(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 19.5)
        # Every trigger room back above target + hysteresis: the boiler rests.
        states["bain"].temp = 19.9
        states["cuisine"].temp = 19.9
        house = compute_house(
            settings(), house_inputs(), self.rooms, states, trigger_demand=True
        )
        self.assertFalse(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 12.0)

    def test_cold_outside_boiler_follows_the_thermostat_room(self):
        states = states_of(self.rooms, {"salon": 19.0, "cuisine": 19.5, "bain": 19.5})
        house = compute_house(
            settings(), house_inputs(outdoor_temp=0.0), self.rooms, states
        )
        self.assertFalse(house.splits_allowed)
        self.assertEqual(house.boiler_setpoint, 19.5)  # normal: salon target

    def test_cold_outside_demand_raises_above_the_normal_setpoint(self):
        states = states_of(self.rooms, {"salon": 19.0, "cuisine": 18.0, "bain": 19.0})
        house = compute_house(
            settings(), house_inputs(outdoor_temp=0.0), self.rooms, states
        )
        self.assertTrue(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 19.5)  # derived from the general setpoint

    def test_unknown_outdoor_boiler_mode_trigger_rooms_demand_the_boiler(self):
        states = states_of(self.rooms, {"salon": 19.0, "cuisine": 18.0, "bain": 18.5})
        house = compute_house(
            settings(), house_inputs(outdoor_temp=None), self.rooms, states
        )
        self.assertFalse(house.splits_allowed)
        self.assertFalse(house.room("salon").want_splits)  # splits not allowed
        self.assertTrue(house.room("cuisine").boiler_trigger_cold)
        self.assertTrue(house.room("bain").boiler_trigger_cold)
        self.assertTrue(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 19.5)  # derived from the general setpoint

    def test_night_uses_the_night_setpoint(self):
        states = states_of(self.rooms, {"salon": 19.0, "cuisine": 19.0, "bain": 19.0})
        night = house_inputs(now=datetime(2026, 10, 21, 23, 0))
        house = compute_house(settings(), night, self.rooms, states)
        self.assertEqual(house.boiler_setpoint, 16.0)
        self.assertEqual(house.thermostat_room_target, 16.0)

    def test_away_uses_the_away_setpoint(self):
        states = states_of(self.rooms, {"salon": 13.0, "cuisine": 13.0, "bain": 13.0})
        house = compute_house(
            settings(), house_inputs(away_mode=True), self.rooms, states
        )
        self.assertEqual(house.boiler_setpoint, 12.0)

    def test_demand_release_is_debounced(self):
        """A sensor fluttering across the dead band cannot sawtooth the demand."""
        rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5, thermostat_room=True),
        ]
        states = states_of(rooms, {"salon": 19.2})  # in the dead band
        # A cold dip latches the demand.
        states["salon"].temp = 19.1
        house = compute_house(settings(), house_inputs(), rooms, states,
                              trigger_demand=False)
        self.assertTrue(house.boiler_demand)
        # The sensor bounces back above target + hysteresis, but the
        # debounce holds the demand for the minimum run/stop time.
        states["salon"].temp = 19.9
        house = compute_house(settings(), house_inputs(
            demand_hold_expired=False
        ), rooms, states, trigger_demand=True, demand=True)
        self.assertTrue(house.boiler_demand)
        # Once the debounce expired, the release applies.
        house = compute_house(settings(), house_inputs(
            demand_hold_expired=True
        ), rooms, states, trigger_demand=True, demand=True)
        self.assertFalse(house.boiler_demand)
        self.assertFalse(house.trigger_demand)

    def test_trigger_sensor_unavailable_keeps_the_demand(self):
        """A trigger room whose sensor is unavailable must not release the
        demand: the release list is empty and all([]) is True."""
        rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5, thermostat_room=True),
        ]
        states = states_of(rooms, {"salon": 18.0})  # cold: demand on
        house = compute_house(settings(), house_inputs(), rooms, states,
                              trigger_demand=False)
        self.assertTrue(house.boiler_demand)
        # The sensor goes unavailable: the demand stays latched.
        states["salon"].temp = None
        house = compute_house(settings(), house_inputs(), rooms, states,
                              trigger_demand=True, demand=True)
        self.assertTrue(house.trigger_demand)
        self.assertTrue(house.boiler_demand)

    def test_global_demand_min_on_min_off(self):
        """The global demand (trigger or fallback) is held for the
        minimum run/stop time in both directions: no short cycles."""
        rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5, thermostat_room=True),
        ]
        states = states_of(rooms, {"salon": 19.0})
        # A fallback demand appears: the demand switches on.
        house = compute_house(
            settings(), house_inputs(), rooms, states, fallback_demand=True
        )
        self.assertTrue(house.boiler_demand)
        # The room recovers, but the fallback clears within the debounce
        # window: the demand is held on (minimum run time).
        states["salon"].temp = 19.7
        house = compute_house(
            settings(), house_inputs(demand_hold_expired=False), rooms, states,
            fallback_demand=False, demand=True,
        )
        self.assertTrue(house.boiler_demand)
        # Once the debounce expired, the demand releases.
        house = compute_house(
            settings(), house_inputs(demand_hold_expired=True), rooms, states,
            fallback_demand=False, demand=True,
        )
        self.assertFalse(house.boiler_demand)
        # A fresh trigger within the stop window is held off (minimum
        # stop time): the salon is below target - hysteresis.
        states["salon"].temp = 19.0
        house = compute_house(
            settings(), house_inputs(demand_hold_expired=False), rooms, states,
            trigger_demand=False, demand=False,
        )
        self.assertTrue(house.trigger_demand)  # latched, but held off globally
        self.assertFalse(house.boiler_demand)

    def test_frost_floor(self):
        states = states_of(self.rooms, {"salon": 12.0, "cuisine": 12.0, "bain": 12.0})
        house = compute_house(
            settings(), house_inputs(away_mode=True), self.rooms, states
        )
        self.assertEqual(house.boiler_setpoint, 12.0)  # away 12 > frost 7
        house = compute_house(
            settings(away_setpoint=5.0), house_inputs(away_mode=True),
            self.rooms, states,
        )
        self.assertEqual(house.boiler_setpoint, 7.0)  # frost floor
        # A room at 6 C in away mode is a demand, whatever the setpoint says.
        states["cuisine"].temp = 6.0
        states["bain"].temp = 6.0
        house = compute_house(
            settings(away_setpoint=5.0), house_inputs(away_mode=True),
            self.rooms, states,
        )
        self.assertTrue(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 7.0)  # frost floor, derived from the targets


class TestSources(unittest.TestCase):
    def test_room_source_follows_splits_and_boiler(self):
        rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                      thermostat_room=True, switches=("sw1",), climates=("cl1",))]
        states = states_of(rooms, {"salon": 19.0})
        house = compute_house(settings(), house_inputs(), rooms, states)
        rooms_logic.update_room_states(house, states, boiler_heating=True)
        self.assertEqual(states["salon"].source, "splits")
        # Split stopped, boiler heating, room still below target.
        states["salon"].temp = 19.4
        states["salon"].splits_on = False
        house = compute_house(settings(), house_inputs(), rooms, states)
        rooms_logic.update_room_states(house, states, boiler_heating=True)
        self.assertEqual(states["salon"].source, "boiler")
        rooms_logic.update_room_states(house, states, boiler_heating=False)
        self.assertEqual(states["salon"].source, "idle")


class TestSolarBonus(unittest.TestCase):
    def test_surplus_hysteresis_band(self):
        s = settings(surplus_threshold=500.0)
        next_bonus = rooms_logic.next_solar_bonus
        on = dict(has_consumption_sensor=True)
        # Surplus >= +threshold: bonus on.
        self.assertTrue(next_bonus(s, 1500.0, 1000.0, False, **on))
        # Surplus between -threshold and +threshold: keep the previous state.
        self.assertTrue(next_bonus(s, 1000.0, 1000.0, True, **on))  # surplus 0
        self.assertFalse(next_bonus(s, 1000.0, 1000.0, False, **on))
        # Surplus <= -threshold: bonus off.
        self.assertFalse(next_bonus(s, 800.0, 1400.0, True, **on))

    def test_consumption_sensor_unavailable_keeps_the_previous_state(self):
        """A configured but unavailable consumption sensor means an unknown
        surplus: the previous state is kept — never a silent fallback to
        the production alone (the house may be consuming everything)."""
        s = settings(production_threshold=500.0, surplus_threshold=500.0)
        next_bonus = rooms_logic.next_solar_bonus
        on = dict(has_consumption_sensor=True)
        self.assertFalse(next_bonus(s, 3000.0, None, False, **on))
        self.assertTrue(next_bonus(s, 3000.0, None, True, **on))
        self.assertFalse(next_bonus(s, None, 100.0, False, **on))

    def test_fallback_without_consumption_sensor(self):
        s = settings(production_threshold=500.0)
        next_bonus = rooms_logic.next_solar_bonus
        band = rooms_logic.PRODUCTION_BAND_WATTS
        self.assertTrue(next_bonus(s, 650.0, None, False))
        # Hysteresis band around the threshold: no oscillation around 500 W.
        self.assertTrue(next_bonus(s, 500.0 - band / 2, None, True))
        self.assertFalse(next_bonus(s, 500.0 - band / 2, None, False))
        self.assertFalse(next_bonus(s, 500.0 - band, None, True))
        self.assertFalse(next_bonus(s, 400.0, None, True))
        # Unknown production: keep the previous state.
        self.assertTrue(next_bonus(s, None, None, True))
        self.assertFalse(next_bonus(s, None, None, False))

    def test_bonus_raises_split_room_targets_only(self):
        rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5,
                 thermostat_room=True, switches=("sw1",), climates=("cl1",)),
            room("cuisine", "Cuisine", "sensor.cuisine", follow_room="salon"),
        ]
        states = states_of(rooms, {"salon": 19.0, "cuisine": 19.5})
        inputs = house_inputs(solar_bonus_active=True)
        house = compute_house(settings(), inputs, rooms, states)
        self.assertEqual(house.room("salon").target, 20.0)  # 19.5 + 0.5
        self.assertEqual(house.room("cuisine").target, 19.5)  # no split: no bonus

    def test_no_bonus_at_night(self):
        rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5,
                 switches=("sw1",), climates=("cl1",)),
        ]
        states = states_of(rooms, {"salon": 15.0})
        night = house_inputs(now=datetime(2026, 10, 21, 23, 0),
                             solar_bonus_active=True)
        house = compute_house(settings(), night, rooms, states)
        self.assertEqual(house.room("salon").target, 16.0)  # night setpoint


class TestBoilerFallback(unittest.TestCase):
    def setUp(self):
        self.rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                           thermostat_room=True, switches=("sw1",), climates=("cl1",))]
        self.settings = settings(fallback_minutes=120)
        self.t0 = NOW

    def decision(self, states, temp):
        states["salon"].temp = temp
        states["salon"].splits_on = True
        return compute_house(self.settings, house_inputs(), self.rooms, states)

    def test_stalled_split_requests_the_boiler(self):
        states = states_of(self.rooms, {"salon": 17.0})
        # First pass: the split starts, the progress window opens.
        house = self.decision(states, 17.0)
        state = states["salon"]
        update_fallback(state, house.room("salon"), self.settings, self.t0)
        self.assertFalse(state.fallback)

        # Two hours without 0.2 C of progress and still below target.
        later = self.t0 + timedelta(minutes=121)
        house = self.decision(states, 17.1)  # less than PROGRESS_STEP
        update_fallback(state, house.room("salon"), self.settings, later)
        self.assertTrue(state.fallback)

        # The boiler demand includes the fallback rooms.
        house = compute_house(
            self.settings, house_inputs(), self.rooms, states,
            fallback_demand=state.fallback,
        )
        self.assertTrue(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, 19.5)  # highest room target

    def test_progress_resets_the_window(self):
        states = states_of(self.rooms, {"salon": 17.0})
        house = self.decision(states, 17.0)
        state = states["salon"]
        update_fallback(state, house.room("salon"), self.settings, self.t0)
        later = self.t0 + timedelta(minutes=90)
        house = self.decision(states, 17.5)  # real progress
        update_fallback(state, house.room("salon"), self.settings, later)
        self.assertFalse(state.fallback)
        # The window restarted at the last progress.
        even_later = later + timedelta(minutes=100)
        house = self.decision(states, 17.6)
        update_fallback(state, house.room("salon"), self.settings, even_later)
        self.assertFalse(state.fallback)

    def test_target_reached_clears_the_fallback(self):
        states = states_of(self.rooms, {"salon": 17.0})
        house = self.decision(states, 17.0)
        state = states["salon"]
        state.fallback = True
        state.fallback_notify = True
        house = self.decision(states, 19.5)  # target reached
        update_fallback(state, house.room("salon"), self.settings, self.t0)
        self.assertFalse(state.fallback)
        self.assertFalse(state.fallback_notify)

    def test_no_fallback_when_the_split_is_not_running(self):
        states = states_of(self.rooms, {"salon": 17.0})
        states["salon"].splits_on = False
        house = compute_house(self.settings, house_inputs(), self.rooms, states)
        state = states["salon"]
        update_fallback(state, house.room("salon"), self.settings,
                        self.t0 + timedelta(minutes=200))
        self.assertFalse(state.fallback)


class TestManualOverride(unittest.TestCase):
    def setUp(self):
        self.rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                           thermostat_room=True, switches=("sw1",), climates=("cl1",))]
        self.state = states_of(self.rooms, {"salon": 17.0})["salon"]
        self.now = NOW

    def test_followed_command_is_confirmed(self):
        self.state.cmd_on = True
        self.state.cmd_time = self.now
        event = detect_manual(self.state, True, self.now + timedelta(minutes=3))
        self.assertIsNone(event)
        self.assertTrue(self.state.confirmed)

    def test_change_after_confirmation_is_manual(self):
        self.state.cmd_on = True
        self.state.cmd_time = self.now
        self.state.confirmed = True
        later = self.now + timedelta(minutes=10)
        event = detect_manual(self.state, False, later)
        self.assertEqual(event, "manual")
        self.assertEqual(self.state.override_mode, "day")
        self.assertIsNone(self.state.cmd_on)
        self.assertFalse(self.state.confirmed)

    def test_command_never_followed_is_unresponsive_once(self):
        self.state.cmd_on = True
        self.state.cmd_time = self.now
        later = self.now + timedelta(minutes=3)
        self.assertEqual(detect_manual(self.state, False, later), "unresponsive")
        self.assertIsNone(detect_manual(self.state, False, later + timedelta(minutes=1)))

    def test_left_alone_room_stays_left_alone_across_a_mode_transition(self):
        # The override started 30 min before night.
        self.state.override_mode = "day"
        self.state.override_since = datetime(2026, 10, 21, 22, 30)
        house = compute_house(settings(), house_inputs(), self.rooms,
                              {"salon": self.state})
        decision = house.room("salon")
        self.assertTrue(decision.left_alone)
        self.assertFalse(decision.want_splits)

        # Night comes: the override lasts its configured duration, it is
        # not cleared by the mode transition.
        night = house_inputs(now=datetime(2026, 10, 21, 23, 0))
        house = compute_house(settings(), night, self.rooms, {"salon": self.state})
        decision = house.room("salon")
        self.assertTrue(decision.left_alone)
        self.assertFalse(decision.splits_allowed)
        self.assertEqual(self.state.override_mode, "day")

    def test_override_expires_after_manual_override_minutes(self):
        s = settings(manual_override_minutes=180)
        self.state.override_mode = "day"
        self.state.override_since = self.now - timedelta(minutes=179)
        house = compute_house(s, house_inputs(), self.rooms, {"salon": self.state})
        self.assertTrue(house.room("salon").left_alone)
        self.assertEqual(self.state.override_mode, "day")

        # 181 minutes later: the override is over, the room is driven again.
        self.state.override_since = self.now - timedelta(minutes=181)
        late = house_inputs(now=self.now + timedelta(minutes=181))
        house = compute_house(s, late, self.rooms, {"salon": self.state})
        self.assertFalse(house.room("salon").left_alone)
        self.assertIsNone(self.state.override_mode)
        self.assertIsNone(self.state.override_since)
        self.assertIsNone(self.state.cmd_on)
        self.assertIsNone(self.state.last_want)

    def test_detect_manual_climate_followed_command_is_confirmed(self):
        cmd = ClimateCommand(hvac="heat", temp=21.5, time=self.now)
        event = detect_manual_climate(cmd, "heat", 21.5, self.now + timedelta(minutes=3))
        self.assertIsNone(event)
        self.assertTrue(cmd.confirmed)

    def test_detect_manual_climate_change_after_confirmation_is_manual(self):
        cmd = ClimateCommand(hvac="heat", temp=21.5, time=self.now, confirmed=True)
        later = self.now + timedelta(minutes=10)
        # The setpoint of the split was changed by hand.
        self.assertEqual(detect_manual_climate(cmd, "heat", 23.0, later), "manual")
        # ... or its hvac mode.
        cmd = ClimateCommand(hvac="heat", temp=21.5, time=self.now, confirmed=True)
        self.assertEqual(detect_manual_climate(cmd, "off", 21.5, later), "manual")

    def test_detect_manual_climate_command_never_followed_is_unresponsive_once(self):
        cmd = ClimateCommand(hvac="heat", temp=21.5, time=self.now)
        later = self.now + timedelta(minutes=3)
        self.assertEqual(detect_manual_climate(cmd, "off", 21.5, later), "unresponsive")
        self.assertIsNone(
            detect_manual_climate(cmd, "off", 21.5, later + timedelta(minutes=1))
        )

    def test_detect_manual_climate_unwatched_hvac_is_not_manual(self):
        # After a power cut the hvac mode is not watched (it may drop to
        # off by itself); only the setpoint is.
        cmd = ClimateCommand(hvac=None, temp=21.5, time=self.now, confirmed=True)
        later = self.now + timedelta(minutes=10)
        self.assertIsNone(detect_manual_climate(cmd, "off", 21.5, later))
        self.assertEqual(detect_manual_climate(cmd, "off", 23.0, later), "manual")


class TestMinCycle(unittest.TestCase):
    def setUp(self):
        self.rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                           thermostat_room=True, switches=("sw1",), climates=("cl1",))]

    def test_recent_change_keeps_the_split_in_its_current_state(self):
        s = settings(min_cycle_minutes=5)
        # Split running since a minute, room now at target: keep it on.
        states = states_of(self.rooms, {"salon": 19.6})
        states["salon"].splits_on = True
        states["salon"].last_change = NOW - timedelta(minutes=1)
        house = compute_house(s, house_inputs(), self.rooms, states)
        self.assertTrue(house.room("salon").want_splits)

        # Split stopped a minute ago, room cold: keep it off.
        states["salon"].splits_on = False
        states["salon"].temp = 18.0
        house = compute_house(s, house_inputs(), self.rooms, states)
        self.assertFalse(house.room("salon").want_splits)

    def test_change_after_the_minimum_time_is_applied(self):
        s = settings(min_cycle_minutes=5)
        states = states_of(self.rooms, {"salon": 20.0})  # above target + hysteresis
        states["salon"].splits_on = True
        states["salon"].last_change = NOW - timedelta(minutes=6)
        house = compute_house(s, house_inputs(), self.rooms, states)
        self.assertFalse(house.room("salon").want_splits)

    def test_forced_stop_ignores_the_minimum_time(self):
        s = settings(min_cycle_minutes=60)
        states = states_of(self.rooms, {"salon": 17.0})
        states["salon"].splits_on = True
        states["salon"].last_change = NOW - timedelta(minutes=1)
        cold = house_inputs(outdoor_temp=0.0)
        house = compute_house(s, cold, self.rooms, states)
        self.assertFalse(house.room("salon").splits_allowed)
        self.assertFalse(house.room("salon").want_splits)

    def test_zero_minimum_time_changes_immediately(self):
        s = settings(min_cycle_minutes=0)
        states = states_of(self.rooms, {"salon": 20.0})  # above target + hysteresis
        states["salon"].splits_on = True
        states["salon"].last_change = NOW
        house = compute_house(s, house_inputs(), self.rooms, states)
        self.assertFalse(house.room("salon").want_splits)


class TestWindowCutoff(unittest.TestCase):
    def setUp(self):
        self.rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                           thermostat_room=True, switches=("sw1",), climates=("cl1",))]
        self.settings = settings(min_cycle_minutes=5)

    def compute(self, temp=18.0, splits_on=False, window_open=False,
                now=NOW, last_change=None):
        states = states_of(self.rooms, {"salon": temp})
        state = states["salon"]
        state.splits_on = splits_on
        state.window_open = window_open
        if last_change is not None:
            state.last_change = last_change
        house = compute_house(
            self.settings, house_inputs(now=now), self.rooms, states
        )
        return house.room("salon"), state

    def test_open_window_stops_a_running_split_immediately(self):
        # The split started a minute ago: the minimum run time would
        # normally hold it on, the window cutoff stops it at once.
        decision, _ = self.compute(temp=18.0, splits_on=True, window_open=True,
                                   last_change=NOW - timedelta(minutes=1))
        self.assertTrue(decision.window_open)
        self.assertTrue(decision.window_blocked)
        self.assertFalse(decision.splits_allowed)
        self.assertFalse(decision.want_splits)

    def test_open_window_blocks_the_start_below_target(self):
        decision, _ = self.compute(temp=18.0, splits_on=False, window_open=True)
        self.assertTrue(decision.window_blocked)
        self.assertFalse(decision.want_splits)

    def test_no_window_no_block(self):
        decision, _ = self.compute(temp=18.0, splits_on=False)
        self.assertFalse(decision.window_open)
        self.assertFalse(decision.window_blocked)
        self.assertTrue(decision.want_splits)

    def test_restart_is_delayed_one_minute_after_closing(self):
        states = states_of(self.rooms, {"salon": 18.0})
        state = states["salon"]
        # The window is open at NOW.
        state.window_open = True
        house = compute_house(self.settings, house_inputs(now=NOW), self.rooms, states)
        self.assertFalse(house.room("salon").want_splits)
        # It closes 30 s later: still blocked (the restart delay runs
        # from the closing, detected on this pass).
        closed_at = NOW + timedelta(seconds=30)
        state.window_open = False
        house = compute_house(
            self.settings, house_inputs(now=closed_at), self.rooms, states
        )
        decision = house.room("salon")
        self.assertFalse(decision.window_open)
        self.assertTrue(decision.window_blocked)
        self.assertFalse(decision.want_splits)
        # One minute after closing: the splits may restart.
        house = compute_house(
            self.settings,
            house_inputs(now=closed_at + timedelta(seconds=61)),
            self.rooms,
            states,
        )
        decision = house.room("salon")
        self.assertFalse(decision.window_blocked)
        self.assertTrue(decision.want_splits)

    def test_restart_still_respects_the_min_cycle(self):
        states = states_of(self.rooms, {"salon": 18.0})
        state = states["salon"]
        state.window_open = True
        compute_house(self.settings, house_inputs(now=NOW), self.rooms, states)
        # Closed 30 s later; the restart delay passed 61 s after that.
        closed_at = NOW + timedelta(seconds=30)
        state.window_open = False
        now = closed_at + timedelta(seconds=61)
        compute_house(self.settings, house_inputs(now=closed_at), self.rooms, states)
        # The split stopped a minute ago: the minimum stop time holds it off.
        state.splits_on = False
        state.last_change = now - timedelta(minutes=1)
        house = compute_house(
            self.settings, house_inputs(now=now), self.rooms, states
        )
        self.assertFalse(house.room("salon").window_blocked)
        self.assertFalse(house.room("salon").want_splits)
        # The minimum stop time passed: the split restarts.
        state.last_change = now - timedelta(minutes=6)
        house = compute_house(
            self.settings, house_inputs(now=now), self.rooms, states
        )
        self.assertTrue(house.room("salon").want_splits)

    def test_window_blocks_the_pac_preheating(self):
        rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                      thermostat_room=True, switches=("sw1",), climates=("cl1",),
                      preheat_with_splits=True)]
        s = settings(min_cycle_minutes=5, initial_preheat_minutes=90)
        states = states_of(rooms, {"salon": 17.0})
        states["salon"].window_open = True
        # 05:45, day at 07:00, 90 min pre-heating: the window is open.
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 45))
        house = compute_house(s, inputs, rooms, states)
        decision = house.room("salon")
        self.assertTrue(decision.preheating)
        self.assertTrue(decision.window_blocked)
        self.assertFalse(decision.splits_allowed)
        self.assertFalse(decision.want_splits)

    def test_window_does_not_affect_boiler_trigger_rooms(self):
        # Rooms without splits are not concerned: the window only stops
        # the splits, the boiler may still be requested.
        rooms = [room("cuisine", "Cuisine", "sensor.cuisine", target=19.5)]
        states = states_of(rooms, {"cuisine": 17.0})
        states["cuisine"].window_open = True
        house = compute_house(self.settings, house_inputs(), rooms, states)
        decision = house.room("cuisine")
        self.assertTrue(decision.window_blocked)
        self.assertTrue(decision.boiler_trigger_cold)
        self.assertFalse(decision.want_splits)


class TestSplitBlock(unittest.TestCase):
    """The per-room button: a timed split block prohibits the room's
    splits until it expires, like the window cutoff but time-based."""

    def setUp(self):
        self.rooms = [room("chambre", "Chambre parentale", "sensor.chambre", target=19.5,
                           thermostat_room=True, switches=("sw1",), climates=("cl1",))]
        self.settings = settings(min_cycle_minutes=5)

    def compute(self, temp=18.0, splits_on=False, block_until=None,
                now=NOW, last_change=None):
        states = states_of(self.rooms, {"chambre": temp})
        state = states["chambre"]
        state.splits_on = splits_on
        state.block_until = block_until
        if last_change is not None:
            state.last_change = last_change
        house = compute_house(
            self.settings, house_inputs(now=now), self.rooms, states
        )
        return house.room("chambre"), state

    def test_active_block_stops_a_running_split_immediately(self):
        # The split started a minute ago: the minimum run time would
        # normally hold it on, the block stops it at once.
        decision, _ = self.compute(temp=18.0, splits_on=True,
                                   block_until=NOW + timedelta(minutes=30),
                                   last_change=NOW - timedelta(minutes=1))
        self.assertTrue(decision.time_blocked)
        self.assertTrue(decision.blocked)
        self.assertFalse(decision.window_blocked)
        self.assertFalse(decision.splits_allowed)
        self.assertFalse(decision.want_splits)

    def test_active_block_blocks_the_start_below_target(self):
        decision, _ = self.compute(temp=18.0, block_until=NOW + timedelta(minutes=59))
        self.assertTrue(decision.blocked)
        self.assertFalse(decision.want_splits)

    def test_no_block_no_blocked(self):
        decision, _ = self.compute(temp=18.0, splits_on=False)
        self.assertFalse(decision.time_blocked)
        self.assertFalse(decision.blocked)
        self.assertTrue(decision.want_splits)

    def test_expired_block_is_cleared_and_the_split_may_run(self):
        decision, state = self.compute(temp=18.0, block_until=NOW - timedelta(minutes=1))
        self.assertFalse(decision.time_blocked)
        self.assertFalse(decision.blocked)
        self.assertIsNone(state.block_until)  # cleared once expired
        self.assertTrue(decision.want_splits)

    def test_restart_after_expiry_still_respects_the_min_cycle(self):
        states = states_of(self.rooms, {"chambre": 18.0})
        state = states["chambre"]
        state.block_until = NOW + timedelta(minutes=30)
        house = compute_house(self.settings, house_inputs(now=NOW), self.rooms, states)
        self.assertFalse(house.room("chambre").want_splits)
        # The block expires 31 min later; the split was cut 1 min before:
        # the minimum stop time still holds it off.
        later = NOW + timedelta(minutes=31)
        state.splits_on = False
        state.last_change = later - timedelta(minutes=1)
        house = compute_house(
            self.settings, house_inputs(now=later), self.rooms, states
        )
        decision = house.room("chambre")
        self.assertFalse(decision.blocked)
        self.assertFalse(decision.want_splits)
        # The minimum stop time passed: the split restarts.
        state.last_change = later - timedelta(minutes=6)
        house = compute_house(
            self.settings, house_inputs(now=later), self.rooms, states
        )
        self.assertTrue(house.room("chambre").want_splits)

    def test_block_blocks_the_pac_preheating(self):
        rooms = [room("chambre", "Chambre parentale", "sensor.chambre", target=19.5,
                      thermostat_room=True, switches=("sw1",), climates=("cl1",),
                      preheat_with_splits=True)]
        s = settings(min_cycle_minutes=5, initial_preheat_minutes=90)
        states = states_of(rooms, {"chambre": 17.0})
        states["chambre"].block_until = datetime(2026, 10, 21, 6, 15)
        # 05:45, day at 07:00, 90 min pre-heating: the block is active.
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 45))
        house = compute_house(s, inputs, rooms, states)
        decision = house.room("chambre")
        self.assertTrue(decision.preheating)
        self.assertTrue(decision.blocked)
        self.assertFalse(decision.splits_allowed)
        self.assertFalse(decision.want_splits)

    def test_block_does_not_affect_boiler_trigger_rooms(self):
        # Rooms without splits are not concerned: the block only stops
        # the splits, the boiler may still be requested.
        rooms = [room("cuisine", "Cuisine", "sensor.cuisine", target=19.5)]
        states = states_of(rooms, {"cuisine": 17.0})
        states["cuisine"].block_until = NOW + timedelta(minutes=30)
        house = compute_house(self.settings, house_inputs(), rooms, states)
        decision = house.room("cuisine")
        self.assertTrue(decision.time_blocked)
        self.assertTrue(decision.boiler_trigger_cold)
        self.assertFalse(decision.want_splits)

    def test_blocked_room_never_joins_the_compressor(self):
        # c1 requests heat on the shared compressor, c2 is in the
        # hysteresis band but its block is active: it does not join.
        rooms = [
            room("c1", "Chambre 1", "sensor.c1", target=19.0,
                 switches=("sw1",), climates=("cl1",), compressor="pac"),
            room("c2", "Chambre 2", "sensor.c2", target=19.0,
                 switches=("sw2",), climates=("cl2",), compressor="pac"),
        ]
        states = states_of(rooms, {"c1": 18.0, "c2": 18.8})
        states["c2"].block_until = NOW + timedelta(minutes=30)
        house = compute_house(settings(), house_inputs(), rooms, states)
        self.assertTrue(house.room("c1").want_splits)
        self.assertFalse(house.room("c2").cooperative)
        self.assertFalse(house.room("c2").want_splits)
        self.assertTrue(house.room("c2").blocked)


class TestLearning(unittest.TestCase):
    def setUp(self):
        self.rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                           thermostat_room=True, switches=("sw1",), climates=("cl1",))]
        self.state = states_of(self.rooms, {"salon": 17.0})["salon"]
        self.settings = settings()

    def decision(self, temp, splits_on=True):
        self.state.temp = temp
        self.state.splits_on = splits_on
        house = compute_house(self.settings, house_inputs(), self.rooms,
                              {"salon": self.state})
        return house.room("salon")

    def test_session_produces_a_rate(self):
        decision = self.decision(17.0)
        update_learning(self.state, decision, NOW, 5.0, False)
        self.assertIsNotNone(self.state.session)

        # The room warms up over an hour, then the session ends.
        later = NOW + timedelta(hours=1)
        decision = self.decision(18.4)
        learned = update_learning(self.state, decision, later, 5.0, False)
        self.assertFalse(learned)  # session still ongoing
        # Heating stops: the session is finalized.
        decision = self.decision(18.5, splits_on=False)
        learned = update_learning(self.state, decision, later, 5.0, False)
        self.assertTrue(learned)
        self.assertAlmostEqual(self.state.rate, 1.4, places=3)
        self.assertEqual(self.state.ref_outdoor, 5.0)

    def test_short_session_is_ignored(self):
        decision = self.decision(17.0)
        update_learning(self.state, decision, NOW, 5.0, False)
        later = NOW + timedelta(minutes=10)  # below the minimum
        decision = self.decision(17.6, splits_on=False)
        learned = update_learning(self.state, decision, later, 5.0, False)
        self.assertFalse(learned)
        self.assertIsNone(self.state.rate)

    def test_rate_is_smoothed(self):
        self.state.rate = 1.0
        self.state.session = {
            "t0": NOW, "temp0": 17.0, "t": NOW + timedelta(hours=1),
            "temp": 19.0, "outdoor": 5.0,
        }
        # Finalize directly: a 2 C/h sample with alpha 0.3.
        learned = rooms_logic.finalize_session(self.state)
        self.assertTrue(learned)
        self.assertAlmostEqual(self.state.rate, 1.0 * 0.7 + 2.0 * 0.3, places=3)
        self.assertAlmostEqual(self.state.ref_outdoor, 5.0, places=3)


class TestPreheat(unittest.TestCase):
    def setUp(self):
        self.rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                           thermostat_room=True, switches=("sw1",), climates=("cl1",))]

    def test_fixed_duration_until_a_rate_is_learned(self):
        s = settings(initial_preheat_minutes=60, max_preheat_minutes=180)
        state = states_of(self.rooms, {"salon": 17.0})["salon"]
        minutes = rooms_logic.preheat_duration(s, state, 19.5, None)
        self.assertEqual(minutes, 60)

    def test_learned_rate_gives_the_duration(self):
        s = settings(initial_preheat_minutes=60, max_preheat_minutes=180)
        state = states_of(self.rooms, {"salon": 17.0})["salon"]
        state.rate = 1.0  # 1 C/h: 2.5 C gap -> 150 min
        state.ref_outdoor = 5.0
        minutes = rooms_logic.preheat_duration(s, state, 19.5, None)
        self.assertAlmostEqual(minutes, 150.0, places=3)

    def test_weather_factor_extends_the_duration_when_colder(self):
        s = settings(initial_preheat_minutes=60, max_preheat_minutes=1000)
        state = states_of(self.rooms, {"salon": 17.0})["salon"]
        state.rate = 1.0
        state.ref_outdoor = 5.0
        # Forecast 10 C colder than when the rate was learned: +30 %.
        minutes = rooms_logic.preheat_duration(s, state, 19.5, -5.0)
        self.assertAlmostEqual(minutes, 150.0 * 1.3, places=3)
        # ...but the factor is clamped.
        minutes = rooms_logic.preheat_duration(s, state, 19.5, -100.0)
        self.assertAlmostEqual(minutes, 150.0 * rooms_logic.WEATHER_FACTOR_MAX, places=3)

    def test_duration_is_capped(self):
        s = settings(initial_preheat_minutes=60, max_preheat_minutes=100)
        state = states_of(self.rooms, {"salon": 10.0})["salon"]
        state.rate = 0.1
        minutes = rooms_logic.preheat_duration(s, state, 19.5, None)
        self.assertEqual(minutes, 100)

    def test_preheat_before_the_day_period(self):
        s = settings(initial_preheat_minutes=60)
        state = states_of(self.rooms, {"salon": 17.0})["salon"]
        # 05:00, day starts at 07:00, 60 min of pre-heating: not yet.
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 0))
        active, start = rooms_logic.preheat_window(s, inputs, 60, "night")
        self.assertFalse(active)
        # 06:15: pre-heating.
        inputs = house_inputs(now=datetime(2026, 10, 21, 6, 15))
        active, start = rooms_logic.preheat_window(s, inputs, 60, "night")
        self.assertTrue(active)
        self.assertEqual(start, datetime(2026, 10, 21, 6, 0))

    def test_preheat_targets_the_next_weekend_window(self):
        s = settings(
            initial_preheat_minutes=60,
            day_start_weekend=timedelta(hours=9),
            day_end_weekend=timedelta(hours=23),
        )
        # Friday 23:30: the next day period starts Saturday 09:00.
        inputs = house_inputs(now=datetime(2026, 10, 23, 23, 30))
        active, start = rooms_logic.preheat_window(s, inputs, 60, "night")
        self.assertFalse(active)
        # Saturday 08:15: pre-heating towards 09:00.
        inputs = house_inputs(now=datetime(2026, 10, 24, 8, 15))
        active, start = rooms_logic.preheat_window(s, inputs, 60, "night")
        self.assertTrue(active)
        self.assertEqual(start, datetime(2026, 10, 24, 8, 0))

    def test_no_preheat_without_any_valid_window(self):
        s = settings(
            day_start_week=timedelta(hours=23),
            day_end_week=timedelta(hours=22),
            day_start_weekend=timedelta(hours=23),
            day_end_weekend=timedelta(hours=22),
        )
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 0))
        active, start = rooms_logic.preheat_window(s, inputs, 60, "night")
        self.assertFalse(active)
        self.assertIsNone(start)

    def test_preheat_before_the_planned_return(self):
        s = settings(initial_preheat_minutes=60)
        inputs = house_inputs(
            now=datetime(2026, 10, 21, 16, 0),
            away_mode=True,
            away_end=datetime(2026, 10, 21, 17, 0),
        )
        active, start = rooms_logic.preheat_window(s, inputs, 60, "away")
        self.assertTrue(active)
        self.assertEqual(start, datetime(2026, 10, 21, 16, 0))
        # No planned return: no pre-heating.
        inputs = house_inputs(now=datetime(2026, 10, 21, 16, 0), away_mode=True)
        active, start = rooms_logic.preheat_window(s, inputs, 60, "away")
        self.assertFalse(active)

    def test_preheating_room_switches_to_day_early(self):
        s = settings(initial_preheat_minutes=90)
        states = states_of(self.rooms, {"salon": 17.0})
        # 05:45, day at 07:00, 90 min pre-heating: the room is "day".
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 45))
        house = compute_house(s, inputs, self.rooms, states)
        decision = house.room("salon")
        self.assertTrue(decision.preheating)
        self.assertEqual(decision.target, 19.5)  # day target, not night 16
        self.assertEqual(states["salon"].next_preheat,
                         datetime(2026, 10, 21, 5, 30))
        # The splits never run while pre-heating: the boiler does it.
        self.assertFalse(decision.splits_allowed)
        self.assertFalse(decision.want_splits)
        self.assertFalse(house.splits_allowed)
        self.assertEqual(house.mode, "night")
        # The boiler follows the thermostat room's day target, whether
        # the night is mild or cold.
        self.assertEqual(house.boiler_setpoint, 19.5)

        cold = house_inputs(now=datetime(2026, 10, 21, 5, 45), outdoor_temp=0.0)
        house = compute_house(s, cold, self.rooms, states)
        self.assertEqual(house.boiler_setpoint, 19.5)

    def test_preheat_with_splits_opt_in_runs_the_splits(self):
        """A room opted in pre-heats with its splits (the PAC)."""
        rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                      thermostat_room=True, switches=("sw1",), climates=("cl1",),
                      preheat_with_splits=True)]
        s = settings(initial_preheat_minutes=90)
        states = states_of(rooms, {"salon": 17.0})
        # 05:45, day at 07:00, 90 min pre-heating: the window is open.
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 45))
        house = compute_house(s, inputs, rooms, states)
        decision = house.room("salon")
        self.assertTrue(decision.preheating)
        self.assertTrue(decision.splits_allowed)
        self.assertTrue(decision.want_splits)
        # The house is in splits mode, and the thermostat room pre-heats
        # with the PAC: the boiler rests at the idle setpoint.
        self.assertTrue(house.splits_allowed)
        self.assertEqual(house.boiler_setpoint, 12.0)

    def test_preheat_with_splits_before_the_planned_return(self):
        rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                      thermostat_room=True, switches=("sw1",), climates=("cl1",),
                      preheat_with_splits=True)]
        s = settings(initial_preheat_minutes=60)
        states = states_of(rooms, {"salon": 17.0})
        inputs = house_inputs(
            now=datetime(2026, 10, 21, 16, 30),
            away_mode=True,
            away_end=datetime(2026, 10, 21, 17, 0),
        )
        house = compute_house(s, inputs, rooms, states)
        decision = house.room("salon")
        self.assertTrue(decision.preheating)
        self.assertTrue(decision.splits_allowed)
        self.assertTrue(house.splits_allowed)
        self.assertEqual(house.boiler_setpoint, 12.0)

    def test_preheat_with_splits_blocked_when_cold(self):
        """The outdoor threshold still applies during a PAC pre-heating."""
        rooms = [room("salon", "Salon", "sensor.salon", target=19.5,
                      thermostat_room=True, switches=("sw1",), climates=("cl1",),
                      preheat_with_splits=True)]
        s = settings(initial_preheat_minutes=90)
        states = states_of(rooms, {"salon": 17.0})
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 45), outdoor_temp=0.0)
        house = compute_house(s, inputs, rooms, states)
        decision = house.room("salon")
        self.assertTrue(decision.preheating)
        self.assertFalse(decision.splits_allowed)
        self.assertFalse(decision.want_splits)
        self.assertFalse(house.splits_allowed)
        # The boiler does the pre-heating, at the thermostat room's target.
        self.assertEqual(house.boiler_setpoint, 19.5)

    def test_preheat_with_splits_in_one_room_keeps_the_boiler_for_the_others(self):
        """Only the opted-in room uses the PAC; when the thermostat room did
        not opt in, the boiler still does the pre-heating."""
        rooms = [
            room("salon", "Salon", "sensor.salon", target=19.5,
                 thermostat_room=True, switches=("sw1",), climates=("cl1",)),
            room("cleo", "Chambre de Cleo", "sensor.cleo", target=18.0,
                 switches=("sw3",), climates=("cl3",), preheat_with_splits=True),
        ]
        s = settings(initial_preheat_minutes=90)
        states = states_of(rooms, {"salon": 17.0, "cleo": 16.5})
        inputs = house_inputs(now=datetime(2026, 10, 21, 5, 45))
        house = compute_house(s, inputs, rooms, states)
        self.assertTrue(house.room("salon").preheating)
        self.assertFalse(house.room("salon").splits_allowed)
        self.assertTrue(house.room("cleo").splits_allowed)
        self.assertTrue(house.room("cleo").want_splits)
        # The PAC is in use: the house is in splits mode...
        self.assertTrue(house.splits_allowed)
        # ...but the thermostat room did not opt in: the boiler does the
        # pre-heating at the thermostat room's day target.
        self.assertEqual(house.boiler_setpoint, 19.5)


class TestCompressorCooperation(unittest.TestCase):
    """Multi-split: rooms sharing a compressor join a running cycle."""

    def setUp(self):
        self.rooms = [
            room("c1", "Chambre 1", "sensor.c1", target=19.0,
                 switches=("sw1",), climates=("cl1",), compressor="pac"),
            room("c2", "Chambre 2", "sensor.c2", target=19.0,
                 switches=("sw2",), climates=("cl2",), compressor="pac"),
            room("c3", "Chambre 3", "sensor.c3", target=19.0,
                 switches=("sw3",), climates=("cl3",), compressor="pac"),
            room("salon", "Salon", "sensor.salon", target=20.0,
                 switches=("sw0",), climates=("cl0",)),  # no compressor
        ]
        self.temps = {"c1": 19.0, "c2": 19.0, "c3": 19.0, "salon": 20.0}

    def states(self, **temps):
        merged = {**self.temps, **temps}
        return states_of(self.rooms, merged)

    def test_room_in_the_hysteresis_band_joins_a_running_compressor(self):
        states = self.states(c1=18.0, c2=18.8, c3=19.4)  # c1 requests, c2 in band
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c1").want_splits)
        self.assertFalse(house.room("c1").cooperative)
        self.assertTrue(house.room("c2").want_splits)
        self.assertTrue(house.room("c2").cooperative)
        # c3 is above target + hysteresis: outside the band, it does not join.
        self.assertFalse(house.room("c3").want_splits)
        self.assertFalse(house.room("c3").cooperative)
        # The salon has no compressor: it never joins.
        self.assertFalse(house.room("salon").want_splits)

    def test_room_below_the_band_is_a_requester_not_a_helper(self):
        states = self.states(c1=18.0, c2=18.5)  # 18.5 < 19 - 0.3
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c2").want_splits)
        self.assertFalse(house.room("c2").cooperative)

    def test_no_compressor_running_no_cooperation(self):
        # Every room in the band, none below it: nothing runs, nothing joins.
        states = self.states(c1=18.8, c2=18.9, c3=18.7)
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        for room_id in ("c1", "c2", "c3"):
            self.assertFalse(house.room(room_id).want_splits)
            self.assertFalse(house.room(room_id).cooperative)

    def test_other_compressors_do_not_cooperate(self):
        rooms = [
            room("c1", "Chambre 1", "sensor.c1", target=19.0,
                 switches=("sw1",), climates=("cl1",), compressor="pac1"),
            room("c2", "Chambre 2", "sensor.c2", target=19.0,
                 switches=("sw2",), climates=("cl2",), compressor="pac2"),
        ]
        states = states_of(rooms, {"c1": 18.0, "c2": 18.8})
        house = compute_house(settings(), house_inputs(), rooms, states)
        self.assertTrue(house.room("c1").want_splits)
        self.assertFalse(house.room("c2").want_splits)
        self.assertFalse(house.room("c2").cooperative)

    def test_window_open_room_never_joins(self):
        states = self.states(c1=18.0, c2=18.8)
        states["c2"].window_open = True
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c1").want_splits)
        self.assertFalse(house.room("c2").want_splits)
        self.assertFalse(house.room("c2").cooperative)

    def test_left_alone_room_never_joins(self):
        states = self.states(c1=18.0, c2=18.8)
        states["c2"].override_mode = "day"  # manual override in day mode
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c2").left_alone)
        self.assertFalse(house.room("c2").want_splits)

    def test_uncontrollable_room_never_joins(self):
        states = self.states(c1=18.0)
        states["c2"].temp = None  # sensor unavailable
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertFalse(house.room("c2").controllable)
        self.assertFalse(house.room("c2").want_splits)

    def test_no_cooperation_when_the_splits_are_not_allowed(self):
        # Night: the splits are off, no cooperation even in the band.
        night = house_inputs(now=datetime(2026, 10, 21, 23, 0))
        states = self.states(c1=18.0, c2=18.8)
        house = compute_house(settings(), night, self.rooms, states)
        self.assertFalse(house.room("c1").splits_allowed)
        self.assertFalse(house.room("c1").want_splits)
        self.assertFalse(house.room("c2").want_splits)
        self.assertFalse(house.room("c2").cooperative)

    def test_min_cycle_blocks_the_join(self):
        s = settings(min_cycle_minutes=5)
        states = self.states(c1=18.0, c2=18.8)
        states["c2"].last_change = NOW - timedelta(minutes=1)  # just switched
        house = compute_house(s, house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c1").want_splits)
        self.assertFalse(house.room("c2").want_splits)
        self.assertFalse(house.room("c2").cooperative)

    def test_held_room_stops_with_the_requester(self):
        states = self.states(c1=18.0, c2=18.8)
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        update_room_states(house, states, boiler_heating=False)
        self.assertTrue(states["c2"].cooperative)
        # Next pass: c1 is above target + hysteresis and stopped, c2 is
        # still on and in the band, its last change is old enough.
        states["c1"].temp = 19.4
        states["c1"].splits_on = False
        states["c2"].splits_on = True
        states["c2"].last_change = NOW - timedelta(minutes=10)
        house = compute_house(settings(min_cycle_minutes=5), house_inputs(), self.rooms, states)
        self.assertFalse(house.room("c1").want_splits)
        self.assertFalse(house.room("c2").want_splits)  # stops with c1
        self.assertFalse(house.room("c2").cooperative)

    def test_held_room_kept_on_by_the_min_cycle(self):
        states = self.states(c1=18.0, c2=18.8)
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        update_room_states(house, states, boiler_heating=False)
        states["c1"].temp = 19.0
        states["c1"].splits_on = False
        states["c2"].splits_on = True
        states["c2"].last_change = NOW - timedelta(minutes=1)  # just started
        house = compute_house(settings(min_cycle_minutes=5), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c2").want_splits)  # kept on by the min cycle
        self.assertTrue(house.room("c2").cooperative)

    def test_held_room_below_the_band_becomes_a_requester(self):
        states = self.states(c1=18.0, c2=18.8)
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        update_room_states(house, states, boiler_heating=False)
        # c1 stopped, and the held room cooled below the band: it asks on
        # its own instead of being released.
        states["c1"].temp = 19.0
        states["c1"].splits_on = False
        states["c2"].splits_on = True
        states["c2"].temp = 18.5
        states["c2"].last_change = NOW - timedelta(minutes=10)
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c2").want_splits)
        self.assertFalse(house.room("c2").cooperative)

    def test_held_room_stops_above_target_plus_hysteresis(self):
        # The held room stops once above its own target + hysteresis,
        # even while the group runs.
        states = self.states(c1=18.0, c2=18.8)
        house = compute_house(settings(), house_inputs(), self.rooms, states)
        update_room_states(house, states, boiler_heating=False)
        states["c2"].splits_on = True
        states["c2"].temp = 19.4  # above target + hysteresis
        states["c2"].last_change = NOW - timedelta(minutes=10)
        house = compute_house(settings(min_cycle_minutes=5), house_inputs(), self.rooms, states)
        self.assertTrue(house.room("c1").want_splits)
        self.assertFalse(house.room("c2").want_splits)
        self.assertFalse(house.room("c2").cooperative)


class TestCoolSeason(unittest.TestCase):
    """Cooling season (latched on the outdoor temperature): the splits
    cool instead of heating, the boiler rests."""

    def test_next_cool_mode_hysteresis(self):
        s = settings(outdoor_cool_threshold=26.0, hysteresis=0.3)
        next_cool_mode = rooms_logic.next_cool_mode
        self.assertTrue(next_cool_mode(s, 26.0, False))  # reaches the threshold
        self.assertTrue(next_cool_mode(s, 30.0, False))
        self.assertTrue(next_cool_mode(s, 25.8, True))  # in the band: keep cool
        self.assertFalse(next_cool_mode(s, 25.8, False))  # in the band: keep heat
        self.assertFalse(next_cool_mode(s, 25.6, True))  # below the band: heat
        # Unknown outdoor sensor: the latched season is kept, a micro-cutout
        # of the sensor must not switch the house back to the heat side.
        self.assertTrue(next_cool_mode(s, None, True))
        self.assertFalse(next_cool_mode(s, None, False))

    def test_cool_season_splits_cool_and_boiler_rests(self):
        s = settings()
        r = room(
            "salon", "Salon", "sensor.salon", target=19.5,
            switches=("switch.salon",), climates=("climate.salon",),
        )
        st = states_of([r], {"salon": 27.0})  # above the 26 °C cool target
        house = compute_house(
            s, house_inputs(outdoor_temp=30.0, cool_season=True), [r], st
        )
        self.assertTrue(house.cool_season)
        d = house.room("salon")
        self.assertTrue(d.cool)
        self.assertTrue(d.want_splits)
        self.assertEqual(d.target, 26.0)  # global cool setpoint fallback
        self.assertFalse(house.boiler_demand)
        self.assertEqual(house.boiler_setpoint, s.idle_setpoint)
        self.assertFalse(d.boiler_trigger_cold)  # the boiler only heats

    def test_cool_hysteresis_band_does_not_start(self):
        s = settings()
        r = room(
            "salon", "Salon", "sensor.salon", target=19.5,
            switches=("switch.salon",), climates=("climate.salon",),
        )
        st = states_of([r], {"salon": 26.2})  # within (26, 26.3]
        house = compute_house(
            s, house_inputs(outdoor_temp=30.0, cool_season=True), [r], st
        )
        self.assertFalse(house.room("salon").want_splits)

    def test_cool_running_split_stops_below_target_minus_hysteresis(self):
        s = settings()
        r = room(
            "salon", "Salon", "sensor.salon", target=19.5,
            switches=("switch.salon",), climates=("climate.salon",),
        )
        st = states_of([r], {"salon": 25.5})  # below 26 - 0.3: stop cooling
        st["salon"].splits_on = True
        st["salon"].last_change = NOW - timedelta(minutes=40)
        house = compute_house(
            s, house_inputs(outdoor_temp=30.0, cool_season=True), [r], st
        )
        self.assertFalse(house.room("salon").want_splits)

    def test_resolve_cool_target_per_room_follow_and_fallback(self):
        s = settings(cool_setpoint=26.0)
        r1 = room("a", "A", "sensor.a", cool_target=24.0)
        r2 = room("b", "B", "sensor.b", follow_room="a")
        r3 = room("c", "C", "sensor.c")
        rooms = [r1, r2, r3]
        self.assertEqual(rooms_logic.resolve_cool_target(rooms, r1, s), 24.0)
        self.assertEqual(rooms_logic.resolve_cool_target(rooms, r2, s), 24.0)
        self.assertEqual(rooms_logic.resolve_cool_target(rooms, r3, s), 26.0)

    def test_heat_season_unchanged_when_not_cool(self):
        s = settings()
        r = room(
            "salon", "Salon", "sensor.salon", target=19.5,
            switches=("switch.salon",), climates=("climate.salon",),
        )
        st = states_of([r], {"salon": 17.0})
        house = compute_house(s, house_inputs(outdoor_temp=8.0), [r], st)
        self.assertFalse(house.cool_season)
        d = house.room("salon")
        self.assertFalse(d.cool)
        self.assertTrue(d.want_splits)
        self.assertEqual(d.target, 19.5)


def tearDownModule():
    unload_pure()


if __name__ == "__main__":
    unittest.main()
