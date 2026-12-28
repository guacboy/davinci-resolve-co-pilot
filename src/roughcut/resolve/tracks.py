"""Audio tracks and marker colors of every rough cut."""

BACKUP_TRACK = 1
EMBEDDED_TRACK_NAMES = ("Backup mix", "Mic", "Game")
ZOOM_TRACK = "Zooms"  # a video track
MUSIC_TRACK = "Music"
SUBTITLE_TRACK = "Subtitles"  # a video track

# Green and yellow belong to the user: edit notes and beat timing. Blue is for memes and questions in the style guide.
# Red is for everything the user records.
MARKER_COLORS = {"meme": "Blue", "question": "Blue", "zoom": "Pink", "music": "Purple", "subtitle": "Cream", "sfx": "Cyan", "other": "Sand"} | dict.fromkeys(("intro", "voiceover"), "Red")


def added_track_names(sfx_tracks: int) -> list[str]:
    """Music stays last. Sound effects always have a track, also when it is empty."""
    return ["SFX", *(f"SFX {number}" for number in range(2, sfx_tracks + 1)), MUSIC_TRACK]
