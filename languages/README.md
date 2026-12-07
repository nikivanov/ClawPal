# ClawPal languages

All ClawPal-owned user-facing text lives in this folder. `en.json` is the source catalog; `pl.json` is the complete Polish translation. Their `display` section holds every device app, weather descriptions, dates, crab captions and connection states; `display_studio` holds the Studio look's calmer wording where it differs.

Protocol identifiers, JSON field names, commands, file paths, hardware names, diagnostic logs and external content (song titles, task names, SSIDs, locations) are not translated. Numbers and technical units are kept separate from translatable prose.

The display's language is one of its settings (`GET`/`POST /settings`) and stays stored through restarts and flashing. Missing keys in an added language fall back to English; a missing saved language falls back safely as well.

## Add a language

1. Copy `en.json` to a file such as `de.json`. Save UTF-8. Set `meta.code` to the filename without `.json`, `meta.name` to the language's native name. Keep `direction` as `ltr`.
2. Translate the values in `display` (and `display_studio`). Keep all keys unchanged. Do not translate the `formats` metadata from the English template.
3. Preserve placeholders: firmware `%s`, `%lu`, `%u`, `%.0f`, `%02d` must keep the original order and types. `%%` means a literal percent in a formatted firmware string. Preserve meaningful leading/trailing spaces and `\n` line breaks.
4. If new characters are needed, run `python scripts/generate_language_fonts.py --converter /path/to/lv_font_conv.js` with Node.js and `lv_font_conv` 1.5.3. The included Montserrat font supports Latin scripts, including Polish. The fonts also carry the Cyrillic letters of Russian, Ukrainian and Belarusian, for text the PC sends such as track titles; the display's own languages stay English and Polish. In the devcontainer the converter is `/usr/local/lib/node_modules/lv_font_conv/lv_font_conv.js`. The generator rejects characters absent from the font. Adding other writing systems requires a suitable licensed font and layout review; right-to-left layouts are not implemented yet.
5. Run `python scripts/generate_languages.py`. The build discovers every `languages/*.json` automatically; no source-code registration is needed.
6. Build and flash the firmware (`python scripts/build-firmware.py --flash /dev/ttyACM0`). Catalogs and fonts are compiled in, so changing JSON on disk does not change a display until it is flashed.

`python scripts/generate_languages.py --check` verifies generated catalogs, lookup keys, placeholder compatibility and glyph coverage. `python tests/simulator/run.py` renders every app with the translations. Inspect them on the 800 × 480 display. Keep crab captions short (roughly 30 characters); use concise labels for device buttons and forecast columns.

Do not edit `firmware/main/language/buddy_language_data.*` or generated font C files by hand. Edit this folder and regenerate instead. The generated sources are committed so ordinary firmware builds do not need the font converter.
