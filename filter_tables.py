from typing import NamedTuple


class FilterControl(NamedTuple):
    name: str
    label: str
    minimum: float
    maximum: float
    default: float


PLUGINS = {
    "rnnoise": {
        "file": "librnnoise_ladspa.so", "label": "noise_suppressor_mono", "ports": ("Input", "Output"),
        "url": "https://github.com/werman/noise-suppression-for-voice/releases/download/v1.22/linux-rnnoise.zip",
        "sha256": "df97df45a4ce81709ec20db75d3f771e4fcad33c5b863d1c29a87e9a49f186aa", "member": "linux-rnnoise/ladspa/librnnoise_ladspa.so",
    },
    "deepfilter": {
        "file": "libdeep_filter_ladspa.so", "label": "deep_filter_mono", "ports": ("Audio In", "Audio Out"),
        "url": "https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/"
               "libdeep_filter_ladspa-0.5.6-x86_64-unknown-linux-gnu.so",
        "sha256": "2ca3205c2911d389604a826a240e745597d50252b5cab81c8248252b335e2236", "member": None,
    },
}

BUILTINS = {
    "gain": {"label": "linear", "minimum_version": (0, 3, 84)},
    "highpass": {"label": "bq_highpass"},
    "lowpass": {"label": "bq_lowpass"},
    "bandpass": {"label": "bq_bandpass"},
    "lowshelf": {"label": "bq_lowshelf"},
    "highshelf": {"label": "bq_highshelf"},
    "peaking": {"label": "bq_peaking"},
    "notch": {"label": "bq_notch"},
    "noisegate": {"label": "noisegate", "minimum_version": (1, 5, 81)},
    "delay": {"label": "delay", "config": {"max-delay": 1}, "minimum_version": (0, 3, 51)},
    "dcblock": {"label": "dcblock", "ports": ("In 1", "Out 1"), "minimum_version": (1, 3, 81)},
    "zeroramp": {"label": "zeroramp", "minimum_version": (1, 5, 81)},
    "clamp": {"label": "clamp", "minimum_version": (0, 3, 84)},
}

PACKAGE_MANAGERS = {
    "apt-get": (("install", "-y"), ("remove", "-y")),
    "dnf": (("install", "-y"), ("remove", "-y")),
    "pacman": (("-S", "--noconfirm", "--needed"), ("-R", "--noconfirm")),
}

SYSTEM_PACKAGES = {
    "lsp": {
        "source": "LSP", "file_pattern": "lsp-plugins-ladspa*.so",
        "package_names": {"apt-get": "lsp-plugins-ladspa", "dnf": "lsp-plugins-ladspa", "pacman": "lsp-plugins-ladspa"},
    },
    "swh": {
        "source": "SWH", "file_pattern": "*_[0-9][0-9][0-9][0-9].so",
        "package_names": {"apt-get": "swh-plugins", "dnf": "ladspa-swh-plugins", "pacman": "swh-plugins"},
    },
}

