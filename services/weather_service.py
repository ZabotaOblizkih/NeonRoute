"""Read-only weather service using Open-Meteo (no API keys required)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import requests


GEOCODING_ENDPOINT = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_ENDPOINT = "https://api.open-meteo.com/v1/forecast"
WEATHER_TIMEOUT_SECONDS = 5.0
MAX_FORECAST_DAYS = 3

_WMO_CODES_RU: Dict[int, str] = {
    0: "ясно",
    1: "преимущественно ясно",
    2: "переменная облачность",
    3: "пасмурно",
    45: "туман",
    48: "изморозь",
    51: "слабая морось",
    53: "морось",
    55: "сильная морось",
    56: "слабая ледяная морось",
    57: "ледяная морось",
    61: "слабый дождь",
    63: "дождь",
    65: "сильный дождь",
    66: "слабый ледяной дождь",
    67: "ледяной дождь",
    71: "слабый снег",
    73: "снег",
    75: "сильный снег",
    77: "снежные зёрна",
    80: "слабый ливень",
    81: "ливень",
    82: "сильный ливень",
    85: "слабый снегопад",
    86: "сильный снегопад",
    95: "гроза",
    96: "гроза с градом",
    99: "сильная гроза с градом",
}


def _aborted(abort_event: Optional[Any]) -> bool:
    if abort_event is None:
        return False
    try:
        return bool(abort_event.is_set())
    except Exception:
        return False


def _describe_wmo(code: Any) -> str:
    try:
        return _WMO_CODES_RU.get(int(code), "неизвестно")
    except (TypeError, ValueError):
        return "неизвестно"


def _error_payload(error_code: str, message: str, *, location: str = "") -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "status": "error",
        "error": error_code,
        "message": message,
        "truncated": False,
    }
    if location:
        payload["location"] = location
    return payload


def get_weather(
    location: str,
    units: str = "metric",
    days: int = 1,
    *,
    timeout: float = WEATHER_TIMEOUT_SECONDS,
    abort_event: Optional[Any] = None,
) -> Dict[str, Any]:
    """Fetches current weather and short forecast (1-3 days) via Open-Meteo."""
    loc = " ".join(str(location or "").split()).strip()
    if not loc:
        return _error_payload("INVALID_LOCATION", "Location must be a non-empty string.")
    if len(loc) > 120:
        return _error_payload("INVALID_LOCATION", "Location is too long.")

    units_norm = str(units or "metric").strip().lower()
    if units_norm not in ("metric", "imperial"):
        units_norm = "metric"

    try:
        days_int = max(1, min(MAX_FORECAST_DAYS, int(days)))
    except (TypeError, ValueError):
        days_int = 1

    if _aborted(abort_event):
        return {"status": "aborted", "error": "ABORTED", "message": "weather lookup aborted", "truncated": False}

    req_timeout = max(0.5, float(timeout or WEATHER_TIMEOUT_SECONDS))
    temp_unit = "fahrenheit" if units_norm == "imperial" else "celsius"
    wind_unit = "mph" if units_norm == "imperial" else "ms"
    temp_symbol = "°F" if units_norm == "imperial" else "°C"
    wind_symbol = "mph" if units_norm == "imperial" else "м/с"

    try:
        geo_resp = requests.get(
            GEOCODING_ENDPOINT,
            params={"name": loc, "count": 1, "language": "ru", "format": "json"},
            timeout=req_timeout,
        )
    except requests.Timeout:
        return _error_payload("TIMEOUT", "Weather geocoding request timed out.", location=loc)
    except requests.ConnectionError:
        return _error_payload("OFFLINE", "Weather service is unreachable.", location=loc)
    except requests.RequestException:
        return _error_payload("NETWORK_ERROR", "Weather geocoding request failed.", location=loc)

    if _aborted(abort_event):
        return {"status": "aborted", "error": "ABORTED", "message": "weather lookup aborted", "truncated": False}

    if getattr(geo_resp, "status_code", 0) != 200:
        return _error_payload("HTTP_ERROR", f"Geocoding returned HTTP {getattr(geo_resp, 'status_code', 0)}.", location=loc)

    try:
        geo_data = geo_resp.json()
    except Exception:
        return _error_payload("BAD_RESPONSE", "Invalid geocoding JSON response.", location=loc)

    results = geo_data.get("results") if isinstance(geo_data, dict) else None
    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        return _error_payload("NOT_FOUND", "Location was not found.", location=loc)

    place = results[0]
    lat = place.get("latitude")
    lon = place.get("longitude")
    if lat is None or lon is None:
        return _error_payload("BAD_RESPONSE", "Geocoding response missing coordinates.", location=loc)

    resolved_name = str(place.get("name") or loc).strip()
    country = str(place.get("country") or "").strip()

    try:
        fc_resp = requests.get(
            FORECAST_ENDPOINT,
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "temperature_unit": temp_unit,
                "wind_speed_unit": wind_unit,
                "timezone": "auto",
                "forecast_days": days_int,
            },
            timeout=req_timeout,
        )
    except requests.Timeout:
        return _error_payload("TIMEOUT", "Weather forecast request timed out.", location=resolved_name)
    except requests.ConnectionError:
        return _error_payload("OFFLINE", "Weather service is unreachable.", location=resolved_name)
    except requests.RequestException:
        return _error_payload("NETWORK_ERROR", "Weather forecast request failed.", location=resolved_name)

    if _aborted(abort_event):
        return {"status": "aborted", "error": "ABORTED", "message": "weather lookup aborted", "truncated": False}

    if getattr(fc_resp, "status_code", 0) != 200:
        return _error_payload("HTTP_ERROR", f"Forecast returned HTTP {getattr(fc_resp, 'status_code', 0)}.", location=resolved_name)

    try:
        fc_data = fc_resp.json()
    except Exception:
        return _error_payload("BAD_RESPONSE", "Invalid forecast JSON response.", location=resolved_name)

    current_raw = fc_data.get("current") if isinstance(fc_data, dict) else None
    if not isinstance(current_raw, dict):
        return _error_payload("BAD_RESPONSE", "Forecast response missing current weather.", location=resolved_name)

    current = {
        "temperature": current_raw.get("temperature_2m"),
        "feels_like": current_raw.get("apparent_temperature"),
        "humidity_pct": current_raw.get("relative_humidity_2m"),
        "wind_speed": current_raw.get("wind_speed_10m"),
        "condition": _describe_wmo(current_raw.get("weather_code")),
        "temp_unit": temp_symbol,
        "wind_unit": wind_symbol,
    }

    forecast: List[Dict[str, Any]] = []
    daily = fc_data.get("daily") if isinstance(fc_data, dict) else None
    if isinstance(daily, dict):
        dates = daily.get("time") or []
        tmax = daily.get("temperature_2m_max") or []
        tmin = daily.get("temperature_2m_min") or []
        codes = daily.get("weather_code") or []
        precip = daily.get("precipitation_probability_max") or []
        for idx, day_str in enumerate(dates[:days_int]):
            forecast.append(
                {
                    "date": str(day_str),
                    "temp_min": tmin[idx] if idx < len(tmin) else None,
                    "temp_max": tmax[idx] if idx < len(tmax) else None,
                    "condition": _describe_wmo(codes[idx]) if idx < len(codes) else "неизвестно",
                    "precip_prob_pct": precip[idx] if idx < len(precip) else None,
                }
            )

    return {
        "status": "ok",
        "location": resolved_name,
        "country": country,
        "units": units_norm,
        "current": current,
        "forecast": forecast,
        "source": "open-meteo.com",
        "truncated": False,
    }


__all__ = [
    "GEOCODING_ENDPOINT",
    "FORECAST_ENDPOINT",
    "WEATHER_TIMEOUT_SECONDS",
    "MAX_FORECAST_DAYS",
    "get_weather",
]
