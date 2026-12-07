# Adding an app

This guide builds a small app called **Hello** from nothing to your desk. The PC sends it a line
of text and a number, and the display shows them: "Hello from DESK" and how many minutes the PC
has been on. It's small on purpose, but it touches every part a real app needs: a page for each
look, data from the PC, strings in two languages, a simulator scene, tests and flashing.

You need the tools from [BUILDING.md](BUILDING.md). Python and the simulator are enough for most
of the way; ESP-IDF comes in at the end.

## 1. Make it

```sh
python scripts/new-app.py hello --name Hello
```

The key, `hello`, is how settings, telemetry and the PC name the app. Pick it carefully:
once an app is released, its key never changes. It's 2 to 15 lower-case letters, digits or
underscores.

The script writes four files of the app's own:

| File | What it is |
| --- | --- |
| `firmware/main/apps/hello/buddy_hello_app.c` | The display app: its page, layouts and entry |
| `firmware/main/apps/hello/buddy_hello_telemetry.c` | Reads the app's part of each telemetry frame |
| `tests/simulator/scenes/hello.c` | A simulator scene that checks the page and saves pictures |
| `tests/firmware_host/apps/hello.c` | Host checks for the telemetry reader |

And it adds one line or block in each shared list:

| File | What it adds |
| --- | --- |
| `firmware/main/ui/buddy_apps.c` | The app in the display's app list |
| `firmware/main/network/buddy_telemetry_sections.c` | Its telemetry object and reader |
| `firmware/main/include/buddy_model.h` | `buddy_hello_t`, its data, in every frame's `buddy_stats_t` |
| `languages/en.json`, `languages/pl.json` | Its strings; the display's catalog is regenerated |

That's the whole app. It builds and passes its checks as it is, so try it before changing anything
(step 7), then make it yours. To take it all out again:

```sh
python scripts/new-app.py --remove hello
```

## 2. The display app

An app is one `buddy_app_def_t` (see `firmware/main/ui/buddy_app.h`, which explains every field):

```c
const buddy_app_def_t buddy_hello_app = {
    .id = 12, .key = "hello",
    .name = BT_APP_HELLO_NAME, .short_name = BT_APP_HELLO_NAME, .description = BT_APP_HELLO_DESCRIPTION,
    .sizes = BUDDY_APP_SIZE_ALL,
    .icon = icon,
    .create = create, .layout = layout, .theme = theme, .show = show,
    .update = update, .connection = connection, .refresh = refresh,
    .status = status,
};
```

The shell builds the Apps menu, Home, the footer and the offline screen from the app list, so the
app gets all of those without asking. It only fills in the hooks it needs:

- `create` builds the page once at start, hidden.
- `show` shows or hides it.
- `update` gets every telemetry frame; `connection` hears when the PC comes and goes; `refresh`
  redraws when settings or the connection change.
- `status` is the short line on the app's Apps tile and Home row.
- `icon` draws line art on a 100 × 100 grid with `buddy_icon_line` and `buddy_icon_box`.

`id` is a number below 32 that the script picked; the shell uses it to index its tables. Leave it.

Other hooks are there when you need them: `second` for countdowns, `wants_screen` and
`auto_open` to open by itself, `footer` for a note in the footer, `mascot` to set the crab's mood.
`flags` can add `BUDDY_APP_OFFLINE` so the app can be the one shown while the PC is away. Look
at the built-in apps in `firmware/main/apps/` for each of them; Audio
(`apps/audio/buddy_audio_app.c`) is the shortest.

### Every screen size

The display is 800 × 480, and the footer takes the bottom 44 pixels. `create` lays the page out for it. The code
still has the original's layouts for 480 × 480 and 320 × 240 screens (`layout`, `.sizes`), which this fork's single
board never uses; a new app can leave `layout` out and set `.sizes = BUDDY_APP_SIZE_WIDE`.

### Every look

ClawPal has four looks: Crab, Studio, Crab v2 and Crastudio. Colours come from the look, so use
the `BUDDY_COLOR_*` roles in `ui/buddy_theme.h`, never fixed colours. Then let the look adjust
the type in `theme`, which runs once every page exists:

```c
static void theme(void)
{
    buddy_theme_heading(app.heading);  /* the look's heading voice */
    buddy_theme_numerals(app.count);   /* light numerals in looks that have them */
    buddy_theme_type(app.page);        /* heavy display type in looks that use it */
}
```

Two more: `buddy_theme_round(radius)` gives square looks their square corners, and
`buddy_theme_has_mascot()` says whether the crab may appear (Studio and Crastudio have none, and
the simulator fails any frame that shows one). The cased looks' orange frame is drawn by the
shell around every page, so the app needn't do anything for it.

## 3. Data from the PC

Once a second the PC sends a telemetry frame (`pc.stats` in [PROTOCOL.md](PROTOCOL.md)). Each
app has its own object in it, under its key:

```json
{"type":"pc.stats", "...": "...", "hello":{"text":"Hello from DESK","count":184}}
```

**On the PC**, the Linux host adds it to each frame in `monitor_session`
(`linux/clawpal_linux/__main__.py`), beside the other apps' objects; leaving it out sends nothing:

