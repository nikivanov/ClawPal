# Display UI simulator

This runs the actual LVGL UI, assets and translations on Linux with synthetic, anonymous telemetry, at the display's
800 × 480. It exercises every app, scroll gestures, timer and music buttons, the Apps footer, alerts and the offline
Clock fallback.

```sh
python -m pip install --require-hashes -r tests/simulator/requirements.txt   # zig, once (the devcontainer does it)
python tests/simulator/run.py
```

`run.py` builds `.sim-output/clawpal_sim` (`build.py`) and runs every check in each look, then writes
`.sim-output/contact-sheet.html` with every frame. Each run is `clawpal_sim <dir> <look>`, plus:

- `- printer`: the Printer app on its own: automatic opening, switching printers, the Apps tile, the paused, finished
  and failed alerts and the offline and empty states, with fictional printers.
- `- pins`: the Pins app on its own: the empty state, one pin, 1:1 viewing and panning, a new pin opening the app by
  itself, arrows and swipes, removing one pin and Remove all, and the offline state. Its pictures are fictional JPEGs
  in `pins/`, decoded by the firmware's own decoder.
- `- lyrics`: the Media app's Lyrics view (timing, seeks, pauses, plain and missing lyrics), into `frames-lyrics`.
- `- app <key>`: one app's scene from `scenes/<key>.c`.

It does not emulate the LCD, touch controller, power circuit or PSRAM hardware. Outputs are ignored under
`.sim-output/`.
