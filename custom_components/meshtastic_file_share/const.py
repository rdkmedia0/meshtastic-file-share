# SPDX-FileCopyrightText: 2026 Meshtastic File Share contributors
#
# SPDX-License-Identifier: MIT

from typing import Final

DOMAIN: Final = "meshtastic_file_share"
MESHTASTIC_DOMAIN: Final = "meshtastic"

CONF_GATEWAY_ENTRY_ID: Final = "gateway_entry_id"

CONF_MAX_KB: Final = "files_max_kb"
DEFAULT_MAX_KB: Final = 32
MAX_KB_RANGE: Final = (1, 128)
CONF_IMAGE_PX: Final = "files_image_px"
DEFAULT_IMAGE_PX: Final = 320
IMAGE_PX_CHOICES: Final = (160, 320, 640)
CONF_WINDOW: Final = "files_window"
DEFAULT_WINDOW: Final = 1
WINDOW_RANGE: Final = (1, 8)
CONF_BUSY: Final = "files_busy_percent"
DEFAULT_BUSY: Final = 25
BUSY_RANGE: Final = (10, 100)  # 100 never holds back
CONF_STORAGE_MB: Final = "files_storage_mb"
DEFAULT_STORAGE_MB: Final = 50
STORAGE_MB_RANGE: Final = (5, 1000)

# The storage, the address of a file and the events are those of the Mesh Chat test builds that had file transfer built
# in, so that the files, the running transfers and the automations of those builds carry over.
STORAGE_VERSION: Final = 1
STORAGE_KEY: Final = "meshtastic.chat_files"  # + .<gateway entry id>
STORAGE_SUBDIR: Final = "meshtastic.files"  # + /<gateway entry id>
STORAGE_SAVE_DELAY: Final = 10
FILES_URL: Final = "/api/meshtastic/chat/files"  # + /<gateway entry id>/<transfer id>
EVENT_FILE_SENT: Final = "meshtastic_chat_file_sent"
EVENT_FILE_RECEIVED: Final = "meshtastic_chat_file_received"

NAME_INPUT_MAX_LENGTH: Final = 255
MIME_INPUT_MAX_LENGTH: Final = 255
DATA_INPUT_MAX_LENGTH: Final = 128 * 1024 * 4 // 3 + 4  # base64 of the largest file the options allow
