"""Heat controller configuration and options flow."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TimeSelector,
)

from .const import (
    CONF_ACCESSORY_FANS,
    CONF_BOILER_CLIMATE,
    CONF_COMPRESSOR_NAME,
    CONF_CONSUMPTION_SENSOR,
    CONF_DAY_END_WEEK,
    CONF_DAY_END_WEEKEND,
    CONF_DAY_START,
    CONF_DAY_START_WEEK,
    CONF_DAY_START_WEEKEND,
    CONF_NIGHT_START,
    DAY_END_WEEKEND_FALLBACK,
    DAY_END_WEEK_FALLBACK,
    DAY_START_WEEKEND_FALLBACK,
    DAY_START_WEEK_FALLBACK,
    CONF_OUTDOOR_TEMP_SENSOR,
    CONF_PRODUCTION_SENSOR,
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
    CONNECTION_KEYS,
    DOMAIN,
    ROOM_FAN_PRESET_INHERIT,
    ROOM_FAN_PRESET_OPTIONS,
    SETTING_BOOLEANS,
    SETTING_DEFAULTS,
    SETTING_ENTITIES,
    SETTING_NUMBERS,
    SETTING_SELECTS,
    SETTING_TEXTS,
    SETTING_TIMES,
    SUBENTRY_COMPRESSOR,
    SUBENTRY_ROOM,
)

# Migration of old entries to the week/weekend schedule keys: the legacy
# single day_start/night_start pair applies to both, and so do the
# per-weekday keys of the intermediate schedule (a weekday stands for the
# week, a Saturday for the weekend).
_LEGACY_SCHEDULE_KEYS = {
    CONF_DAY_START_WEEK: (DAY_START_WEEK_FALLBACK, CONF_DAY_START),
    CONF_DAY_END_WEEK: (DAY_END_WEEK_FALLBACK, CONF_NIGHT_START),
    CONF_DAY_START_WEEKEND: (DAY_START_WEEKEND_FALLBACK, CONF_DAY_START),
    CONF_DAY_END_WEEKEND: (DAY_END_WEEKEND_FALLBACK, CONF_NIGHT_START),
}


def _number_selector(key: str) -> NumberSelector:
    """Number selector matching the dashboard `number` entity bounds."""
    spec = SETTING_NUMBERS[key]
    kwargs: dict[str, Any] = {
        "min": spec["min"],
        "max": spec["max"],
        "step": spec["step"],
        "unit_of_measurement": spec["unit"],
    }
    if spec.get("mode") == "box":
        kwargs["mode"] = NumberSelectorMode.BOX
    return NumberSelector(NumberSelectorConfig(**kwargs))


def _solenso_power_sensor(hass: HomeAssistant) -> str | None:
    """Solenso central power sensor, if the integration is present."""
    solenso_entries = {
        entry.entry_id for entry in hass.config_entries.async_entries("solenso")
    }
    if not solenso_entries:
        return None
    registry = er.async_get(hass)
    candidates = [
        entity
        for entity in registry.entities.values()
        if entity.config_entry_id in solenso_entries
        and entity.domain == "sensor"
        and entity.device_class == "power"
    ]
    # The central sensor (unique_id "<id>_power") takes precedence over the
    # micro-inverters ("micro_<sn>_power").
    station = [e for e in candidates if not e.unique_id.startswith("micro_")]
    chosen = (station or candidates)[0] if (station or candidates) else None
    return chosen.entity_id if chosen else None


def _sensors_schema(data: dict[str, Any], suggested_production: str | None) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_OUTDOOR_TEMP_SENSOR,
                default=data.get(CONF_OUTDOOR_TEMP_SENSOR),
            ): EntitySelector(
                EntitySelectorConfig(domain="sensor", device_class="temperature")
            ),
            vol.Required(
                CONF_PRODUCTION_SENSOR,
                default=data.get(CONF_PRODUCTION_SENSOR, suggested_production),
            ): EntitySelector(
                EntitySelectorConfig(domain="sensor", device_class="power")
            ),
            vol.Optional(
                CONF_CONSUMPTION_SENSOR,
                default=data.get(CONF_CONSUMPTION_SENSOR),
                description={"suggested_value": data.get(CONF_CONSUMPTION_SENSOR)},
            ): EntitySelector(
                EntitySelectorConfig(domain="sensor", device_class="power")
            ),
        }
    )


def _devices_schema(data: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_BOILER_CLIMATE, default=data.get(CONF_BOILER_CLIMATE)
            ): EntitySelector(EntitySelectorConfig(domain="climate")),
            vol.Optional(
                CONF_ACCESSORY_FANS, default=data.get(CONF_ACCESSORY_FANS, [])
            ): EntitySelector(EntitySelectorConfig(domain="fan", multiple=True)),
        }
    )


def _compressor_schema(data: dict[str, Any]) -> vol.Schema:
    """Compressor sub-entry form: just a name."""
    return vol.Schema(
        {
            vol.Required(
                CONF_COMPRESSOR_NAME, default=data.get(CONF_COMPRESSOR_NAME)
            ): TextSelector()
        }
    )


def validate_compressor_input(user_input: dict[str, Any]) -> dict[str, str]:
    """Validation errors of a compressor form, empty when valid."""
    errors: dict[str, str] = {}
    if not str(user_input.get(CONF_COMPRESSOR_NAME) or "").strip():
        errors["base"] = "name_required"
    return errors


def _room_schema(
    other_rooms: list[tuple[str, str]],
    compressors: list[tuple[str, str]] | None = None,
    exclude_id: str | None = None,
) -> vol.Schema:
    """Room sub-entry form; `other_rooms` are the followable rooms and
    `compressors` the configured compressors (outdoor units)."""
    follow_options = [
        SelectOptionDict(value=sub_id, label=label)
        for sub_id, label in other_rooms
        if sub_id != exclude_id
    ]
    compressor_options = [
        SelectOptionDict(value=sub_id, label=label)
        for sub_id, label in (compressors or [])
    ]
    fields: dict[Any, Any] = {
        vol.Required(CONF_ROOM_NAME): TextSelector(),
        vol.Required(CONF_ROOM_TEMP_SENSOR): EntitySelector(
            EntitySelectorConfig(domain="sensor", device_class="temperature")
        ),
        vol.Optional(CONF_ROOM_TARGET): NumberSelector(
            NumberSelectorConfig(min=5.0, max=30.0, step=0.5, unit_of_measurement="°C")
        ),
        vol.Optional(CONF_ROOM_TARGET_COOL): NumberSelector(
            NumberSelectorConfig(min=16.0, max=30.0, step=0.5, unit_of_measurement="°C")
        ),
    }
    if follow_options:
        fields[vol.Optional(CONF_ROOM_FOLLOW_ROOM)] = SelectSelector(
            SelectSelectorConfig(options=follow_options, mode=SelectSelectorMode.DROPDOWN)
        )
    if compressor_options:
        fields[vol.Optional(CONF_ROOM_COMPRESSOR)] = SelectSelector(
            SelectSelectorConfig(
                options=compressor_options, mode=SelectSelectorMode.DROPDOWN
            )
        )
    fields.update(
        {
            vol.Required(CONF_ROOM_THERMOSTAT_ROOM, default=False): BooleanSelector(),
            vol.Optional(CONF_ROOM_SWITCHES): EntitySelector(
                EntitySelectorConfig(domain="switch", multiple=True)
            ),
            vol.Optional(CONF_ROOM_CLIMATES): EntitySelector(
                EntitySelectorConfig(domain="climate", multiple=True)
            ),
            vol.Optional(CONF_ROOM_FANS): EntitySelector(
                EntitySelectorConfig(domain="fan", multiple=True)
            ),
            vol.Optional(CONF_ROOM_WINDOW_SENSORS): EntitySelector(
                EntitySelectorConfig(
                    domain="binary_sensor", device_class="opening", multiple=True
                )
            ),
            vol.Optional(
                CONF_ROOM_FAN_PRESET, default=ROOM_FAN_PRESET_INHERIT
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(ROOM_FAN_PRESET_OPTIONS),
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(
                CONF_ROOM_PREHEAT_WITH_SPLITS, default=False
            ): BooleanSelector(),
        }
    )
    return vol.Schema(fields)


def validate_room_input(user_input: dict[str, Any]) -> dict[str, str]:
    """Validation errors of a room form, empty when the input is valid."""
    errors: dict[str, str] = {}
    if user_input.get(CONF_ROOM_TARGET) is None and not user_input.get(CONF_ROOM_FOLLOW_ROOM):
        errors["base"] = "target_required"
    elif user_input.get(CONF_ROOM_SWITCHES) and not user_input.get(CONF_ROOM_CLIMATES):
        errors["base"] = "climate_required"
    return errors


def _settings_schema(data: dict[str, Any]) -> vol.Schema:
    def setting(key: str) -> Any:
        if key in data:
            return data[key]
        # Schedule keys of an old entry: seeded from the legacy values.
        for legacy in _LEGACY_SCHEDULE_KEYS.get(key, ()):
            if legacy in data:
                return data[legacy]
        return SETTING_DEFAULTS[key]

    schema: dict[Any, Any] = {}
    for key in SETTING_NUMBERS:
        schema[vol.Required(key, default=setting(key))] = _number_selector(key)
    for key in SETTING_TIMES:
        schema[vol.Required(key, default=setting(key))] = TimeSelector()
    for key in SETTING_SELECTS:
        schema[vol.Required(key, default=setting(key))] = SelectSelector(
            SelectSelectorConfig(options=SETTING_SELECTS[key]["options"], mode=SelectSelectorMode.DROPDOWN)
        )
    for key in SETTING_BOOLEANS:
        schema[vol.Required(key, default=setting(key))] = BooleanSelector()
    for key, spec in SETTING_ENTITIES.items():
        schema[vol.Optional(key, description={"suggested_value": setting(key)})] = (
            EntitySelector(EntitySelectorConfig(domain=spec["domain"]))
        )
    for key in SETTING_TEXTS:
        schema[vol.Optional(key, description={"suggested_value": setting(key)})] = (
            TextSelector()
        )
    return vol.Schema(schema)


class HeatControllerConfigFlow(ConfigFlow, domain=DOMAIN):
    """Initial configuration: sensors, devices, settings."""

    VERSION = 1

    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry,
    ) -> HeatControllerOptionsFlow:
        return HeatControllerOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Rooms and compressors are configured as sub-entries of the entry."""
        return {
            SUBENTRY_ROOM: RoomSubentryFlow,
            SUBENTRY_COMPRESSOR: CompressorSubentryFlow,
        }

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_devices()
        return self.async_show_form(
            step_id="user",
            data_schema=_sensors_schema(
                self._data, _solenso_power_sensor(self.hass)
            ),
            errors=errors,
        )

    async def async_step_devices(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_settings()
        return self.async_show_form(
            step_id="devices",
            data_schema=_devices_schema(self._data),
        )

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            return self.async_create_entry(title="Climate", data=self._data)
        return self.async_show_form(
            step_id="settings",
            data_schema=_settings_schema(self._data),
        )


class HeatControllerOptionsFlow(OptionsFlow):
    """Edit the same screens as the initial configuration."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._data: dict[str, Any] = {
            **self.config_entry.data,
            **self.config_entry.options,
        }
        return await self.async_step_user(user_input)

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_devices()
        return self.async_show_form(
            step_id="user",
            data_schema=_sensors_schema(self._data, None),
            errors=errors,
        )

    async def async_step_devices(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            return await self.async_step_settings()
        return self.async_show_form(
            step_id="devices",
            data_schema=_devices_schema(self._data),
        )

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._data.update(user_input)
            connection = {
                key: self._data[key] for key in CONNECTION_KEYS if key in self._data
            }
            settings = {
                key: self._data[key] for key in SETTING_DEFAULTS if key in self._data
            }
            self.hass.config_entries.async_update_entry(
                self.config_entry, data=connection, options=settings
            )
            return self.async_create_entry(title="", data=settings)
        return self.async_show_form(
            step_id="settings",
            data_schema=_settings_schema(self._data),
        )

class CompressorSubentryFlow(ConfigSubentryFlow):
    """Add or edit a compressor (outdoor unit) sub-entry."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a compressor."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate_compressor_input(user_input)
            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_COMPRESSOR_NAME], data=user_input
                )
        schema = _compressor_schema({})
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit a compressor."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate_compressor_input(user_input)
            if not errors:
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=user_input[CONF_COMPRESSOR_NAME],
                    data=user_input,
                )
        schema = _compressor_schema({})
        schema = self.add_suggested_values_to_schema(
            schema, user_input or dict(subentry.data)
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors
        )


