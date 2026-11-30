"""Config flow schema tests.

These tests import the real homeassistant package; they are skipped when it
is not installed (the CI integration job installs it).
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

try:
    import homeassistant  # noqa: F401
except ImportError:  # pragma: no cover
    raise unittest.SkipTest("homeassistant is not installed")

import voluptuous as vol

from custom_components.heat_controller import config_flow
from custom_components.heat_controller.const import (
    CONF_ACCESSORY_FANS,
    CONF_BOILER_CLIMATE,
    CONF_COMPRESSOR_NAME,
    CONF_FROST_SETPOINT,
    CONF_IDLE_SETPOINT,
    CONF_OUTDOOR_THRESHOLD,
    CONF_ROOM_CLIMATES,
    CONF_ROOM_COMPRESSOR,
    CONF_ROOM_FANS,
    CONF_ROOM_FAN_PRESET,
    CONF_ROOM_FOLLOW_ROOM,
    CONF_ROOM_NAME,
    CONF_ROOM_PREHEAT_WITH_SPLITS,
    CONF_ROOM_SHUTTERS,
    CONF_ROOM_SWITCHES,
    CONF_ROOM_TARGET,
    CONF_ROOM_TEMP_SENSOR,
    CONF_ROOM_THERMOSTAT_ROOM,
    CONF_ROOM_WINDOW_SENSORS,
    ROOM_FAN_PRESET_INHERIT,
    ROOM_FAN_PRESET_OPTIONS,
    SETTING_DEFAULTS,
)


def schema_keys(schema: vol.Schema) -> set[str]:
    """Keys declared by a voluptuous schema."""
    return {
        key.schema if isinstance(key, vol.Marker) else key for key in schema.schema
    }


def as_number(value):
    """Numbers may come back as str or float depending on the selector."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return value


