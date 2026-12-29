# PipeMixer

PipeMixer is a lightweight audio mixer for Linux and PipeWire that routes apps and microphones to any output, with virtual microphones, filters, hotkeys and custom scripts.

I made it because I missed Voicemeeter when I left Windows, and the replacements I found were hard to use, buggy or missing features.

The interface is simple: things that make sound are on the left, places to send it are on the right, and you click to connect them.

![Screenshot of the main window](assets/PipeMixer.png)

## Features

### Routing

- Connect any app or microphone to one or several outputs
- Virtual microphones that you can use in any app, for calls, games, streaming or recording
- Works like a patchbay that enforces your connections: while PipeMixer is open, what you connect stays connected and what you turn off stays off, even if an app restarts

### Volume

- Volume, mute and peak meter for each device
- Volume up to 150%
- Priority: lowers the other sources of an output while the ones you choose are heard, like music going down when you talk

### Filters

- Add filters to any app or microphone, like EQ, delay or a noise gate
- Two noise suppressors for your voice, installed from the app: RNNoise, which is lighter, and DeepFilterNet, which is stronger but uses more CPU
- Hear each change immediately and see it in a spectrum analyzer
- Undo and redo
- Copy and paste settings as text

You can also install two free plugin collections to get many more filters:

- **LSP (Linux Studio Plugins):** tools for controlling and shaping sound, like compressors, limiters and equalizers
- **SWH (Steve Harris' plugins):** mostly effects, like reverb, pitch shifting and distortion

### Automation

- Global hotkeys on X11 and Wayland
- Scripts that you build by choosing actions from menus, so you don't need to know how to code. If you do, you can write them in Lua ([documentation](SCRIPTING.md))
- Control from the terminal or a local WebSocket

### Performance

- About 100 MB of RAM
- 0.00% CPU while in the tray or minimized, 0.07% with priority on
- Connections, filters and virtual microphones keep working after you close it

Filters use extra CPU and RAM, depending on which ones you add, most of them are very lightweight too.

## Install

You need PipeWire and Python 3.10 or newer.

```sh
git clone https://github.com/SamiraUrzua/PipeMixer.git
cd PipeMixer
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py
```

Some built-in filters, like Gain and Noise gate, need a newer PipeWire than some distros include. PipeMixer hides the ones that yours doesn't support, and the SWH plugins include both.

## Tested on

- Linux Mint 22.3
- Ubuntu 24.04 (GNOME)
- Debian 12 (GNOME) and Debian 13 (KDE)
- Fedora Workstation (GNOME) and Fedora i3 Spin
- Arch Linux and EndeavourOS

It works on X11 and Wayland.

## License

[Apache-2.0](LICENSE)