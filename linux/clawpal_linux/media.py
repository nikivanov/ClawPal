"""The Media app's PC side: what is playing, from any MPRIS player on the session D-Bus (the interface
GNOME's own media controls use), and the display's play/pause, skip, seek, shuffle, repeat and volume
taps sent back to it. Ported from the Windows companion's MediaSessions.cs (since removed); the wire is the same `music` object.

Players are read once a second. A playing one wins, the one that started playing last first; otherwise
the one that played last. The cover comes from the track's `mpris:artUrl`, cut to a 160 px square.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .protocol import limit_text

log = logging.getLogger(__name__)

PREFIX = "org.mpris.MediaPlayer2."
OBJECT = "/org/mpris/MediaPlayer2"
ROOT = "org.mpris.MediaPlayer2"
PLAYER = "org.mpris.MediaPlayer2.Player"
PROPERTIES = "org.freedesktop.DBus.Properties"
# playerctld mirrors whichever player is active; reading it too would show every player twice.
IGNORED = {PREFIX + "playerctld"}
CALL_TIMEOUT_S = 2.0
COVER_SIZE = 160
COVER_BYTES = 8 << 20
COVER_ATTEMPTS = 3
MAX_SECONDS = 604800
LOOP_REPEAT = {"None": 0, "Track": 1, "Playlist": 2}
# What the display's repeat button does next, as the Windows app does: list, track, off.
NEXT_LOOP = {"Playlist": "Track", "Track": "None", "None": "Playlist"}
# Identities that name the same browsers the Windows app names more shortly.
SOURCES = {"Mozilla Firefox": "Firefox", "Google Chrome": "Chrome", "Chromium": "Chromium", "Brave Browser": "Brave"}


@dataclass(frozen=True)
class PlayerState:
    name: str
    identity: str = ""
    status: str = "Stopped"
    title: str = ""
    artist: str = ""
    album: str = ""
    track_id: str = ""
    length_us: int = 0
    position_us: int = 0
    can_play: bool = False
    can_pause: bool = False
    can_next: bool = False
    can_previous: bool = False
    can_seek: bool = False
    can_control: bool = False
    shuffle: bool | None = None
    loop: str | None = None
    volume: float | None = None
    art_url: str = ""

    @property
    def playing(self) -> bool:
        return self.status == "Playing"

    @property
    def track_key(self) -> tuple:
        return (self.name, self.title, self.artist, self.album, self.art_url)


@dataclass(frozen=True)
class Cover:
    id: int
    size: int
    pixels: bytes  # RGB565, little-endian
    color: int     # an accent picked from it, 0 for a grey cover


def plain(value):
    """D-Bus variants all the way down, as plain Python values."""
    value = getattr(value, "value", value)
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value


def _number(value, default=0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def player_state(name: str, identity: str, properties: dict) -> PlayerState:
    """One player from its Player interface's properties (GetAll, unwrapped)."""
    metadata = properties.get("Metadata") or {}
    artists = metadata.get("xesam:artist") or []
    if isinstance(artists, str):
        artists = [artists]
    volume = properties.get("Volume")
    can_control = bool(properties.get("CanControl", True))
    return PlayerState(
        name=name, identity=identity, status=str(properties.get("PlaybackStatus") or "Stopped"),
        title=str(metadata.get("xesam:title") or ""), artist=", ".join(str(a) for a in artists if a),
        album=str(metadata.get("xesam:album") or ""), track_id=str(metadata.get("mpris:trackid") or ""),
        length_us=max(_number(metadata.get("mpris:length")), 0), position_us=max(_number(properties.get("Position")), 0),
        can_play=can_control and bool(properties.get("CanPlay")), can_pause=can_control and bool(properties.get("CanPause")),
        can_next=can_control and bool(properties.get("CanGoNext")),
        can_previous=can_control and bool(properties.get("CanGoPrevious")),
        can_seek=can_control and bool(properties.get("CanSeek")), can_control=can_control,
        shuffle=properties["Shuffle"] if isinstance(properties.get("Shuffle"), bool) else None,
        loop=properties["LoopStatus"] if properties.get("LoopStatus") in LOOP_REPEAT else None,
        volume=float(volume) if isinstance(volume, (int, float)) and not isinstance(volume, bool) else None,
        art_url=str(metadata.get("mpris:artUrl") or ""))


def source_name(identity: str) -> str:
    identity = identity.strip()
    return limit_text(SOURCES.get(identity, identity), 31)


