import asyncio
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from clawpal_linux import media
from clawpal_linux.media import Media, PlayerState, accent_color, choose, cover_id, make_cover, music_section, player_state, rgb565
from clawpal_linux.protocol import parse_control


class PureTests(unittest.TestCase):
    def test_properties_to_state_and_section(self):
        state = player_state("org.mpris.MediaPlayer2.spotify", "Spotify", {
            "PlaybackStatus": "Playing", "Position": 83_400_000, "Volume": 0.62, "Shuffle": True, "LoopStatus": "Track",
            "CanPlay": True, "CanPause": True, "CanGoNext": True, "CanGoPrevious": False, "CanSeek": True, "CanControl": True,
            "Metadata": {"xesam:title": "Golden Hour Drive", "xesam:artist": ["Neon Harbor"], "xesam:album": "Coastline",
                         "mpris:length": 204_000_000, "mpris:trackid": "/com/spotify/track/1"}})
        section = music_section(state, (7, True, ""), None)
        self.assertEqual(section["title"], "Golden Hour Drive")
        self.assertEqual((section["position_s"], section["duration_s"]), (83, 204))
        self.assertEqual((section["can_play_pause"], section["can_next"], section["can_previous"]), (True, True, False))
        self.assertEqual((section["shuffle"], section["repeat"], section["volume"], section["muted"]), (True, 1, 62, False))
        self.assertEqual((section["source"], section["control_id"], section["control_ok"]), ("Spotify", 7, True))
        self.assertTrue(section["can_seek"] and section["can_volume"] and section["can_shuffle"] and section["can_repeat"])

    def test_a_browser_tab_offers_less(self):
        state = player_state("org.mpris.MediaPlayer2.firefox.instance_1_9", "Mozilla Firefox", {
            "PlaybackStatus": "Paused", "CanPlay": True, "CanPause": True, "Metadata": {"xesam:title": "A video"}})
        section = music_section(state, (0, False, ""), None)
        self.assertEqual(section["source"], "Firefox")
        self.assertFalse(section["can_seek"] or section["can_shuffle"] or section["can_repeat"] or section["can_volume"])
        self.assertEqual(section["duration_s"], 0)

    def test_nothing_playing(self):
        self.assertEqual(music_section(None, (3, False, "unavailable"), None)["running"], False)

    def test_choosing_a_player(self):
        a, b, c = (PlayerState(n, status=s) for n, s in (("a", "Paused"), ("b", "Playing"), ("c", "Playing")))
        self.assertEqual(choose([a, b, c], {"b": 5.0, "c": 9.0}).name, "c")   # the latest to start playing
        self.assertEqual(choose([a, PlayerState("d")], {"a": 1.0}).name, "a")  # the one that played last
        self.assertIsNone(choose([], {}))

    def test_cover_colours_and_pixels(self):
        self.assertEqual(accent_color(bytes([128, 128, 128, 255]) * 100), 0)  # grey: no accent
        self.assertNotEqual(accent_color(bytes([220, 40, 40, 255]) * 100), 0)
        self.assertEqual(rgb565(bytes([255, 0, 0, 255, 0, 0, 255, 255])), bytes([0x00, 0xF8, 0x1F, 0x00]))
        self.assertEqual(cover_id(b"same"), cover_id(b"same"))
        self.assertGreater(cover_id(b"pixels"), 0)

    def test_cover_from_a_picture(self):
        from PIL import Image
        picture = io.BytesIO()
        Image.new("RGB", (300, 200), (30, 90, 200)).save(picture, "PNG")
        cover = make_cover(picture.getvalue())
        self.assertEqual((cover.size, len(cover.pixels)), (160, 160 * 160 * 2))
        self.assertNotEqual(cover.color, 0)

    def test_control_frames(self):
        control = parse_control('{"type":"buddy.control","v":1,"id":17,"action":"seek","value":95}')
        self.assertEqual((control.id, control.action, control.value), (17, "seek", 95))
        self.assertIsNone(parse_control('{"type":"buddy.control","v":1,"id":0,"action":"next"}'))
        self.assertIsNone(parse_control('{"type":"buddy.ack","v":1,"seq":3}'))
        self.assertIsNone(parse_control("x" * 600))


@unittest.skipUnless(shutil.which("dbus-daemon"), "needs dbus-daemon")
class SessionBusTests(unittest.IsolatedAsyncioTestCase):
    """Media against a fictional player on a private session bus."""

    async def asyncSetUp(self):
        from dbus_fast.aio import MessageBus
        from fake_mpris import Player, Root
        self.daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--nopidfile", "--print-address=1"],
                                       stdout=subprocess.PIPE, text=True)
        address = self.daemon.stdout.readline().strip()
        self.env = mock.patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": address})
        self.env.start()
        self.service = await MessageBus(bus_address=address).connect()
        self.player = Player()
        self.service.export("/org/mpris/MediaPlayer2", Root("Harbour Player"))
        self.service.export("/org/mpris/MediaPlayer2", self.player)
        await self.service.request_name("org.mpris.MediaPlayer2.harbour")
        self.media = Media()
        self.assertTrue(await self.media.start())

    async def asyncTearDown(self):
        self.media.close()
        self.service.disconnect()
        self.env.stop()
        self.daemon.terminate()
        self.daemon.wait()
        self.daemon.stdout.close()

    async def test_reads_and_controls_the_player(self):
        section = await self.media.sample()
        self.assertEqual((section["title"], section["artist"], section["source"]), ("Harbour Lights", "Neon Harbor, Guest", "Harbour Player"))
        self.assertEqual((section["playing"], section["position_s"], section["duration_s"], section["volume"]), (True, 42, 215, 80))

        await self.media.control(1, "play_pause", None)
        await self.media.control(2, "seek", 100)
        await self.media.control(3, "shuffle", None)
        await self.media.control(4, "repeat", None)
        await self.media.control(5, "volume", 30)
        self.assertEqual(self.player.calls, ["PlayPause", ("SetPosition", "/org/clawpal/track/1", 100_000_000)])
        self.assertEqual((self.player.shuffle, self.player.loop, round(self.player.volume, 2)), (True, "Playlist", 0.3))
        section = await self.media.sample()
        self.assertEqual((section["playing"], section["control_id"], section["control_ok"]), (False, 5, True))

        await self.media.control(6, "mute", None)
        self.assertEqual(self.player.volume, 0.0)
        self.assertTrue((await self.media.sample())["muted"])
        await self.media.control(7, "mute", None)
        self.assertAlmostEqual(self.player.volume, 0.3)

        await self.media.control(8, "pin_clear", None)
        section = await self.media.sample()
        self.assertEqual((section["control_id"], section["control_ok"], section["control_error"]), (8, False, "unsupported"))

    async def test_cover_from_the_art_url(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            art = Path(folder) / "cover.png"
            Image.new("RGB", (64, 64), (200, 60, 40)).save(art)
            self.player.art_url = art.as_uri()
            await self.media.sample()
            for _ in range(50):
                if self.media.cover:
                    break
                await asyncio.sleep(0.05)
            section = await self.media.sample()
            self.assertIsNotNone(self.media.cover)
            self.assertEqual(section["art_id"], self.media.cover.id)
            self.assertNotEqual(section["art_color"], 0)


if __name__ == "__main__":
    unittest.main()
