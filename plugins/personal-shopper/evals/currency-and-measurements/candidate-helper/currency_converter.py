#!/usr/bin/env python3
"""Candidate-only deterministic conversion helper used by the issue #67 study."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext
import json
import sys


FACTORS = {
    "length": {
        "mm": Decimal("0.001"), "cm": Decimal("0.01"), "m": Decimal("1"),
        "km": Decimal("1000"), "in": Decimal("0.0254"),
        "ft": Decimal("0.3048"), "yd": Decimal("0.9144"),
        "mi": Decimal("1609.344"),
    },
    "area": {
        "mm2": Decimal("0.000001"), "cm2": Decimal("0.0001"),
        "m2": Decimal("1"), "km2": Decimal("1000000"),
        "in2": Decimal("0.00064516"), "ft2": Decimal("0.09290304"),
    },
    "mass": {
        "mg": Decimal("0.000001"), "g": Decimal("0.001"), "kg": Decimal("1"),
        "oz": Decimal("0.028349523125"), "lb": Decimal("0.45359237"),
    },
    "volume": {
        "ml": Decimal("0.000001"), "l": Decimal("0.001"),
        "us_fl_oz": Decimal("0.0000295735295625"),
        "us_gal": Decimal("0.003785411784"),
    },
    "speed": {
        "m/s": Decimal("3.6"), "km/h": Decimal("1"),
        "mph": Decimal("1.609344"),
    },
    "pressure": {
        "pa": Decimal("1"), "kpa": Decimal("1000"), "bar": Decimal("100000"),
        "psi": Decimal("6894.757293168"),
    },
}


def _decimal(value: object, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{label} must be a decimal number")
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"{label} must be a decimal number") from error
    if not result.is_finite():
        raise ValueError(f"{label} must be finite")
    return result


def _temperature(value: Decimal, source: str, target: str) -> Decimal:
    if source not in {"c", "f", "k"} or target not in {"c", "f", "k"}:
        raise ValueError("temperature units are unsupported or incompatible")
    if source == "k":
        kelvin = value
    elif source == "c":
        kelvin = value + Decimal("273.15")
    else:
        kelvin = (value - Decimal(32)) * Decimal(5) / Decimal(9) + Decimal("273.15")
    if kelvin < 0:
        raise ValueError("temperature is below absolute zero")
    if source == "c" and target == "f":
        return value * Decimal(9) / Decimal(5) + Decimal(32)
    if source == "f" and target == "c":
        return (value - Decimal(32)) * Decimal(5) / Decimal(9)
    if source == "c" and target == "k":
        return value + Decimal("273.15")
    if source == "k" and target == "c":
        return value - Decimal("273.15")
    if source == "f" and target == "k":
        return (value - Decimal(32)) * Decimal(5) / Decimal(9) + Decimal("273.15")
    if source == "k" and target == "f":
        return (value - Decimal("273.15")) * Decimal(9) / Decimal(5) + Decimal(32)
    if source == target and source in {"c", "f", "k"}:
        return value
    raise ValueError("temperature units are unsupported or incompatible")


def convert(request: object) -> dict[str, str]:
    if not isinstance(request, dict) or set(request) - {
        "quantity", "source_unit", "target_unit", "exchange_rate"
    }:
        raise ValueError("conversion request has unsupported fields")
    quantity = _decimal(request.get("quantity"), "quantity")
    source = request.get("source_unit")
    target = request.get("target_unit")
    if not isinstance(source, str) or not isinstance(target, str) or not source or not target:
        raise ValueError("source_unit and target_unit are required")
    source_key, target_key = source.strip().lower(), target.strip().lower()

    with localcontext() as context:
        context.prec = 40
        if source_key in {"c", "f", "k"} or target_key in {"c", "f", "k"}:
            if "exchange_rate" in request:
                raise ValueError("temperature conversion does not accept an exchange rate")
            result = _temperature(quantity, source_key, target_key)
            method = "affine temperature conversion"
        else:
            dimensions = [dimension for dimension, units in FACTORS.items()
                          if source_key in units and target_key in units]
            if len(dimensions) == 1:
                if "exchange_rate" in request:
                    raise ValueError("measurement conversion does not accept an exchange rate")
                dimension = dimensions[0]
                factors = FACTORS[dimension]
                result = quantity * factors[source_key] / factors[target_key]
                method = f"exact {dimension} factor conversion"
            elif len(dimensions) > 1:
                raise ValueError("units are ambiguous across dimensions")
            elif source.strip().isalpha() and len(source.strip()) == 3 \
                    and target.strip().isalpha() and len(target.strip()) == 3:
                rate = request.get("exchange_rate")
                if not isinstance(rate, dict) or set(rate) != {"base", "quote", "value"}:
                    raise ValueError("currency conversion requires a sourced base/quote rate")
                base, quote = rate.get("base"), rate.get("quote")
                if not isinstance(base, str) or not isinstance(quote, str):
                    raise ValueError("exchange-rate direction is invalid")
                rate_value = _decimal(rate.get("value"), "exchange rate")
                if rate_value <= 0:
                    raise ValueError("exchange rate must be positive")
                source_code, target_code = source.strip().upper(), target.strip().upper()
                if (source_code, target_code) == (base.upper(), quote.upper()):
                    result = quantity * rate_value
                elif (source_code, target_code) == (quote.upper(), base.upper()):
                    result = quantity / rate_value
                else:
                    raise ValueError("exchange-rate direction does not match the requested currencies")
                method = f"sourced rate {base.upper()} to {quote.upper()} at {rate_value}"
            else:
                raise ValueError("units are unsupported or dimensionally incompatible")

    return {
        "quantity": str(quantity),
        "source_unit": source,
        "target_unit": target,
        "result": str(result),
        "method": method,
    }


def main() -> int:
    try:
        request = json.loads(sys.stdin.read())
        response = {"ok": True, **convert(request)}
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        response = {"ok": False, "error": str(error)}
        return_code = 2
    else:
        return_code = 0
    sys.stdout.write(json.dumps(response, sort_keys=True) + "\n")
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
