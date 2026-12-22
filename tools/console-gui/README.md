# PiCCANTE Console GUI

A local web page for the PiCCANTE command console. It talks to the Pico over USB, so it works on
every board, with or without WiFi.

- Live terminal with command history
- CAN buses: status, frame counts, bitrate, enable/disable
- Settings: idle sleep, LED, log level, bitrate lock, ELM327 bus, echo
- WiFi (W boards): off, access point, or join a network; Telnet on/off and port
- Reconnects by itself when the Pico restarts, and reminds you about unsaved changes

## Run it

Needs Python 3.9 or newer.

**Windows:** double-click `start.bat`.

**Any platform:**

```bash
pip install -r requirements.txt
python server.py
```

Your browser opens at <http://127.0.0.1:8765>. The command port is found automatically. If the wrong
one is picked, or you have several boards, name it: `python server.py --port COM12` (or
`/dev/ttyACM0`). Other options: `--http-port`, `--no-browser`.

## Good to know

- Only one program can use the command port at a time. Close the GUI before connecting SavvyCAN.
- Changes apply immediately but are lost on restart until you press **Save**.
- The server only listens on this computer and rejects requests from other websites.
- WiFi passwords are masked in the terminal.
- **Access point has no IP address?** On a Pico W this was fixed by `set_num_busses 1`, which frees the
  radio but leaves one CAN bus. See [Alia5/PiCCANTE#25](https://github.com/Alia5/PiCCANTE/issues/25).
- **Joining a network failed?** `wifi connect` currently blocks the console until it succeeds. The GUI
  gives up after 45 seconds and asks you to replug the Pico.
- Network names, and access point passwords, can't contain spaces.

## Tests

No hardware needed:

```bash
python -m unittest -v
```
