"""Downloader backends for EchoDrop."""

from echodrop.core.downloaders.base import BaseDownloader, CancelFlag, ProgressCallback
from echodrop.core.downloaders.nicotine import NicotineDownloader
from echodrop.core.downloaders.parabolic import ParabolicDownloader
from echodrop.core.downloaders.slskd import SlskdDownloader

__all__ = [
    "BaseDownloader",
    "CancelFlag",
    "ProgressCallback",
    "ParabolicDownloader",
    "SlskdDownloader",
    "NicotineDownloader",
]
