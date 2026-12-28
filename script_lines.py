"""The lines that the add window can write. The ones with a text are shown in those words in simple mode."""
import re
from typing import NamedTuple

INDENT = "\t"
KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function", "goto", "if", "in", "local", "nil",
    "not", "or", "repeat", "return", "then", "true", "until", "while",
}
RESERVED_NAMES = KEYWORDS | {
    "assert", "error", "ipairs", "next", "pairs", "pcall", "select", "tonumber", "tostring", "type", "math", "string",
    "table", "input", "hotkey", "wait", "print", "pressed", "released",
}
NAME_PATTERN = r"[A-Za-z_][A-Za-z0-9_]*"
TEXT_PATTERN = r'"[^"\\]*"'
NUMBER_PATTERN = rf"-?\d+(?:\.\d+)?|{NAME_PATTERN}"
TEMPLATE_PART = re.compile(
    r"\{(?P<placeholder>\w+)\}|(?P<unit> [%s]$)|(?P<gap>(?<=[\w}]) (?=[\w{]))|(?P<space> )|[^ {]+"
)
INPUT_PATTERN = re.compile(
    r'''^(?P<start>[ \t]*(?:local\s+)?(?P<name>\w+)\s*=\s*input\.(?:(?:device|sound)\(|filter\(\w+\s*,\s*"[^"]*"))'''
    r'''(?:\s*,?\s*"(?P<chosen_id>[^"]*)")?\)''',
    re.MULTILINE,
)


class Field(NamedTuple):
    label: str
    pattern: str
    name_kinds: tuple = ()
    default: str = ""
    is_editable: bool = True


def name_field(label, *name_kinds):
    return Field(label, NAME_PATTERN, name_kinds, is_editable=False)


def number_field(label, default=""):
    return Field(label, NUMBER_PATTERN, ("number",), default)


FIELDS = {
    "device": name_field("Device", "app", "microphone", "output"),
    "source": name_field("Device", "app", "microphone"),
    "app": name_field("App", "app"),
    "hardware": name_field("Device", "microphone", "output"),
    "output": name_field("Output", "output"),
    "filter": name_field("Filter", "filter"),
    "sound": name_field("Sound", "sound"),
    "outputs": Field("Outputs (a, b)", rf"{NAME_PATTERN}(?:\s*,\s*{NAME_PATTERN})*", ("output",)),
    "saved": name_field("Saved settings", "settings"),
    "chosen_id": Field("Choose", TEXT_PATTERN, is_editable=False),
    "filter_type": Field("", TEXT_PATTERN),
    "control": Field("Setting", TEXT_PATTERN, is_editable=False),
    "setting_value": number_field("Value"),
    "percent": number_field("Volume (%)", "100"),
    "decibels": number_field("Level (dB)", "-30"),
    "seconds": number_field("Seconds", "5"),
    "count": number_field("Times", "3"),
    "number": number_field("Number", "0"),
    "duration": number_field("Over (seconds)", "1"),
    "condition": Field("Condition", r".+"),
    "new_variable": Field("Name", NAME_PATTERN),
}


class Variant(NamedTuple):
    label: str
    template: str
    text: str = ""

    @property
    def placeholders(self):
        return list(dict.fromkeys(re.findall(r"\{(\w+)\}", self.template)))


