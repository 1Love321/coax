"""The one Plex sign-in: Connect to Plex.

It is plex.tv's (app.plextv.SignIn): coax asks for a code, the browser signs in on app.plex.tv, coax polls until
plex.tv hands over the token. The token is kept (plexguide.save_account), because Plex's guide service answers its
lineup and station lists only to a signed-in account and the guide is read again every day. It needs no container and
no setting: somebody with a Plex account who wants its guide data in Kodi or Jellyfin runs no Plex server at all.

Disconnect (app.server) forgets the token.
"""
import logging

from app import plextv
from app.guide import plexguide

log = logging.getLogger("coax.guide")


class Account(plextv.SignIn):
    """`on_done()` runs once signed in (a guide refresh, so the matching starts)."""

    def finish(self, token):
        plexguide.save_account(token)
        return "Signed in to Plex."

    def sign_out(self):
        """Forget the token. The "coax" device stays listed in the Plex account until removed there.
        Also supersedes any in-flight Connect poll (generation bump + pin cancel): a poll
        finishing after this must not re-save the token."""
        with self._lock:
            self._gen += 1
            self._pins.clear()
            plexguide.forget_account()
        log.info("Plex: the kept sign-in was forgotten")
