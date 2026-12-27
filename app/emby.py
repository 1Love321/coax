"""Live TV in Emby: the Jellyfin connector (app/jellyfin.py) with Emby's differences.

Jellyfin was forked from Emby, and the calls coax makes are in both. So Emby is the Jellyfin class with its own config
block ("emby"), its own state file (<data>/cache/emby-state.json) and these differences:

- Sign-in is an API key only (Emby's Dashboard, API Keys): no Quick Connect, no user sign-in, no Emby Connect.
- The tuner and guide Type strings are discovered from the server, and a refusal to manage Live TV is not reported as
  a bad key.
"""

from app import jellyfin as jellyfinmod
from app.jellyfin import JellyfinError


class Emby(jellyfinmod.Jellyfin):
    """The connector for Emby Live TV."""

    DEST = "emby"
    LABEL = "Emby"
    NO_KEY = "Enter Emby's address and an API key in Settings (Emby Dashboard, API Keys)."
    REFUSED = "Emby refused the API key (%s); make a key in Emby's Dashboard, API Keys"

    @staticmethod
    def _token(settings):
        return (settings.get("api_key") or "").strip()   # an API key only

    @staticmethod
    def access_token(settings):
        # Emby's credential is its API key only: the inherited access_token would read
        # a Quick Connect-style token field token_of accepts, passing route preflight
        # for settings provisioning itself then rejects with NO_KEY.
        return Emby._token(settings)

    # -- Live TV hooks: Emby's tuner/guide Type strings are closed-source, so discover them; its
    # -- ManageLiveTV capability refusal must not be misreported as a bad API key. No Premiere probes,
    # -- no timer/recording writes (maintainer call): provisioning proceeds, DVR stays backend-side.

    def _live_types(self, settings, path):
        """The server's offered Type strings at `path` ([{"Type": ..., "Name": ...}]); [] when undiscoverable."""
        try:
            answer = self._call(settings, "GET", path)
        except JellyfinError:
            return []
        if isinstance(answer, dict):
            answer = answer.get("Items") or []
        if not isinstance(answer, list):
            return []
        return [e for e in answer if isinstance(e, dict)]

    def _live_pick_type(self, settings, path, fallback, needle="m3u"):
        for entry in self._live_types(settings, path):
            stamp = "%s %s %s" % (entry.get("Type") or "", entry.get("Name") or "", entry.get("Id") or "")
            if needle in stamp.lower():
                return entry.get("Type") or entry.get("Id") or fallback
        return None   # undiscoverable: callers preserve a found object's Type on update, fallback only on create

    def _live_tuner_type(self, settings):
        return self._live_pick_type(settings, "/LiveTv/TunerHosts/Types", "m3u")   # probe E1 fallback

    def _live_guide_type(self, settings):
        return self._live_pick_type(settings, "/LiveTv/ListingProviders/Types", "xmltv", needle="xmltv")   # probe E3 fallback

    def _live_guide_params(self):
        return {"ValidateListings": "true"}   # the dashboard's xmltv.js form: validate before saving

    def _live_call(self, settings, method, path, params=None, body=None, timeout=jellyfinmod.TIMEOUT):
        try:
            return super()._call(settings, method, path, params=params, body=body, timeout=timeout)
        except JellyfinError as exc:
            if exc.status not in (401, 403) or path == "/System/Info":
                raise
            try:
                # J4: a bounded probe: this call exists only to classify the 401/403 above, so it
                # must not hold the live request for the full default timeout (30s).
                super()._call(settings, "GET", "/System/Info", timeout=10)   # reads work -> capability refusal, not a bad key
            except JellyfinError:
                raise exc
            raise JellyfinError(
                "Emby refused Live TV management for the API key (ManageLiveTV); read calls work, so this is not a "
                "bad key — enable Live TV management for the user behind the key, or sign in as an Emby administrator "
                "(probe E6)", 403)

    def _live_after_provision(self, settings, lineup_id, dest_url=None):
        # Record-only numbers audit: which tuner channels still have no guide mapping (never writes one).
        try:
            answer = self._live_call(settings, "GET", "/LiveTv/ChannelMappingOptions")
        except JellyfinError:
            return
        channels = (answer or {}).get("TunerChannels") or [] if isinstance(answer, dict) else []
        unmapped = [str(e.get("Name") or e.get("Id") or "") for e in channels
                    if isinstance(e, dict) and not e.get("ProviderChannelId")][:50]
        self._live_save(lineup_id, dest_url=dest_url,
                        mapping={"at": jellyfinmod._iso(jellyfinmod.time.time()), "unmapped": unmapped})

    def quick_connect(self, url):
        raise JellyfinError("Emby signs in with an API key only (Emby Dashboard, API Keys)")

    def quick_connect_poll(self, sid):
        return {"state": "error", "message": "Emby signs in with an API key only (Emby Dashboard, API Keys)"}

    def disconnect(self):
        return {"disconnected": False}