class TestSchemas(unittest.TestCase):
    """Schema keys, defaults and validation bounds."""

    def test_sensors_schema_keys(self):
        keys = schema_keys(config_flow._sensors_schema({}, None))
        self.assertEqual(
            keys,
            {
                "outdoor_temp_sensor",
                "production_sensor",
                "consumption_sensor",
            },
        )

    def test_devices_schema_keys(self):
        keys = schema_keys(config_flow._devices_schema({}))
        self.assertEqual(
            keys,
            {
                CONF_BOILER_CLIMATE,
                CONF_ACCESSORY_FANS,
            },
        )

    def test_settings_schema_defaults(self):
        result = config_flow._settings_schema({})({})
        optional = set(config_flow.SETTING_ENTITIES) | set(config_flow.SETTING_TEXTS)
        for key, value in SETTING_DEFAULTS.items():
            if key in optional:
                continue  # optional: absent when left empty
            self.assertEqual(as_number(result[key]), as_number(value), key)
        self.assertEqual(as_number(result[CONF_IDLE_SETPOINT]), 12.0)

    def test_schedule_seeded_from_the_legacy_day_times(self):
        # An old entry only has day_start/night_start: the weekly schedule
        # fields of the form are seeded with them (migration).
        data = {
            key: value
            for key, value in SETTING_DEFAULTS.items()
            if not key.startswith("day_")
        }
        data["day_start"] = "06:30:00"
        data["night_start"] = "21:00:00"
        result = config_flow._settings_schema(data)({})
        self.assertEqual(result["day_start_week"], "06:30:00")
        self.assertEqual(result["day_start_weekend"], "06:30:00")
        self.assertEqual(result["day_end_week"], "21:00:00")
        self.assertEqual(result["day_end_weekend"], "21:00:00")
        # A schedule key set explicitly wins over the legacy value.
        data["day_start_weekend"] = "09:00:00"
        result = config_flow._settings_schema(data)({})
        self.assertEqual(result["day_start_weekend"], "09:00:00")
        self.assertEqual(result["day_start_week"], "06:30:00")

    def test_schedule_seeded_from_the_intermediate_per_weekday_keys(self):
        # Entries configured with the intermediate per-weekday schedule:
        # a weekday seeds the week, a Saturday seeds the weekend.
        data = {
            key: value
            for key, value in SETTING_DEFAULTS.items()
            if not key.startswith("day_")
        }
        data["day_start_mon"] = "06:30:00"
        data["day_end_mon"] = "21:00:00"
        data["day_start_sat"] = "09:00:00"
        data["day_end_sat"] = "20:00:00"
        result = config_flow._settings_schema(data)({})
        self.assertEqual(result["day_start_week"], "06:30:00")
        self.assertEqual(result["day_end_week"], "21:00:00")
        self.assertEqual(result["day_start_weekend"], "09:00:00")
        self.assertEqual(result["day_end_weekend"], "20:00:00")

    def test_outdoor_threshold_bounds(self):
        entity_keys = set(config_flow.SETTING_ENTITIES)
        factory = config_flow._settings_schema(dict(SETTING_DEFAULTS))
        payload = {k: v for k, v in SETTING_DEFAULTS.items() if k not in entity_keys}
        factory({**payload, CONF_OUTDOOR_THRESHOLD: -5.0})
        factory({**payload, CONF_OUTDOOR_THRESHOLD: 10.0})
        with self.assertRaises(vol.Invalid):
            factory({**payload, CONF_OUTDOOR_THRESHOLD: -5.5})
        with self.assertRaises(vol.Invalid):
            factory({**payload, CONF_OUTDOOR_THRESHOLD: 10.5})

    def test_frost_setpoint_default_and_bounds(self):
        result = config_flow._settings_schema({})({})
        self.assertEqual(as_number(result[CONF_FROST_SETPOINT]), 7.0)
        entity_keys = set(config_flow.SETTING_ENTITIES)
        factory = config_flow._settings_schema(dict(SETTING_DEFAULTS))
        payload = {k: v for k, v in SETTING_DEFAULTS.items() if k not in entity_keys}
        factory({**payload, CONF_FROST_SETPOINT: 15.0})
        with self.assertRaises(vol.Invalid):
            factory({**payload, CONF_FROST_SETPOINT: 15.5})

    def test_solenso_sensor_without_integration(self):
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = []
        self.assertIsNone(config_flow._solenso_power_sensor(hass))

    def test_room_schema_keys(self):
        keys = schema_keys(config_flow._room_schema([("s1", "Salon")]))
        self.assertEqual(
            keys,
            {
                CONF_ROOM_NAME,
                CONF_ROOM_TEMP_SENSOR,
                CONF_ROOM_TARGET,
                CONF_ROOM_FOLLOW_ROOM,
                CONF_ROOM_THERMOSTAT_ROOM,
                CONF_ROOM_SWITCHES,
                CONF_ROOM_CLIMATES,
                CONF_ROOM_FANS,
                CONF_ROOM_FAN_PRESET,
                CONF_ROOM_PREHEAT_WITH_SPLITS,
                CONF_ROOM_WINDOW_SENSORS,
                CONF_ROOM_SHUTTERS,
            },
        )
        # No followable room yet: the follow selector is absent.
        keys = schema_keys(config_flow._room_schema([]))
        self.assertNotIn(CONF_ROOM_FOLLOW_ROOM, keys)

    def test_room_fan_preset_selector(self):
        schema = config_flow._room_schema([])
        fields = {
            key.schema if isinstance(key, vol.Marker) else key: value
            for key, value in schema.schema.items()
        }
        selector = fields[CONF_ROOM_FAN_PRESET]
        # SelectSelectorConfig is a dict in recent HA versions, a
        # dataclass in older ones.
        config = selector.config
        options = config["options"] if isinstance(config, dict) else config.options
        self.assertEqual(list(options), list(ROOM_FAN_PRESET_OPTIONS))
        base = {
            CONF_ROOM_NAME: "Salon",
            CONF_ROOM_TEMP_SENSOR: "sensor.salon",
            CONF_ROOM_TARGET: 19.5,
        }
        # Default: inherit the global preset.
        self.assertEqual(
            schema(base)[CONF_ROOM_FAN_PRESET], ROOM_FAN_PRESET_INHERIT
        )
        # An explicit per-room preset is accepted.
        self.assertEqual(
            schema({**base, CONF_ROOM_FAN_PRESET: "high"})[CONF_ROOM_FAN_PRESET],
            "high",
        )

    def test_room_preheat_with_splits_defaults_off(self):
        schema = config_flow._room_schema([])
        base = {
            CONF_ROOM_NAME: "Salon",
            CONF_ROOM_TEMP_SENSOR: "sensor.salon",
            CONF_ROOM_TARGET: 19.5,
        }
        # Default: the boiler does the pre-heating (previous behaviour).
        self.assertIs(schema(base)[CONF_ROOM_PREHEAT_WITH_SPLITS], False)
        # The opt-in is accepted.
        self.assertIs(
            schema({**base, CONF_ROOM_PREHEAT_WITH_SPLITS: True})[
                CONF_ROOM_PREHEAT_WITH_SPLITS
            ],
            True,
        )

    def test_room_window_sensors_selector(self):
        schema = config_flow._room_schema([])
        fields = {
            key.schema if isinstance(key, vol.Marker) else key: value
            for key, value in schema.schema.items()
        }
        selector = fields[CONF_ROOM_WINDOW_SENSORS]
        config = selector.config
        get = (
            (lambda k: config[k])
            if isinstance(config, dict)
            else (lambda k: getattr(config, k))
        )
        # Recent HA versions normalize domain/device_class to lists.
        def one(value):
            return value[0] if isinstance(value, list) else value

        self.assertEqual(one(get("domain")), "binary_sensor")
        self.assertEqual(one(get("device_class")), "opening")
        self.assertTrue(get("multiple"))
        base = {
            CONF_ROOM_NAME: "Salon",
            CONF_ROOM_TEMP_SENSOR: "sensor.salon",
            CONF_ROOM_TARGET: 19.5,
        }
        # Optional: absent by default, several accepted.
        self.assertNotIn(CONF_ROOM_WINDOW_SENSORS, schema(base))
        self.assertEqual(
            schema(
                {
                    **base,
                    CONF_ROOM_WINDOW_SENSORS: [
                        "binary_sensor.fenetre_1",
                        "binary_sensor.fenetre_2",
                    ],
                }
            )[CONF_ROOM_WINDOW_SENSORS],
            ["binary_sensor.fenetre_1", "binary_sensor.fenetre_2"],
        )

    def test_room_shutters_selector(self):
        schema = config_flow._room_schema([])
        fields = {
            key.schema if isinstance(key, vol.Marker) else key: value
            for key, value in schema.schema.items()
        }
        selector = fields[CONF_ROOM_SHUTTERS]
        config = selector.config
        get = (
            (lambda k: config[k])
            if isinstance(config, dict)
            else (lambda k: getattr(config, k))
        )
        # Recent HA versions normalize domain to a list.
        def one(value):
            return value[0] if isinstance(value, list) else value

        self.assertEqual(one(get("domain")), "cover")
        self.assertTrue(get("multiple"))
        base = {
            CONF_ROOM_NAME: "Chambre parentale",
            CONF_ROOM_TEMP_SENSOR: "sensor.chambre",
            CONF_ROOM_TARGET: 19.0,
        }
        # Optional: absent by default, several accepted.
        self.assertNotIn(CONF_ROOM_SHUTTERS, schema(base))
        self.assertEqual(
            schema(
                {
                    **base,
                    CONF_ROOM_SHUTTERS: ["cover.volet_1", "cover.volet_2"],
                }
            )[CONF_ROOM_SHUTTERS],
            ["cover.volet_1", "cover.volet_2"],
        )

    def test_room_schema_compressor_selector(self):
        # Without a configured compressor, the field is absent.
        keys = schema_keys(config_flow._room_schema([]))
        self.assertNotIn(CONF_ROOM_COMPRESSOR, keys)
        # With compressors, the field offers them and accepts one.
        schema = config_flow._room_schema([], [("comp1", "PAC chambres")])
        self.assertIn(CONF_ROOM_COMPRESSOR, schema_keys(schema))
        base = {
            CONF_ROOM_NAME: "Chambre 1",
            CONF_ROOM_TEMP_SENSOR: "sensor.c1",
            CONF_ROOM_TARGET: 19.0,
        }
        self.assertNotIn(CONF_ROOM_COMPRESSOR, schema(base))  # optional
        self.assertEqual(
            schema({**base, CONF_ROOM_COMPRESSOR: "comp1"})[CONF_ROOM_COMPRESSOR],
            "comp1",
        )

    def test_compressor_schema_keys(self):
        keys = schema_keys(config_flow._compressor_schema({}))
        self.assertEqual(keys, {CONF_COMPRESSOR_NAME})

    def test_validate_compressor_input(self):
        self.assertEqual(
            config_flow.validate_compressor_input({CONF_COMPRESSOR_NAME: "PAC chambres"}),
            {},
        )
        self.assertEqual(
            config_flow.validate_compressor_input({CONF_COMPRESSOR_NAME: "  "}),
            {"base": "name_required"},
        )
        self.assertEqual(
            config_flow.validate_compressor_input({}),
            {"base": "name_required"},
        )

    def test_validate_room_input(self):
        valid = {
            CONF_ROOM_NAME: "Salon",
            CONF_ROOM_TEMP_SENSOR: "sensor.salon",
            CONF_ROOM_TARGET: 19.5,
        }
        self.assertEqual(config_flow.validate_room_input(valid), {})
        follow = {
            CONF_ROOM_NAME: "Cuisine",
            CONF_ROOM_TEMP_SENSOR: "sensor.cuisine",
            CONF_ROOM_FOLLOW_ROOM: "s1",
        }
        self.assertEqual(config_flow.validate_room_input(follow), {})
        # Neither a target nor a room to follow.
        self.assertEqual(
            config_flow.validate_room_input(
                {CONF_ROOM_NAME: "X", CONF_ROOM_TEMP_SENSOR: "sensor.x"}
            ),
            {"base": "target_required"},
        )
        # Splits without a climate entity.
        self.assertEqual(
            config_flow.validate_room_input(
                {**valid, CONF_ROOM_SWITCHES: ["switch.a"]}
            ),
            {"base": "climate_required"},
        )


class TestSubentrySupport(unittest.TestCase):
    """Sub-entry types declared to Home Assistant."""

    def test_room_subentry_supported(self):
        supported = config_flow.HeatControllerConfigFlow.async_get_supported_subentry_types(
            None
        )
        self.assertIn("room", supported)
        self.assertIs(supported["room"], config_flow.RoomSubentryFlow)

    def test_compressor_subentry_supported(self):
        supported = config_flow.HeatControllerConfigFlow.async_get_supported_subentry_types(
            None
        )
        self.assertIn("compressor", supported)
        self.assertIs(supported["compressor"], config_flow.CompressorSubentryFlow)


if __name__ == "__main__":
    unittest.main()