class RoomSubentryFlow(ConfigSubentryFlow):
    """Add or edit a room sub-entry."""

    def _other_rooms(self, exclude_id: str | None = None) -> list[tuple[str, str]]:
        entry = self._get_entry()
        return [
            (subentry_id, subentry.title)
            for subentry_id, subentry in entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_ROOM
        ]

    def _compressors(self) -> list[tuple[str, str]]:
        entry = self._get_entry()
        return [
            (subentry_id, subentry.title)
            for subentry_id, subentry in entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_COMPRESSOR
        ]

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Add a room."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate_room_input(user_input)
            if not errors:
                return self.async_create_entry(
                    title=user_input[CONF_ROOM_NAME], data=user_input
                )
        schema = _room_schema(self._other_rooms(), self._compressors())
        if user_input is not None:
            schema = self.add_suggested_values_to_schema(schema, user_input)
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Edit a room."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = validate_room_input(user_input)
            if not errors:
                return self.async_update_and_abort(
                    self._get_entry(),
                    subentry,
                    title=user_input[CONF_ROOM_NAME],
                    data=user_input,
                )
        schema = _room_schema(
            self._other_rooms(),
            self._compressors(),
            exclude_id=subentry.subentry_id,
        )
        schema = self.add_suggested_values_to_schema(
            schema, user_input or dict(subentry.data)
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=schema, errors=errors
        )
