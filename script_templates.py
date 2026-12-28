SCRIPT_TEMPLATES = {
    "Mute toggle": """mic = input.device("default_source")

function pressed()
	mic.muted = not mic.muted
end

function released()
end
""",
    "Push to talk": """mic = input.device("default_source")

function pressed()
	mic.muted = false
end

function released()
	mic.muted = true
end
""",
    "Lower music while held": """music = input.device("")

function pressed()
	previous_volume = music.volume
	music.volume = 30
end

function released()
	music.volume = previous_volume
end
""",
    "Play or pause music": """music = input.device("")

function pressed()
	music:toggle_playback()
end

function released()
end
""",
}