SWH_TITLES = {
    "sc1": "Compressor: simple (SC1)",
    "sc4m": "Compressor: mono (SC4)",
    "dysonCompress": "Compressor: Dyson",
    "satanMaximiser": "Compressor: extreme (Satan Maximiser)",
    "fastLookaheadLimiter": "Limiter: lookahead",
    "hardLimiter": "Limiter: hard",
    "gate": "Noise gate: mono",
    "se4": "Expander: stereo (SE4)",
    "transient": "Transient shaper",
    "amp": "Volume: amplifier",
    "mbeq": "EQ: 15 bands",
    "singlePara": "EQ: parametric, 1 band",
    "triplePara": "EQ: parametric, 3 bands and shelves",
    "dj_eq_mono": "EQ: DJ mixer, mono",
    "lowpass_iir": "Low-pass: steep (Chebyshev)",
    "buttlow_iir": "Low-pass: smooth (Butterworth)",
    "highpass_iir": "High-pass: steep (Chebyshev)",
    "butthigh_iir": "High-pass: smooth (Butterworth)",
    "bandpass_iir": "Band-pass: steep (Chebyshev)",
    "bandpass_a_iir": "Band-pass: analog style",
    "notch_iir": "Notch: steep (Chebyshev)",
    "svf": "Synth filter: state variable",
    "hermesFilter": "Synth filter: Pro Tone style",
    "lsFilter": "Synth filter: sampler style",
    "comb": "Comb filter: basic",
    "comb_n": "Comb filter: with decay, basic quality",
    "comb_l": "Comb filter: with decay, medium quality",
    "comb_c": "Comb filter: with decay, high quality",
    "allpass_n": "All-pass delay: basic quality",
    "allpass_l": "All-pass delay: medium quality",
    "allpass_c": "All-pass delay: high quality",
    "dcRemove": "DC offset remover",
    "declip": "Click remover",
    "gverb": "Reverb: room",
    "plate": "Reverb: metal plate",
    "imp": "Reverb: impulse responses",
    "delay_n": "Delay: basic quality",
    "delay_l": "Delay: medium quality",
    "delay_c": "Delay: high quality",
    "fadDelay": "Delay: variable length",
    "tapeDelay": "Delay: tape echo",
    "revdelay": "Delay: reversed",
    "delayorama": "Delay: many echoes",
    "flanger": "Flanger: standard",
    "djFlanger": "Flanger: DJ mixer",
    "giantFlange": "Flanger: very long",
    "retroFlange": "Flanger: tape style",
    "multivoiceChorus": "Chorus: multiple voices",
    "lfoPhaser": "Phaser: automatic sweep",
    "autoPhaser": "Phaser: follows the volume",
    "fourByFourPole": "Phaser: manual, 4 stages",
    "pitchScale": "Pitch shifter: standard",
    "pitchScaleHQ": "Pitch shifter: high quality",
    "amPitchshift": "Pitch shifter: low CPU",
    "divider": "Octave down",
    "harmonicGen": "Harmonics generator",
    "ringmod_1i1o1l": "Ring modulator: robot voice",
    "valve": "Distortion: tube saturation",
    "valveRect": "Distortion: tube power sag",
    "foverdrive": "Distortion: overdrive",
    "foldover": "Distortion: foldover",
    "chebstortion": "Distortion: follows the volume (Chebyshev)",
    "crossoverDist": "Distortion: crossover",
    "diode": "Distortion: diode",
    "shaper": "Distortion: wave shaper",
    "sinusWavewrapper": "Distortion: sine wrapping",
    "pointerCastDistortion": "Distortion: digital noise",
    "sifter": "Distortion: signal sifter",
    "decimator": "Lo-fi: bit crusher",
    "smoothDecimate": "Lo-fi: low sample rate",
    "alias": "Lo-fi: aliasing",
    "gsm": "Lo-fi: mobile phone (GSM)",
    "vynil": "Lo-fi: vinyl record",
    "gong": "Gong: metal resonance",
    "inv": "Utility: invert phase",
}

UNSUPPORTED_FILTERS = (
    "lsp_*_stereo", "lsp_*_lr", "lsp_*_ms", "lsp_sc_*", "lsp_*ringmod_sc_*", "lsp_ab_tester_*", "lsp_crossover_*",
    "lsp_latency_meter", "lsp_mixer_*", "lsp_noise_generator_*", "lsp_oscillator_*", "lsp_oscilloscope_*",
    "lsp_phase_detector", "lsp_spectrum_analyzer_*", "lsp_stereo_scissors",
    "swh_sc2", "swh_sc3", "swh_sc4", "swh_stereo_gate", "swh_dj_eq", "swh_bwxover_iir", "swh_combSplitter",
    "swh_modDelay", "swh_lcrDelay", "swh_artificialLatency", "swh_rateShifter", "swh_bodeShifter",
    "swh_bodeShifterCV", "swh_ringmod_2i1o", "swh_vocoder", "swh_karaoke", "swh_gongBeater", "swh_matrix*",
    "swh_split", "swh_surroundEncoder", "swh_xfade*", "swh_hilbert", "swh_zm1", "swh_decay", "swh_const",
    "swh_freqTracker", "swh_stepMuxer", "swh_waveTerrain", "swh_fmOsc", "swh_debug",
)

ADVANCED_FILTERS = (
    "dcblock", "zeroramp",
    "lsp_beat_breather_*", "lsp_comp_delay_*", "lsp_surge_filter_*",
    "swh_svf", "swh_hermesFilter", "swh_lsFilter", "swh_comb*", "swh_allpass_*", "swh_dcRemove",
    "swh_harmonicGen", "swh_valveRect", "swh_sinusWavewrapper", "swh_pointerCastDistortion", "swh_sifter",
    "swh_gong", "swh_inv",
)

