"""Finds ads that nobody announced by the captions: on many channels they stop for the whole of a break.

Measured on Dec 27 and 28, 2026 (Disney's and ESPN's channels, NFL Network): the captions stopped in every announced break,
within 3 seconds of its start, or 12 after a host's "we'll be back". Programs are quiet too, so a silence counts as ads only
after a while, sooner when the last words said that a break was coming. An ad with captions of its own is not found.
"""
import re

QUIET = 30.0        # seconds without a caption that are ads: between shows it was 42 once, else 26 at most
HINTED = 8.0        # the same after words that lead to a break
MOST = 300.0        # a longer silence is a program without captions; the longest announced break was 240
TALK = 200          # characters that came before, so that a program with next to no captions is left alone
LATE = 1.0          # seconds until all pictures shown before one have come: they are sent out of order
HINT = re.compile(r"\b(STILL (TO COME|AHEAD)|COMING UP|(WE'?LL|WILL|RIGHT|TO) BE (RIGHT )?BACK|BE RIGHT BACK|RIGHT BACK|WE('LL)? (RETURN|COME BACK)"
                  r"|AFTER (THIS|THE BREAK|A QUICK|A SHORT)|(IS|ARE|JOINS US|THAT'S|UP) NEXT|STAY (WITH US|TUNED)|DON'T GO (AWAY|ANYWHERE))\b")


def pairs(head):
    """The CEA-608 bytes of the first field in what a picture has ahead of its first slice, without padding."""
    at = head.find(b"GA94\x03")
    if at < 0:
        return b""
    d, out = head[at + 7:at + 7 + (head[at + 5] & 31) * 3], b""
    for i in range(0, len(d) - 2, 3):
        if d[i] & 7 == 4 and (d[i + 1] & 127 or d[i + 2] & 127):
            out += d[i + 1:i + 3]
    return out


def words(data):
    """The plain text in them. What moves the captions about is a space."""
    return "".join(chr(data[i] & 127) + chr(data[i + 1] & 127) if data[i] & 127 >= 32 else " " for i in range(0, len(data) - 1, 2)).replace("\0", "")


class Quiet:
    """put() for each picture, in the order they are sent."""

    def __init__(self, kept=None):
        self.now, self.last, self.text, self.count, self.early = 0.0, None, "", 0, []
        if kept:
            self.now, self.last, self.text, self.count = kept

    def keep(self):
        return [round(self.now, 2), self.last and round(self.last, 2), self.text, self.count]

    def put(self, passed, data):
        """passed: seconds since the picture before. Whether this one is in ads."""
        self.now += passed if -30 < passed < 30 else 0.0       # another clock, as at an ad put in: the silence goes on
        if data:
            self.early.append((self.now, data))
        ready = sorted((x for x in self.early if x[0] < self.now - LATE), key=lambda x: x[0])
        if ready:
            self.early = [x for x in self.early if x[0] >= self.now - LATE]
            self.text = (self.text + words(b"".join(x[1] for x in ready)))[-200:]
        said = words(data).strip()
        if said:
            if self.last is not None and self.now - self.last > MOST:
                self.count = 0
            self.count += len(said)
            self.last = max(self.now, self.last or 0.0)
        if self.last is None or self.count < TALK:
            return False
        return (HINTED if HINT.search(" ".join(self.text.upper().split())) else QUIET) < self.now - self.last < MOST

    def announced(self):
        """This picture is in ads by the channel's own word. When they end, so has the silence: the captions of a live program
        come 5 to 11 seconds after its sound."""
        if self.last is not None:
            self.last, self.text = max(self.last, self.now), ""
