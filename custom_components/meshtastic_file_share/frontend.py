# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

"""Load the script that adds files to the Mesh Chat panel."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

SCRIPT = Path(__file__).parent / "www" / "file-share.js"
SCRIPT_URL = f"/{DOMAIN}/file-share.js"
DATA_SCRIPT_URL: HassKey[str] = HassKey(f"{DOMAIN}_script")  # while the script is loaded into pages
DATA_STATIC_PATH: HassKey[bool] = HassKey(f"{DOMAIN}_static_path")


def _digest() -> str:
    # the script is served with long cache headers, so its URL changes with its content
    return hashlib.sha256(SCRIPT.read_bytes()).hexdigest()[:12]


async def async_register_frontend(hass: HomeAssistant) -> None:
    if not hass.data.get(DATA_STATIC_PATH):
        hass.data[DATA_STATIC_PATH] = True
        await hass.http.async_register_static_paths([StaticPathConfig(SCRIPT_URL, str(SCRIPT), cache_headers=True)])
    url = f"{SCRIPT_URL}?{await hass.async_add_executor_job(_digest)}"
    if DATA_SCRIPT_URL not in hass.data:
        hass.data[DATA_SCRIPT_URL] = url
        add_extra_js_url(hass, url)


@callback
def async_unregister_frontend(hass: HomeAssistant) -> None:
    if (url := hass.data.pop(DATA_SCRIPT_URL, None)) is not None:
        remove_extra_js_url(hass, url)