LINE_KINDS = {
    "define_device": ("Define device", {
        "device": Variant("Device", "{new_variable} = input.device({chosen_id})"),
    }),
    "define_filter": ("Define filter", {
        "filter": Variant("Filter", "{new_variable} = input.filter({source}, {filter_type}, {chosen_id})"),
    }),
    "define_sound": ("Define sound", {
        "sound": Variant("Sound", "{new_variable} = input.sound({chosen_id})"),
    }),
    "function": ("function", {
        "pressed": Variant("When pressed", "function pressed()"),
        "released": Variant("When released", "function released()"),
    }),
    "mute": ("Mute", {
        "on": Variant("On", "{device}.muted = true", "Mute {device}"),
        "off": Variant("Off", "{device}.muted = false", "Unmute {device}"),
        "toggle": Variant("Toggle", "{device}.muted = not {device}.muted", "Toggle mute of {device}"),
    }),
    "volume": ("Volume", {
        "set": Variant("Set to", "{device}.volume = {percent}", "Set volume of {device} to {percent} %"),
        "up": Variant("Raise by", "{device}.volume = {device}.volume + {percent}",
                      "Raise volume of {device} by {percent} %"),
        "down": Variant("Lower by", "{device}.volume = {device}.volume - {percent}",
                        "Lower volume of {device} by {percent} %"),
    }),
    "filter": ("Filter", {
        "on": Variant("On", "{filter}.enabled = true", "Turn on {filter}"),
        "off": Variant("Off", "{filter}.enabled = false", "Turn off {filter}"),
        "toggle": Variant("Toggle", "{filter}.enabled = not {filter}.enabled", "Toggle {filter}"),
    }),
    "setting": ("Filter setting", {
        "fade": Variant("Fade to", "{filter}:fade({control}, {setting_value}, {duration})",
                        "Fade {control} of {filter} to {setting_value} over {duration} s"),
        "set": Variant("Set to", "{filter}:set({control}, {setting_value})",
                       "Set {control} of {filter} to {setting_value}"),
    }),
    "save": ("Save to a variable", {
        "settings": Variant("Filter settings", "{new_variable} = {filter}.settings",
                            "{new_variable} = settings of {filter}"),
        "volume": Variant("Volume", "{new_variable} = {device}.volume", "{new_variable} = volume of {device}"),
        "number": Variant("Number", "{new_variable} = {number}"),
    }),
    "restore": ("Restore filter settings", {
        "now": Variant("Now", "{filter}.settings = {saved}", "Restore {filter} from {saved}"),
        "fade": Variant("Fade", "{filter}:fade({saved}, {duration})", "Restore {filter} from {saved} over {duration} s"),
    }),
    "connection": ("Connection to an output", {
        "on": Variant("On", "{source}:set_connected({output}, true)", "Connect {source} to {output}"),
        "off": Variant("Off", "{source}:set_connected({output}, false)", "Disconnect {source} from {output}"),
        "toggle": Variant("Toggle", "{source}:set_connected({output}, not {source}:is_connected({output}))",
                          "Toggle connection of {source} to {output}"),
    }),
    "sound": ("Play sound", {
        "play": Variant("Play and continue", "{sound}:play({percent}, {outputs})",
                        "Play {sound} on {outputs} at {percent} %"),
        "wait": Variant("Play and wait until it ends", "{sound}:play_and_wait({percent}, {outputs})",
                        "Play all of {sound} on {outputs} at {percent} %"),
    }),
    "media": ("Media playback", {
        "pause": Variant("Pause", "{app}:pause()", "Pause {app}"),
        "play": Variant("Play", "{app}:play()", "Play {app}"),
        "toggle": Variant("Toggle", "{app}:toggle_playback()", "Toggle playback of {app}"),
    }),
    "default": ("Set default device", {
        "default": Variant("Set default", "{hardware}:make_default()", "Make {hardware} the default device"),
    }),
    "wait": ("Wait", {"wait": Variant("Wait", "wait({seconds})", "Wait {seconds} s")}),
    "if": ("if", {
        "volume_above": Variant("Volume is above", "if {device}.volume > {percent} then"),
        "volume_below": Variant("Volume is below", "if {device}.volume < {percent} then"),
        "level_above": Variant("Is louder than", "if {device}.level > {decibels} then"),
        "level_below": Variant("Is quieter than", "if {device}.level < {decibels} then"),
        "muted": Variant("Is muted", "if {device}.muted then"),
        "unmuted": Variant("Is not muted", "if not {device}.muted then"),
        "online": Variant("Is online", "if {device}.online then"),
        "offline": Variant("Is offline", "if not {device}.online then"),
        "playing": Variant("Is playing", "if {app}.playing then"),
        "not_playing": Variant("Is not playing", "if not {app}.playing then"),
        "default": Variant("Is the default device", "if {hardware}.is_default then"),
        "connected": Variant("Is connected to an output", "if {source}:is_connected({output}) then"),
        "filter_on": Variant("Filter is on", "if {filter}.enabled then"),
        "filter_off": Variant("Filter is off", "if not {filter}.enabled then"),
        "held": Variant("Hotkey is held", "if hotkey.held then"),
        "custom": Variant("Custom condition", "if {condition} then"),
    }),
    "else": ("else", {"else": Variant("else", "else")}),
    "for": ("for", {"for": Variant("Repeat a number of times", "for _ = 1, {count} do")}),
    "while": ("while", {"while": Variant("While the hotkey is held", "while hotkey.held do")}),
    "return": ("return", {"return": Variant("return", "return")}),
}


class Line(NamedTuple):
    kind: str
    mode: str
    values: dict


class Definition(NamedTuple):
    kind: str
    chosen_id: str
    filter_type: str


