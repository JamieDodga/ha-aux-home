# AUX Home for Home Assistant

Control AUX air conditioners that are set up in the **AUX Home** app
(not AC Freedom). AUX Home accounts live on AUX's own cloud, so the
existing AC Freedom based integrations can't log in with them.

This is a Python port of the cloud client from
[AUX Airco for Homey](https://github.com/GijsZwegers/com.zwegersit.auxairco)
by Gijs Zwegers, who reverse engineered the AUX Home protocol.

## What it does

- Power on and off
- Modes: auto, cool, dry, heat, fan only
- Target temperature in half degrees (16 to 32 °C)
- Fan speed: auto, silent, low, medium-low, medium, medium-high, high, turbo
- Up/down and left/right swing: swinging, five fixed positions, or off
- Presets: eco (cool mode only) and sleep (needs the unit running, not in
  auto or fan mode)
- Display light: on, off or automatic
- Sensors: room temperature, and hours running today (resets at midnight)
- Electricity use per unit (energy today and this month, in kWh), if AUX's
  server offers it for your account. Add "Energy this month" to the Energy
  dashboard under Individual devices. If AUX doesn't offer it, these
  sensors simply don't appear and the log says why.
- Checks status every 60 seconds, and spaces commands 3 seconds apart like
  AUX's own app so none get dropped

Swing, presets and the display light are sent to the unit, but AUX's EU
server doesn't report them back, so Home Assistant shows the last setting
it sent. If you change them with the remote or the app, the card won't know.

Not supported: local (LAN) control.

The command names for swing, eco, sleep and the display come from
[MemMori1/AuxAC](https://github.com/MemMori1/AuxAC)'s protocol notes for
AUX's Chinese app, which uses the same control API.

## Install with HACS

1. HACS > three dots > Custom repositories.
2. Add `https://github.com/Jamiedodga/ha-aux-home` with type **Integration**.
3. Find **AUX Home** in HACS, download it, and restart Home Assistant.
4. Settings > Devices & services > Add integration > **AUX Home**.
5. Sign in with your AUX Home email and password, and pick the country
   your account is in.

## Tips

- Phone-number-only accounts can't sign in. Add an email in the app first.
- The phone app and Home Assistant sign each other out if they use the same
  account. Make a second AUX Home account, share your air conditioners with
  it in the app (and accept the invite on that account), then use that one
  here.
- Already set up with your main account? Open the integration, tap the three
  dots on the account and choose **Reconfigure** to switch to the second
  account. Your devices, rooms, entity IDs and dashboards stay as they are.
  It checks the new account can see every air conditioner first.
- If AUX rejects the password, Home Assistant stops trying and asks you to
  sign in again, so the account doesn't get locked.
- Having trouble? Turn on debug logging on the integration's page, reproduce
  the problem, then use **Download diagnostics**. Your email, password,
  token and device IDs are removed from it.

## Licence

MIT. See [LICENSE](LICENSE).
