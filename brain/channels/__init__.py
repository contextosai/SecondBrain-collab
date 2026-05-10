"""Channel adapters for gateway runtime."""

from brain.channels.base import ChannelAdapter
from brain.channels.http import HTTPChannelAdapter
from brain.channels.telegram import TelegramChannelAdapter
from brain.channels.teams import TeamsChannelAdapter

__all__ = [
    "ChannelAdapter",
    "HTTPChannelAdapter",
    "TelegramChannelAdapter",
    "TeamsChannelAdapter",
]