def template_pattern(template, control_pattern, flags=0):
    used_placeholders = set()

    def part_pattern(part):
        placeholder = part["placeholder"]
        if part["unit"]:
            return rf"\s*{part['unit'].strip()}?"
        if part["gap"]:
            return r"\s+"
        if part["space"]:
            return r"\s*"
        if not placeholder:
            return re.escape(part[0])
        if placeholder in used_placeholders:
            return f"(?P={placeholder})"
        used_placeholders.add(placeholder)
        pattern = control_pattern if placeholder == "control" else FIELDS[placeholder].pattern
        return f"(?P<{placeholder}>{pattern})"

    return re.compile(TEMPLATE_PART.sub(part_pattern, template), flags)


ALL_VARIANTS = [
    (kind, mode, variant) for kind, (_, variants) in LINE_KINDS.items() for mode, variant in variants.items()
]
CODE_PATTERNS = [
    (kind, mode, template_pattern(variant.template, TEXT_PATTERN)) for kind, mode, variant in ALL_VARIANTS
]
WORDS_PATTERNS = [
    (variant.template, template_pattern(variant.text, r".+?", re.IGNORECASE))
    for _, _, variant in ALL_VARIANTS
    if variant.text
]


def remove_ids(code):
    code = re.sub(r'input\.(device|sound)\("[^"]*"\)', r"input.\1()", code)
    return re.sub(r'(input\.filter\(\w+\s*,\s*"[^"]*")\s*,\s*"[^"]*"\)', r"\1)", code)


def read_ids(code):
    """The chosen ids that remove_ids takes out, by the name of their input."""
    return {
        input_match["name"]: input_match["chosen_id"]
        for input_match in INPUT_PATTERN.finditer(code)
        if input_match["chosen_id"]
    }


def restore_ids(code, chosen_ids):
    def restore_id(input_match):
        chosen_id = chosen_ids.get(input_match["name"])
        if input_match["chosen_id"] or not chosen_id:
            return input_match[0]
        separator = "" if input_match["start"].endswith("(") else ", "
        return f'{input_match["start"]}{separator}"{chosen_id}")'

    return INPUT_PATTERN.sub(restore_id, code)


def read_line(code_line):
    """An input that has nothing chosen yet can leave out its id."""
    code_line = re.sub(r"input\.(device|sound)\(\s*\)$", r'input.\1("")', code_line.strip())
    code_line = re.sub(r'(input\.filter\(\w+\s*,\s*"[^"]*")\s*\)$', r'\1, "")', code_line)
    for kind, mode, pattern in CODE_PATTERNS:
        line_match = pattern.fullmatch(code_line)
        if line_match:
            return Line(kind, mode, line_match.groupdict())
    return None


def split_indentation(line):
    text = line.lstrip()
    return line[:len(line) - len(text)], text


def words_from_code(code_line):
    line = read_line(code_line)
    text = LINE_KINDS[line.kind][1][line.mode].text if line else ""
    if not text:
        return code_line
    values = {placeholder: value.strip('"') for placeholder, value in line.values.items()}
    return split_indentation(code_line)[0] + text.format(**values)


def code_from_words(words_line):
    for template, pattern in WORDS_PATTERNS:
        line_match = pattern.fullmatch(words_line.strip())
        if line_match:
            values = line_match.groupdict()
            if "control" in values:
                values["control"] = quote(values["control"])
            return split_indentation(words_line)[0] + template.format(**values)
    return words_line


def is_definition(line):
    return line is not None and line.kind.startswith("define_")


def read_definitions(code_lines):
    definitions = {}
    for line in map(read_line, code_lines):
        if is_definition(line):
            filter_type = line.values.get("filter_type", '""')[1:-1]
            definitions[line.values["new_variable"]] = Definition(
                line.mode, line.values["chosen_id"].strip('"'), filter_type
            )
        elif line is not None and line.kind == "save":
            kind = "settings" if line.mode == "settings" else "number"
            definitions[line.values["new_variable"]] = Definition(kind, "", "")
    return definitions


def rename_variable(code_lines, old_name, new_name):
    pattern = rf"""("[^"\n]*"|'[^'\n]*')|(?<![\w:])(?<!(?<!\.)\.){old_name}\b"""
    return [re.sub(pattern, lambda match: match[1] or new_name, line) for line in code_lines]


def quote(text):
    return '"' + re.sub(r'["\\]', "'", text) + '"'


def indent_lines(lines):
    depth = 0
    indented_lines = []
    for line in lines:
        line = line.strip()
        statement = re.sub(r"\s*--.*$", "", line)
        if re.match(r"(?:end|else|elseif|until)\b|[)}\]]", statement):
            depth = max(depth - 1, 0)
        indented_lines.append(INDENT * depth + line if line else "")
        if re.search(r"\b(?:then|do|else|repeat)$|\bfunction\b.*\)$|[({\[]$", statement):
            depth += 1
    return indented_lines