# Credits and third-party notices

**ClawPal was created by [MinimalPulse](https://minimalpulse.com/).**
Copyright © 2026 MinimalPulse and contributors. Original code and crab artwork
use GPLv3, with an additional ESP-IDF linking permission for the firmware. This
copy belongs to a Linux fork (see README.md); it is not an official ClawPal release.

## Artwork and integration marks

- **Crab sprite sheets:** original artwork supplied by MinimalPulse, distributed
  with ClawPal under GPLv3. Preserve authorship. Trademark rights are separate.
- **Spotify logo:** Spotify's mark, used to identify the Spotify integration.
  [Brand and design guidelines](https://developer.spotify.com/documentation/design).
  The mark is not licensed under ClawPal's GPL license. No endorsement is claimed.
- **OpenAI / Codex logo:** OpenAI's mark, used to identify the Codex integration.
  [OpenAI brand guidelines](https://openai.com/brand/). The mark is not licensed
  under ClawPal's GPL license. No endorsement is claimed.
- **Claude / Claude Code logo:** Anthropic’s mark, supplied by the project owner
  as `assets/logos/ClaudeLogo2.png` (current) and `ClaudeLogo.png` (previous), used only to identify the Claude Code integration.
  [Anthropic newsroom and media resources](https://www.anthropic.com/news).
  Copyright and trademark rights remain with Anthropic; the mark is outside
  ClawPal’s GPL grant. No affiliation or endorsement is claimed.
- **Montserrat Medium and Light:** copyright holders and Reserved Font Names are
  listed in [the SIL Open Font License](LICENSES/Montserrat-OFL.txt). Generated
  bitmap fonts derive from these fonts; original font sources are included in
  assets/fonts.
- **Archivo:** copyright holders are listed in
  [the SIL Open Font License](LICENSES/Archivo-OFL.txt). The heavy display type of
  the Crab v2 and Crastudio looks is generated from the variable font in
  assets/fonts by `scripts/generate_display_fonts.py`.
- **Weather and app symbols:** drawn in ClawPal source; the third-party logos
  above remain unchanged in color and proportions.

The project owner confirms that the Spotify and Codex logo files came from their official brand
resources and were reduced in resolution by the owner. Their original colors
and proportions are preserved. Generated firmware renditions only adapt pixel
format and size. The linked brand guidelines still govern their use; these
notices do not grant additional rights to the marks.

## Weather and locations

Weather data by **[Open-Meteo](https://open-meteo.com/)**, licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)
([full text](LICENSES/CC-BY-4.0.txt)). ClawPal selects and summarizes forecasts,
rounds values, assigns condition artwork and optionally converts Celsius to
Fahrenheit. Cached forecasts may be older than the latest provider data.
Location data comes from **[GeoNames](https://www.geonames.org/)** through
Open-Meteo's geocoding service, under GeoNames' [CC BY terms](https://www.geonames.org/export/).
Attribution is on the display's About page.
Open-Meteo's [hosted API terms](https://open-meteo.com/en/terms) are separate from
the data license: its free service is for noncommercial use and has usage limits.
Commercial deployments need an appropriate provider arrangement.

Time zone rules come from the [IANA tz database](https://www.iana.org/time-zones), which is in the
public domain: the Linux host reads the PC's own zone file and sends the display its POSIX rule.

## Synced lyrics

The display's Lyrics view shows lyrics from **[LRCLIB](https://lrclib.net/)**, a free, open lyrics
database written by its community, when the PC sends them. This fork's Linux host doesn't fetch
lyrics yet. ClawPal doesn't bundle, host or redistribute any lyrics. LRCLIB's pages state no license
for the lyrics themselves; they remain their writers' and publishers' work. The credit "Lyrics:
LRCLIB" appears in the display's Lyrics view.

## Display firmware

- **LVGL 8.4.0**, LVGL Kft, [MIT](LICENSES/LVGL-MIT.txt), source in
  vendor/components/lvgl__lvgl, upstream commit `4495f428630cc1741bd8bfd977f080e8460e8e8d`.
  Three unused demo fonts whose licenses forbid redistribution are removed from
  the vendored copy: `src/extra/libs/freetype/arial.ttf`, `src/font/korean.ttf`
  and `scripts/built_in_font/SimSun.woff`. No ClawPal build uses them.
- **Font Awesome Free 5** symbol glyphs, Fonticons, Inc., embedded in LVGL's
  built-in Montserrat bitmap fonts, which the display uses as symbol fallbacks.
  Fonts: [SIL OFL 1.1](LICENSES/FontAwesome-OFL.txt); icons:
  [CC BY 4.0](LICENSES/CC-BY-4.0.txt). https://fontawesome.com/license/free
- **Espressif touch components**: esp_lcd_touch 1.1.2, GT911 1.1.1~1;
  Apache-2.0. Source and license notices are in vendor/components.
- **Espressif ELF loader 2.1.0** (espressif/elf_loader, esp-iot-solution commit
  `cc06c1c383ba78f913596a176a4513c07657ede5`): Apache-2.0, source and license in
  vendor/components/espressif__elf_loader. It loads the display's native plugins. The vendored
  copy drops the upstream tests and build helpers, and its CMakeLists.txt defines the version
  itself instead of through espressif/cmake_utilities.
- **Waveshare display / Espressif LVGL port**: original source notices retained
  in firmware/components/board; CC0-1.0 and Apache-2.0.
  [Upstream demo archive](https://files.waveshare.com/wiki/ESP32-S3-Touch-LCD-4.3B/ESP32-S3-Touch-LCD-4.3B-BOX-Demo.zip),
  SHA-256 `57186c266f5ed5d9cd22b80b3d3d1d19d54dec2449d7ec220c8b3abc60ee0092`.
- **ESP-IDF 5.5.2**, Espressif and contributors: Apache-2.0 plus individual
  component licenses, including FreeRTOS, lwIP, Mbed TLS, cJSON, newlib and
  wpa_supplicant. Source headers retain component authorship.
  [Matching SDK source](https://github.com/espressif/esp-idf/tree/v5.5.2).

Third-party material keeps its own copyrights and licenses. Its authors are
credited for their components; this is not an endorsement or a claim that
integration providers contributed to ClawPal. Full license texts are in LICENSES/
and beside each vendored component.

## Claude Code integration

ClawPal uses Anthropic’s documented [status-line fields](https://code.claude.com/docs/en/statusline)
and [session hooks](https://code.claude.com/docs/en/hooks). Claude Code is installed
separately and is not bundled or relicensed. Optional live account limits use
`GET https://api.anthropic.com/api/oauth/usage`, an undocumented endpoint also
used by Claude Desktop. This option is off by default. When enabled, the Linux host
reads Claude Code's existing access token (`~/.claude/.credentials.json`) in memory and
sends it only to that fixed HTTPS endpoint, without redirects. Tokens are never
saved by ClawPal, included in logs, or sent to the display. Claude owns login
and token renewal. No inference requests are made. See the Claude Code section of
[linux/README.md](linux/README.md).

[Clawdmeter by HermannBjorgvin](https://github.com/HermannBjorgvin/Clawdmeter)
was reviewed as a reference for the usage-meter idea. No Clawdmeter source,
artwork, binaries or dependency is included; ClawPal’s bridge is original code.