def choose(players: list[PlayerState], last_playing: dict[str, float]) -> PlayerState | None:
    """A playing player wins (the latest to start); then the one that played last; then any."""
    if not players:
        return None
    playing = [p for p in players if p.playing]
    if playing:
        return max(playing, key=lambda p: last_playing.get(p.name, 0.0))
    return max(players, key=lambda p: (last_playing.get(p.name, 0.0), p.status == "Paused"))


def _seconds(microseconds: int) -> int:
    return min(max(microseconds // 1_000_000, 0), MAX_SECONDS)


def music_section(player: PlayerState | None, control: tuple[int, bool, str], cover: Cover | None,
                  muted_volume: bool = False) -> dict:
    """The `music` object of pc.stats (Protocol.MusicStats in snake_case)."""
    control_id, control_ok, control_error = control
    if player is None:
        return {"running": False, "available": False, "title": "", "artist": "", "album": "", "playing": False,
                "position_s": 0, "duration_s": 0, "can_play_pause": False, "can_next": False, "can_previous": False,
                "control_id": control_id, "control_ok": control_ok, "control_error": control_error}
    duration = _seconds(player.length_us)
    volume = player.volume
    return {
        "running": True, "available": True,
        "title": limit_text(player.title, 191), "artist": limit_text(player.artist, 127), "album": limit_text(player.album, 127),
        "playing": player.playing, "position_s": min(_seconds(player.position_us), duration) if duration else 0,
        "duration_s": duration,
        "can_play_pause": player.can_pause if player.playing else player.can_play,
        "can_next": player.can_next, "can_previous": player.can_previous,
        "control_id": control_id, "control_ok": control_ok, "control_error": control_error,
        "can_shuffle": player.can_control and player.shuffle is not None, "shuffle": bool(player.shuffle),
        "can_repeat": player.can_control and player.loop is not None, "repeat": LOOP_REPEAT.get(player.loop or "None", 0),
        "can_seek": player.can_seek and duration > 0 and bool(player.track_id),
        "can_volume": player.can_control and volume is not None,
        "volume": round(min(max(volume or 0.0, 0.0), 1.0) * 100), "muted": muted_volume or (volume is not None and volume <= 0),
        "art_color": cover.color if cover else 0, "source": source_name(player.identity), "art_id": cover.id if cover else 0,
    }


# ---- The cover ----

def _hue(r: float, g: float, b: float, high: float, chroma: float) -> float:
    if chroma <= 0:
        return 0.0
    hue = (g - b) / chroma if high == r else (b - r) / chroma + 2 if high == g else (r - g) / chroma + 4
    return hue + 6 if hue < 0 else hue


def _rgb(hue: float, saturation: float, lightness: float) -> int:
    chroma = (1 - abs(2 * lightness - 1)) * saturation
    x = chroma * (1 - abs(hue % 2 - 1))
    m = lightness - chroma / 2
    r, g, b = [(chroma, x, 0.0), (x, chroma, 0.0), (0.0, chroma, x), (0.0, x, chroma), (x, 0.0, chroma)][int(hue)] \
        if int(hue) < 5 else (chroma, 0.0, x)
    channel = lambda value: int(round(min(max(value + m, 0.0), 1.0) * 255))
    return channel(r) << 16 | channel(g) << 8 | channel(b)


def accent_color(rgba: bytes) -> int:
    """MusicContract.AccentColor: the cover's dominant vivid hue, lifted to read on a dark page; 0 if grey."""
    pixels = len(rgba) // 4
    if pixels == 0:
        return 0
    bins = [[0.0, 0.0, 0.0, 0.0] for _ in range(12)]
    total = 0.0
    for i in range(0, pixels * 4, 4):
        r, g, b, alpha = rgba[i] / 255, rgba[i + 1] / 255, rgba[i + 2] / 255, rgba[i + 3] / 255
        high, low = max(r, g, b), min(r, g, b)
        chroma = high - low
        # Vivid mid-tones count most; highlights, shadows and greys barely register.
        weight = chroma * chroma * (1 - abs(high + low - 1)) * alpha
        if weight <= 0:
            continue
        cell = bins[int(_hue(r, g, b, high, chroma) * 2) % 12]
        cell[0] += weight; cell[1] += r * weight; cell[2] += g * weight; cell[3] += b * weight
        total += weight
    if total < pixels * 0.004:
        return 0
    best = max(range(12), key=lambda index: (bins[index][0], -index))
    weight, red, green, blue = bins[best][0], bins[best][1] / bins[best][0], bins[best][2] / bins[best][0], bins[best][3] / bins[best][0]
    high, low = max(red, green, blue), min(red, green, blue)
    lightness = (high + low) / 2
    saturation = 0.0 if high == low else (high - low) / (1 - abs(2 * lightness - 1))
    return _rgb(_hue(red, green, blue, high, high - low), min(max(saturation, 0.5), 0.85), min(max(lightness, 0.58), 0.7))


def rgb565(rgba: bytes) -> bytes:
    out = bytearray(len(rgba) // 2)
    for i, o in zip(range(0, len(rgba), 4), range(0, len(out), 2)):
        value = (rgba[i] >> 3) << 11 | (rgba[i + 1] >> 2) << 5 | rgba[i + 2] >> 3
        out[o] = value & 0xFF
        out[o + 1] = value >> 8
    return bytes(out)


def cover_id(pixels: bytes) -> int:
    """MusicContract.CoverId: a stable positive number for these pixels, so the display redraws only a new cover."""
    value = int.from_bytes(hashlib.sha256(pixels).digest()[:4], "little", signed=True) & 0x7FFFFFFF
    return value or 1


def make_cover(data: bytes, size: int = COVER_SIZE) -> Cover:
    """A picture filling the square: the short side scaled to `size`, the long side cropped in the middle."""
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(data)) as image:
        image = ImageOps.exif_transpose(image).convert("RGBA")
        square = ImageOps.fit(image, (size, size), Image.Resampling.LANCZOS)
        rgba = square.tobytes()
    pixels = rgb565(rgba)
    return Cover(cover_id(pixels), size, pixels, accent_color(rgba))


def read_art(url: str) -> bytes | None:
    """The bytes a player's art URL points at: a local file or an http(s) address."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme == "file":
        path = Path(urllib.parse.unquote(parsed.path))
        return path.read_bytes() if path.is_file() and path.stat().st_size <= COVER_BYTES else None
    if parsed.scheme in ("http", "https"):
        request = urllib.request.Request(url, headers={"User-Agent": "clawpal-linux"})
        with urllib.request.urlopen(request, timeout=10) as response:
            data = response.read(COVER_BYTES + 1)
        return data if len(data) <= COVER_BYTES else None
    return None


# ---- The session bus ----

class Media:
    """Reads MPRIS players and runs the display's media commands. `sample()` gives the `music` object,
    or None when there is no session D-Bus (the display then shows that this PC doesn't offer media)."""

    def __init__(self) -> None:
        self._bus = None
        self._identities: dict[str, str] = {}
        self._last_playing: dict[str, float] = {}
        self._was_playing: dict[str, bool] = {}
        self._current: PlayerState | None = None
        self._control: tuple[int, bool, str] = (0, False, "")
        self._saved_volume: dict[str, float] = {}
        self._cover: Cover | None = None
        self._cover_key: tuple | None = None
        self._cover_attempts = 0
        self._cover_task: asyncio.Task | None = None

    @property
    def cover(self) -> Cover | None:
        return self._cover

    async def start(self) -> bool:
        try:
            from dbus_fast import BusType
            from dbus_fast.aio import MessageBus
            self._bus = await asyncio.wait_for(MessageBus(bus_type=BusType.SESSION).connect(), CALL_TIMEOUT_S)
        except Exception as error:  # no session bus, no permission, no library
            log.warning("No session D-Bus, so no media on the display: %s", error)
            self._bus = None
        return self._bus is not None

    def close(self) -> None:
        if self._cover_task:
            self._cover_task.cancel()
        if self._bus:
            self._bus.disconnect()
            self._bus = None

    async def _call(self, destination: str, path: str, interface: str, member: str, signature: str = "", body=None):
        from dbus_fast import Message, MessageType
        reply = await asyncio.wait_for(self._bus.call(Message(destination=destination, path=path, interface=interface,
                                                              member=member, signature=signature, body=body or [])),
                                       CALL_TIMEOUT_S)
        if reply.message_type == MessageType.ERROR:
            raise ConnectionError(f"{member}: {reply.error_name}")
        return reply.body

    async def _players(self) -> list[PlayerState]:
        names = (await self._call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames"))[0]
        players = []
        for name in sorted(n for n in names if n.startswith(PREFIX) and n not in IGNORED):
            try:
                if name not in self._identities:
                    identity = (await self._call(name, OBJECT, PROPERTIES, "Get", "ss", [ROOT, "Identity"]))[0]
                    self._identities[name] = str(plain(identity))
                properties = plain((await self._call(name, OBJECT, PROPERTIES, "GetAll", "s", [PLAYER]))[0])
                players.append(player_state(name, self._identities[name], properties))
            except (ConnectionError, asyncio.TimeoutError, IndexError, TypeError) as error:
                log.debug("Player %s unreadable: %s", name, error)
        for name in list(self._identities):
            if name not in names:
                self._identities.pop(name, None)
                self._last_playing.pop(name, None)
                self._was_playing.pop(name, None)
                self._saved_volume.pop(name, None)
        return players

    async def sample(self) -> dict | None:
        if not self._bus:
            return None
        try:
            players = await self._players()
        except (ConnectionError, asyncio.TimeoutError, OSError) as error:
            log.warning("Session D-Bus unreadable: %s", error)
            players = []
        now = time.monotonic()
        for player in players:
            # When a player starts playing it becomes the latest; it keeps that time while it plays.
            if player.playing and not self._was_playing.get(player.name):
                self._last_playing[player.name] = now
            self._was_playing[player.name] = player.playing
        self._current = choose(players, self._last_playing)
        self._follow_cover(self._current)
        muted = bool(self._current and self._current.name in self._saved_volume)
        return music_section(self._current, self._control, self._cover, muted)

    def _follow_cover(self, player: PlayerState | None) -> None:
        key = player.track_key if player else None
        if key != self._cover_key:
            self._cover_key, self._cover, self._cover_attempts = key, None, 0
            if self._cover_task:
                self._cover_task.cancel()
                self._cover_task = None
        if player and player.art_url and self._cover is None and self._cover_task is None and self._cover_attempts < COVER_ATTEMPTS:
            self._cover_attempts += 1
            self._cover_task = asyncio.create_task(self._load_cover(key, player.art_url))

    async def _load_cover(self, key: tuple, url: str) -> None:
        try:
            data = await asyncio.to_thread(read_art, url)
            cover = await asyncio.to_thread(make_cover, data) if data else None
        except asyncio.CancelledError:
            raise
        except Exception as error:  # a broken picture or an unreachable address: the display shows no cover
            log.debug("Cover unavailable: %s", error)
            cover = None
        if key == self._cover_key:
            self._cover = cover
        self._cover_task = None

    async def control(self, command_id: int, action: str, value: int | None) -> None:
        """Runs one `buddy.control` media command; its result goes out with the next frames."""
        player = self._current
        try:
            error = await self._run(player, action, value) if player and self._bus else "unavailable"
        except (ConnectionError, asyncio.TimeoutError, OSError) as failure:
            log.info("Media command %s failed: %s", action, failure)
            error = "failed"
        self._control = (command_id, error == "", error)

    async def _run(self, player: PlayerState, action: str, value: int | None) -> str:
        from dbus_fast import Variant

        async def call(member: str, signature: str = "", body=None) -> None:
            await self._call(player.name, OBJECT, PLAYER, member, signature, body)

        async def set_property(name: str, variant) -> None:
            await self._call(player.name, OBJECT, PROPERTIES, "Set", "ssv", [PLAYER, name, variant])

        if action == "play_pause":
            await call("PlayPause")
        elif action == "next":
            await call("Next")
        elif action == "previous":
            await call("Previous")
        elif action == "seek":
            if not player.can_seek or not player.track_id or value is None:
                return "unsupported"
            target = min(max(value, 0), _seconds(player.length_us)) * 1_000_000
            await call("SetPosition", "ox", [player.track_id, target])
        elif action == "shuffle":
            if player.shuffle is None:
                return "unsupported"
            await set_property("Shuffle", Variant("b", not player.shuffle))
        elif action == "repeat":
            if player.loop is None:
                return "unsupported"
            await set_property("LoopStatus", Variant("s", NEXT_LOOP[player.loop]))
        elif action == "volume":
            if player.volume is None or value is None:
                return "unsupported"
            self._saved_volume.pop(player.name, None)
            await set_property("Volume", Variant("d", min(max(value, 0), 100) / 100))
        elif action == "mute":
            # MPRIS has no mute: silence the player, and give back the level it had.
            if player.volume is None:
                return "unsupported"
            if player.name in self._saved_volume:
                await set_property("Volume", Variant("d", self._saved_volume.pop(player.name)))
            else:
                self._saved_volume[player.name] = player.volume if player.volume > 0 else 0.5
                await set_property("Volume", Variant("d", 0.0))
        else:
            return "unsupported"
        return ""
