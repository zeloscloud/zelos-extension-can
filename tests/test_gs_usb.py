"""The gs_usb (USB) interface's wiring: the form, the extra, the bus's clock."""

import json
import tomllib
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest
from zelos_can import gs_usb

from zelos_extension_can import INTERFACES
from zelos_extension_can.cli.app import MISSING_GS_USB_EXTRA, _create_codecs, resolve_advanced

TEST_DBC = Path(__file__).parent / "files" / "test.dbc"
SCHEMA = json.loads((Path(__file__).parents[1] / "config.schema.json").read_text())
GS = {"interface": "gs_usb (USB)", "bitrate": 500000}


def test_label_maps_to_python_can_gs_usb():
    assert INTERFACES["gs_usb (USB)"] == "gs_usb"


def test_form_takes_index_or_bus_address_not_both():
    jsonschema = pytest.importorskip("jsonschema")
    validator = jsonschema.Draft7Validator(SCHEMA)
    both = {**GS, "channel": 0, "usb_bus": 1, "usb_address": 2}
    assert not validator.is_valid({"buses": [both]})
    del both["channel"]
    assert validator.is_valid({"buses": [both]})


def test_missing_extra_is_one_line_naming_how_to_add_it():
    with (
        patch.object(gs_usb, "extra_installed", return_value=False),
        pytest.raises(gs_usb.GsUsbConfigError) as e,
    ):
        _create_codecs({"buses": [GS]}, TEST_DBC, resolve_advanced({}))
    message = str(e.value)
    assert message == MISSING_GS_USB_EXTRA and "\n" not in message
    # Neither the agent nor the app changes the extras of a running extension.
    assert "Stop the extension, then add it" in message
    # The command it ends with reinstalls this extension, by the id Zelos gives it.
    manifest = tomllib.loads((Path(__file__).parents[1] / "extension.toml").read_text())
    extension_id = urlparse(manifest["repository"]).path.strip("/").lower().replace("/", ".", 1)
    assert message.endswith(f"zelos extensions reinstall {extension_id} --extras gs_usb")


def test_gs_usb_bus_stamps_with_host_receive_time():
    vbus = {
        "interface": "Other (python-can)",
        "config_json": json.dumps({"interface": "virtual", "channel": "vcan0"}),
    }
    with patch("zelos_sdk.TraceSource"), patch.object(gs_usb, "extra_installed", return_value=True):
        pairs = _create_codecs({"buses": [GS, vbus]}, TEST_DBC, resolve_advanced({}))
    assert [name for _, name in pairs] == ["gs_usb0", "vcan0"]
    # gs_usb's adapter clock wraps; other buses keep the advanced setting.
    assert [c.timestamp_mode for c, _ in pairs] == ["ignore", "auto"]
