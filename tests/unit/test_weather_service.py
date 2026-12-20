"""Unit tests for read-only get_weather service, schema, parser, and ToolEngine."""

import json
import threading
from unittest.mock import MagicMock

import pytest
import requests

from services.tool_engine import ToolCall, ToolEngine
from services.tool_specs import build_tool_schemas, parse_get_weather_arguments
from services.weather_service import get_weather


def _mock_response(status_code=200, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload if payload is not None else {}
    return resp


def test_get_weather_schema_is_flat_and_assistant_only():
    assistant_schemas = {s["function"]["name"]: s for s in build_tool_schemas(mode="assistant")}
    assert "get_weather" in assistant_schemas
    params = assistant_schemas["get_weather"]["function"]["parameters"]
    assert params["required"] == ["location"]
    assert params["additionalProperties"] is False
    assert "anyOf" not in json.dumps(params)
    assert "oneOf" not in json.dumps(params)

    assert "get_weather" not in {s["function"]["name"] for s in build_tool_schemas(mode="engineer")}
    assert "get_weather" not in {s["function"]["name"] for s in build_tool_schemas(mode="roleplay")}


def test_parse_get_weather_arguments_valid_and_invalid():
    parsed, error = parse_get_weather_arguments('{"location": "  Москва  "}')
    assert error is None
    assert parsed == {"location": "Москва", "units": "metric", "days": 1}

    parsed, error = parse_get_weather_arguments({"location": "London", "units": "imperial", "days": 3})
    assert error is None
    assert parsed == {"location": "London", "units": "imperial", "days": 3}

    for bad_args in (
        "{}",
        '{"location": "   "}',
        '{"location": "Moscow", "extra": 1}',
        '{"location": "Moscow", "units": "kelvin"}',
        '{"location": "Moscow", "days": 0}',
        '{"location": "Moscow", "days": 4}',
        '{"location": "Moscow", "days": true}',
        '{"location": "' + "a" * 121 + '"}',
    ):
        parsed, error = parse_get_weather_arguments(bad_args)
        assert parsed is None
        assert error


def test_get_weather_success_and_tool_engine(monkeypatch):
    calls = []

    def fake_get(url, params=None, timeout=None):
        calls.append((url, params, timeout))
        if "geocoding" in url:
            return _mock_response(
                200,
                {"results": [{"name": "Москва", "country": "Россия", "latitude": 55.75, "longitude": 37.62}]},
            )
        return _mock_response(
            200,
            {
                "current": {
                    "temperature_2m": 1.2,
                    "apparent_temperature": -2.5,
                    "relative_humidity_2m": 92,
                    "wind_speed_10m": 3.4,
                    "weather_code": 3,
                },
                "daily": {
                    "time": ["2026-12-20", "2026-12-21"],
                    "temperature_2m_max": [2.0, 0.5],
                    "temperature_2m_min": [-1.0, -3.0],
                    "weather_code": [3, 71],
                    "precipitation_probability_max": [20, 65],
                },
            },
        )

    monkeypatch.setattr("services.weather_service.requests.get", fake_get)

    res = ToolEngine.execute_tool_call(
        ToolCall(name="get_weather", params={"location": "Москва", "units": "metric", "days": 2}),
        mode="assistant",
    )
    assert res.success is True
    data = json.loads(res.output)
    assert data["status"] == "ok"
    assert data["location"] == "Москва"
    assert data["current"]["temperature"] == 1.2
    assert data["current"]["condition"] == "пасмурно"
    assert data["current"]["temp_unit"] == "°C"
    assert len(data["forecast"]) == 2
    assert data["forecast"][1]["condition"] == "слабый снег"
    assert all(timeout == 5.0 for _, _, timeout in calls)


def test_get_weather_handles_offline_timeout_not_found_and_abort(monkeypatch):
    def offline_get(*a, **k):
        raise requests.ConnectionError("secret-host")

    monkeypatch.setattr("services.weather_service.requests.get", offline_get)
    res = get_weather("Москва")
    assert res["status"] == "error"
    assert res["error"] == "OFFLINE"
    assert "secret-host" not in json.dumps(res)

    def timeout_get(*a, **k):
        raise requests.Timeout("timed out")

    monkeypatch.setattr("services.weather_service.requests.get", timeout_get)
    res = get_weather("Москва")
    assert res["status"] == "error"
    assert res["error"] == "TIMEOUT"

    monkeypatch.setattr("services.weather_service.requests.get", lambda *a, **k: _mock_response(200, {"results": []}))
    res = get_weather("НесуществующийГород12345")
    assert res["status"] == "error"
    assert res["error"] == "NOT_FOUND"

    abort_event = threading.Event()
    abort_event.set()
    res = get_weather("Москва", abort_event=abort_event)
    assert res["status"] == "aborted"
    assert res["error"] == "ABORTED"