```python
stats["hello"] = {"text": f"Hello from {socket.gethostname()}",
                  "count": int((time.time() - psutil.boot_time()) // 60)}
```

A real app gets a module of its own, like `media.py` or `printers.py`, with a `sample()` that returns the object or
`None`.

**On the display**, `buddy_hello_telemetry.c` reads it into `stats->hello`:

```c
bool buddy_hello_telemetry(const cJSON *value, buddy_stats_t *stats)
{
    buddy_hello_t *data = &stats->hello;
    memset(data, 0, sizeof(*data));
    if (!value || cJSON_IsNull(value)) return true;   /* this PC app doesn't send it */
    data->present = true;
    return cJSON_IsObject(value) &&
           buddy_json_text(value, "text", data->text, sizeof(data->text)) &&
           buddy_json_uint32(value, "count", 1000000000, &data->count);
}
```

The `buddy_json_*` helpers in `network/buddy_telemetry_parse.h` check every value: text must fit
and be something the display can show, numbers must be in range. Returning false refuses the
whole frame, so do it only for data that can't be trusted, and treat anything missing as empty.
The app then sees the data in `update` and in `buddy_ui_env()->stats`.

Rules for the object, so every PC app works with every display:

- **Missing means "not offered".** A PC that doesn't send it yet is normal; show a waiting state, as
  Hello does, rather than an error.
- **Unknown fields are ignored**, so you can add fields later. Never change what an existing field
  means; add a new one instead.
- **Keep it small.** The whole frame has 4096 bytes (6144 with Claude Code's object), shared with
  every app.
- **Never take a key the frame already uses.** The script and the tests refuse them.

An older display just ignores an object it doesn't know, so a newer host is safe with old firmware too.

## 4. Settings

Switching the app off and putting it on Home come free: the display keeps the keys of the apps switched *off*, so a
new app starts on, and no settings schema change is needed. The host's `apps` and `home` commands set them; add the
key to `APP_KEYS` in `linux/clawpal_linux/config.py` so they accept it.

Choices that only shape what the PC sends belong in the host's config (`config.py`). A setting the display itself
must remember across restarts means a new field in the display's settings and a schema change; see
[the settings rules](#rules) before you go there.

## 5. Strings

Every word the display shows comes from `languages/en.json` and `languages/pl.json`. Its strings
are in `display` and become `BT_` keys (`BT(BT_APP_HELLO_WAITING)`). After editing either file, run:

```sh
python scripts/generate_languages.py
```

It checks that both languages have every key and the same placeholders, and regenerates the
display's catalog in `firmware/main/language/`. Commit those generated files too. Keep display
text short: an Apps tile has room for about 30 characters. Polish
and other Latin letters are in the display's fonts already; other scripts need new fonts
([languages/README.md](../languages/README.md)).

## 6. The simulator

The simulator renders the real display code on your PC:

```sh
python tests/simulator/build.py
.sim-output/clawpal_sim frames crab - app hello
```

That runs `tests/simulator/scenes/hello.c` in the Crab look and saves `hello-waiting.ppm` and
`hello.ppm` in `frames`. Use `studio`, `crabv2` or `crastudio` for the other looks. A scene feeds
the app through `sim_stats()` and `sim_send()`, opens it with `sim_open("hello")`, checks what's
on screen with `sim_shows(...)` and saves pictures with `sim_save(...)`; `sim_scene.h` lists the
rest. Return 0 when everything is as expected, or a number that says what wasn't. Look at the
pictures for every look before you go on.

Adding an app adds a tile to the Apps menu, so the other apps' frames from
`python tests/simulator/run.py` change there, and only there. Everything else must stay the same pixel for
pixel; in particular, the Crab and Studio looks must not change for anything but your app.

## 7. Tests

```sh
python tests/firmware_host/run.py
linux/.venv/bin/python -m unittest discover -s linux/tests
```

The first runs every display parser check, including `tests/firmware_host/apps/hello.c`, and
fuzzes the telemetry parser with 200,000 broken frames; your reader must survive all of them.
Add a check for each field you add, and a host test for the module that builds the object.

## 8. On the display

```sh
python scripts/build-firmware.py --flash /dev/ttyACM0
```

Stop the host first if it runs as a service (`systemctl --user stop clawpal`). Settings survive a flash: the app
starts switched on next to everything the user had. Then start the host again, with the code that sends the app's
data.

## Rules

- **Never rename a key.** Settings, telemetry and the host all name the app by it.
- **Settings never reset on update.** A new app needs no schema change. If you ever change the
  display's settings, the new firmware must still read every older schema, and the host must
  read and write the new one.
- **Old and new keep working together.** Any host with any firmware: a missing object means
  "not offered", unknown ones are ignored.
- **Other apps look the same.** Don't change shared code (the kit, the theme, the shell) in a way
  that moves pixels in other apps; Crab and Studio especially must stay identical.
- **Every look.** Check the app in all four.
- **Keep the display honest.** Show what the PC says, mark data as waiting while it isn't there,
  and never act on the PC's behalf without the user touching the screen.
