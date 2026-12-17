"""The checks on a value given for a decoder's declared parameter."""

from functools import cache
from typing import Annotated, Any, Dict, Literal, Sequence

from pydantic import BeforeValidator, Field, TypeAdapter, ValidationError
from pydantic_core import PydanticCustomError

from demodulators.decoderspec import Parameter


def _of_kind(kind: type) -> Any:
    def check(value: Any) -> Any:
        if type(value) is not kind:
            raise PydanticCustomError(
                "option_kind", "Input should be of type {kind}", {"kind": kind.__name__}
            )
        return value

    return BeforeValidator(check)


def parameter_rule(parameter: Parameter) -> Any:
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
        # A literal takes 48000.0 or True for 48000 or 1, so the kind is checked first.
        if parameter.kind is not str:
            rule = Annotated[rule, _of_kind(parameter.kind)]
    elif parameter.kind is list:
        rule = Annotated[list[Annotated[int, Field(**limits)]], Field(max_length=parameter.longest)]
    elif limits:
        rule = Annotated[parameter.kind, Field(**limits)]
    return rule | None if parameter.optional else rule


@cache
def _adapter(parameter: Parameter) -> TypeAdapter:
    return TypeAdapter(parameter_rule(parameter))


def check_overrides(decoder: str, parameters: Sequence[Parameter], overrides: Dict) -> None:
    """Raise ValueError for an override that does not fit its declared parameter."""
    for parameter in parameters:
        for key in (parameter.setting or parameter.key, *parameter.aliases):
            if key not in overrides:
                continue
            try:
                _adapter(parameter).validate_python(overrides[key], strict=True)
            except ValidationError as error:
                reason = error.errors()[0]["msg"]
                raise ValueError(f"The {decoder} {parameter.key} is not valid: {reason}") from None
