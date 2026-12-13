# Copyright (c) 2026 Efstratios Goudelis
# SPDX-License-Identifier: GPL-3.0-or-later

"""Validation for durable continuous definitions; never opens hardware or workers."""

from datetime import datetime, timezone
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
    field_validator,
    model_validator,
)

from demodulators.decoderspec import Parameter
from demodulators.loraconfig import normalize_lora
from pipeline.registries.decoderregistry import decoder_registry

PositiveInt = Annotated[int, Field(gt=0, le=1_000_000_000_000)]
PositiveRate = Annotated[float, Field(gt=0, le=1_000_000_000, allow_inf_nan=False)]
FiniteNumber = Annotated[float, Field(allow_inf_nan=False)]
PortName = Annotated[str, Field(min_length=1, max_length=128)]
Bandwidth = PositiveRate | Literal["auto", "driver"] | None


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False
    )


class Identity(StrictModel):
    id: str

    @field_validator("id")
    @classmethod
    def valid_id(cls, value: str) -> str:
        return str(UUID(value))


class VersionedIdentity(Identity):
    expected_updated_at: str = Field(max_length=64)

    @field_validator("expected_updated_at")
    @classmethod
    def valid_timestamp(cls, value: str) -> str:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("An update timestamp with timezone is required.")
        return parsed.astimezone(timezone.utc).isoformat()


class UhdSettings(StrictModel):
    bandwidth: Bandwidth = None
    clockSource: PortName | None = None
    timeSource: PortName | None = None


class ReceiverSettings(UhdSettings):
    gains: dict[Annotated[str, Field(min_length=1, max_length=128)], FiniteNumber | None] = Field(
        default_factory=dict, max_length=32
    )
    bitpack: bool | None = None
    uhd: UhdSettings | None = None


class Receiver(Identity):
    name: str = Field(default="", max_length=200)
    center_frequency: PositiveInt
    sample_rate: PositiveRate
    gain: FiniteNumber
    antenna_port: PortName
    auto_center_frequency: bool = True
    bias_t: bool = False
    tuner_agc: bool = False
    rtl_agc: bool = False
    soapy_agc: bool = False
    sdr_settings: ReceiverSettings = Field(default_factory=ReceiverSettings)


def _rule(parameter: Parameter) -> Any:
    """The type that checks a value given for a decoder's parameter."""
    limits: dict[str, Any] = {
        name: value
        for name, value in (
            ("gt", parameter.above),
            ("ge", parameter.minimum),
            ("le", parameter.maximum),
        )
        if value is not None
    }
    if parameter.kind is float:
        limits["allow_inf_nan"] = False
    rule: Any = parameter.kind
    if parameter.options:
        rule = Literal[parameter.options]
    elif parameter.kind is list:
        rule = Annotated[list[Annotated[int, Field(**limits)]], Field(max_length=parameter.longest)]
    elif limits:
        rule = Annotated[parameter.kind, Field(**limits)]
    return rule | None if parameter.optional else rule


# Flat, prefixed keys are the existing editor format. Reject unsupported fields
# instead of accepting arbitrary worker overrides in a persisted definition.
# A VFO runs no decoder, or one of the registered decoders that read IQ.
PARAMETERS: dict[str, dict[str, Any]] = {"none": {}}
for _decoder in sorted(decoder_registry.get_raw_iq_decoder_names()):
    PARAMETERS[_decoder] = {
        parameter.key: _rule(parameter) for parameter in decoder_registry.get_parameters(_decoder)
    }
PARAMETER_ADAPTERS = {
    decoder: {f"{decoder}_{key}": TypeAdapter(value) for key, value in rules.items()}
    for decoder, rules in PARAMETERS.items()
}


def _valid_decoder(name: str) -> str:
    if name in PARAMETERS:
        return name
    reason = decoder_registry.get_unavailable_reason(name)
    if reason:
        raise ValueError(f"The {name} decoder is unavailable: {reason}")
    raise ValueError(f"Unsupported decoder: {name}")


Decoder = Annotated[str, AfterValidator(_valid_decoder)]


def normalize_vfo_mode(vfo: dict[str, Any]) -> dict[str, Any]:
    """Interpret older stored audio fallbacks as inactive beside a decoder."""
    return {**vfo, "modulation": "none"} if vfo.get("decoder", "none") != "none" else vfo


class Vfo(Identity):
    frequency: PositiveInt
    bandwidth: PositiveRate
    modulation: Literal["none", "fm", "am", "usb", "lsb", "cw"]
    decoder: Decoder
    decoder_parameters: dict[str, JsonValue] = Field(default_factory=dict, max_length=32)

    @model_validator(mode="after")
    def valid_parameters(self) -> Self:
        # Accept older definitions with an audio fallback, but persist only the
        # effective decoder mode, matching the waterfall's exclusive controls.
        if self.decoder != "none":
            self.modulation = "none"
        adapters = PARAMETER_ADAPTERS[self.decoder]
        for key, value in self.decoder_parameters.items():
            if key not in adapters:
                raise ValueError(f"Unsupported {self.decoder} parameter: {key}")
            rule = PARAMETERS[self.decoder][key.removeprefix(f"{self.decoder}_")]
            if isinstance(value, bool) and rule is not bool:
                raise ValueError(f"{key} requires a number, not a boolean.")
            adapters[key].validate_python(value, strict=True)
        if self.decoder == "lora":
            normalize_lora(
                {key.removeprefix("lora_"): value for key, value in self.decoder_parameters.items()}
            )
        return self


class Definition(Identity):
    name: str = Field(min_length=1, max_length=200)
    auto_start: bool = True
    config_version: Literal[1] = 1
    sdr: Receiver
    vfos: list[Vfo] = Field(min_length=1, max_length=10)

    @field_validator("config_version", mode="before")
    @classmethod
    def valid_config_version(cls, value: Any) -> Any:
        if type(value) is not int:
            raise ValueError("Config version must be an integer.")
        return value

    @model_validator(mode="after")
    def valid_channels(self) -> Self:
        if len({vfo.id for vfo in self.vfos}) != len(self.vfos):
            raise ValueError("VFO identifiers must be unique within a definition.")
        return self


class UpdateDefinition(Definition, VersionedIdentity):
    pass
