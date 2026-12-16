"""MusicBrainz tagging backends (native REST API + MusicBrainz Picard CLI)."""

from echodrop.core.taggers.musicbrainz import MusicBrainzTagger
from echodrop.core.taggers.picard import PicardCliTagger

__all__ = ["MusicBrainzTagger", "PicardCliTagger"]