PACKAGES = {
    "rnnoise": ("RNNoise", "Light noise suppression for voice. GPL-3.0, installed for your user only.",
                ("rnnoise",)),
    "deepfilter": ("DeepFilterNet", "Stronger noise suppression that uses more CPU. 53 MB, MIT or Apache-2.0, "
                   "installed for your user only.", ("deepfilter",)),
    "lsp": ("LSP plugins", "A large, actively maintained collection: dynamics, EQ, delay, loudness and more. "
            "LGPL-3.0, installed for all users, asks for your password.", ()),
    "swh": ("SWH plugins", "A large collection of effects: dynamics, EQ, reverb, delay, distortion and more. "
            "GPL, installed for all users, asks for your password.", ()),
}

FILTERS = {
    "rnnoise": ("Noise suppression (RNNoise)", [FilterControl("VAD Threshold (%)", "Voice threshold (%)", 0, 99, 85)]),
    "deepfilter": ("Noise suppression (DeepFilterNet)", [
        FilterControl("Attenuation Limit (dB)", "Max reduction (dB)", 0, 100, 60)]),
    "gain": ("Gain (PipeWire)", [FilterControl("Mult", "Gain (dB)", -60, 30, 0)]),
    "highpass": ("High-pass (PipeWire)", [
        FilterControl("Freq", "Cutoff (Hz)", 20, 500, 80),
        FilterControl("Q", "Q", 0.1, 10, 0.71)]),
    "lowpass": ("Low-pass (PipeWire)", [
        FilterControl("Freq", "Cutoff (Hz)", 1000, 20000, 12000),
        FilterControl("Q", "Q", 0.1, 10, 0.71)]),
    "bandpass": ("Band-pass (PipeWire)", [
        FilterControl("Freq", "Center (Hz)", 100, 8000, 1000),
        FilterControl("Q", "Q", 0.1, 10, 0.71)]),
    "lowshelf": ("Low shelf (PipeWire)", [
        FilterControl("Freq", "Frequency (Hz)", 20, 1000, 150),
        FilterControl("Gain", "Gain (dB)", -24, 24, 0),
        FilterControl("Q", "Q", 0.1, 10, 0.71)]),
    "highshelf": ("High shelf (PipeWire)", [
        FilterControl("Freq", "Frequency (Hz)", 1000, 16000, 6000),
        FilterControl("Gain", "Gain (dB)", -24, 24, 0),
        FilterControl("Q", "Q", 0.1, 10, 0.71)]),
    "peaking": ("Peaking EQ (PipeWire)", [
        FilterControl("Freq", "Center (Hz)", 20, 20000, 1000),
        FilterControl("Gain", "Gain (dB)", -24, 24, 0),
        FilterControl("Q", "Q", 0.1, 10, 1)]),
    "notch": ("Notch (PipeWire)", [
        FilterControl("Freq", "Center (Hz)", 20, 16000, 50),
        FilterControl("Q", "Q", 1, 50, 10)]),
    "delay": ("Delay (PipeWire)", [FilterControl("Delay (s)", "Delay (ms)", 0, 1, 0.1)]),
    "dcblock": ("DC blocker (PipeWire)", [FilterControl("R", "Bass kept (R)", 0.9, 0.999, 0.995)]),
    "zeroramp": ("Click smoothing (PipeWire)", [
        FilterControl("Gap (s)", "Shortest silence (ms)", 0.0001, 0.02, 0.000666),
        FilterControl("Duration (s)", "Fade (ms)", 0.0001, 0.02, 0.000666)]),
    "clamp": ("Hard clip (PipeWire)", [
        FilterControl("Min", "Negative limit", -1, 0, -0.9),
        FilterControl("Max", "Positive limit", 0, 1, 0.9)]),
    "noisegate": ("Noise gate (PipeWire)", [
        FilterControl("Open Threshold", "Open threshold (%)", 0, 0.2, 0.04),
        FilterControl("Close Threshold", "Close threshold (%)", 0, 0.2, 0.03),
        FilterControl("Attack (s)", "Attack (ms)", 0, 0.5, 0.005),
        FilterControl("Hold (s)", "Hold (ms)", 0, 1, 0.05),
        FilterControl("Release (s)", "Release (ms)", 0, 1, 0.01)]),
}