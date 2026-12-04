"""A fictional MPRIS player for the media tests, served with dbus-fast on a private bus."""
from dbus_fast import PropertyAccess, Variant
from dbus_fast.service import ServiceInterface, dbus_property, method

TRACK = "/org/clawpal/track/1"


class Root(ServiceInterface):
    def __init__(self, identity):
        super().__init__("org.mpris.MediaPlayer2")
        self.identity = identity

    @dbus_property(access=PropertyAccess.READ)
    def Identity(self) -> "s":
        return self.identity


class Player(ServiceInterface):
    def __init__(self, title="Harbour Lights", playing=True):
        super().__init__("org.mpris.MediaPlayer2.Player")
        self.status = "Playing" if playing else "Paused"
        self.title = title
        self.position = 42_500_000
        self.volume = 0.8
        self.shuffle = False
        self.loop = "None"
        self.calls = []
        self.art_url = ""

    @method()
    def PlayPause(self):
        self.calls.append("PlayPause")
        self.status = "Paused" if self.status == "Playing" else "Playing"

    @method()
    def Next(self):
        self.calls.append("Next")

    @method()
    def Previous(self):
        self.calls.append("Previous")

    @method()
    def SetPosition(self, track: "o", position: "x"):
        self.calls.append(("SetPosition", track, position))
        self.position = position

    @dbus_property(access=PropertyAccess.READ)
    def PlaybackStatus(self) -> "s":
        return self.status

    @dbus_property(access=PropertyAccess.READ)
    def Metadata(self) -> "a{sv}":
        data = {"mpris:trackid": Variant("o", TRACK), "mpris:length": Variant("x", 215_000_000),
                "xesam:title": Variant("s", self.title), "xesam:artist": Variant("as", ["Neon Harbor", "Guest"]),
                "xesam:album": Variant("s", "Coastline Sessions")}
        if self.art_url:
            data["mpris:artUrl"] = Variant("s", self.art_url)
        return data

    @dbus_property(access=PropertyAccess.READ)
    def Position(self) -> "x":
        return self.position

    @dbus_property()
    def Volume(self) -> "d":
        return self.volume

    @Volume.setter
    def Volume(self, value: "d"):
        self.volume = value

    @dbus_property()
    def Shuffle(self) -> "b":
        return self.shuffle

    @Shuffle.setter
    def Shuffle(self, value: "b"):
        self.shuffle = value

    @dbus_property()
    def LoopStatus(self) -> "s":
        return self.loop

    @LoopStatus.setter
    def LoopStatus(self, value: "s"):
        self.loop = value

    @dbus_property(access=PropertyAccess.READ)
    def CanPlay(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanPause(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanGoNext(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanGoPrevious(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanSeek(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def CanControl(self) -> "b":
        return True
