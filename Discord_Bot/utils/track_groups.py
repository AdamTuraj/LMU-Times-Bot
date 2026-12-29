"""Track layouts grouped for global personal-best comparisons."""

from utils.types import Tracks

TRACK_GROUPS = (
    (Tracks.PORTIMAO.value, Tracks.PORTIMAO_ELMS.value),
    (Tracks.IMOLA.value, Tracks.IMOLA_ELMS.value),
    (Tracks.SPA.value, Tracks.SPA_ELMS.value, Tracks.SPA_ENDURANCE.value),
)
HIDDEN_ELMS = {Tracks.PORTIMAO_ELMS.value, Tracks.IMOLA_ELMS.value, Tracks.SPA_ELMS.value}


def track_group(track):
    return next((group for group in TRACK_GROUPS if track in group), (track,))


def global_tracks():
    return [track for track in Tracks if track.value not in HIDDEN_ELMS
            and not any(track.value in group[1:] for group in TRACK_GROUPS)]


def manual_tracks():
    return [track for track in Tracks if track.value not in HIDDEN_ELMS]
