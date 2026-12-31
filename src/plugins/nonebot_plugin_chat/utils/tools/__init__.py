#  Moonlark - A new ChatBot
#  Copyright (C) 2026  Moonlark Development Team
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.
# ##############################################################################

from .browser import browse_webpage
from .search import web_search
from .wolfram_alpha import request_wolfram_alpha
from .abbreviation import search_abbreviation
from .vm import (
    vm_create_task,
    vm_get_task_state,
    vm_send_input,
    vm_stop_task,
    is_vm_available,
    is_vm_configured,
)
from .bilibili import describe_bilibili_video, resolve_b23_url
from .weather import get_weather
from .image import download_image, ImageDownloadError
from .tarot import draw_tarot_cards

__all__ = [
    "ImageDownloadError",
    "browse_webpage",
    "describe_bilibili_video",
    "download_image",
    "draw_tarot_cards",
    "get_weather",
    "is_vm_available",
    "is_vm_configured",
    "request_wolfram_alpha",
    "resolve_b23_url",
    "search_abbreviation",
    "vm_create_task",
    "vm_get_task_state",
    "vm_send_input",
    "vm_stop_task",
    "web_search",
]
