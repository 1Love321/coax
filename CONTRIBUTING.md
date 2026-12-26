# Contributing

Bug reports, feature requests and pull requests are welcome. coax has one maintainer, so an
answer can take a while and not everything will be accepted.

coax is an independent project. Please do not contact Fancy Bits or Channels DVR about it.

## Report a bug

[Open an issue](https://github.com/keithah/coax/issues/new), after a quick search for one that is already open.
Include:

- your coax version
- what you did, what you expected and what happened
- the kind of source: Xtream Codes, M3U, FastChannels or HDHomeRun, and HLS or MPEG-TS
- whether transcoding is on, and on what (Intel, AMD, NVIDIA or CPU)
- the relevant lines from the Logs page

> **Issues are public.** Before you post, remove user names, passwords, keys, stream and playlist URLs, provider
> names and your public IP address from logs and screenshots. Never attach `config.json` or a coax backup: both
> hold your provider passwords.

Problems with the Kodi add-on itself belong in [coax-pvr](https://github.com/keithah/coax-pvr/issues).

## Ask for a feature

Open an issue that describes what you are trying to do, not only the setting you would add. coax is built to be
left alone, so it prefers sensible behavior over more settings.

## Send a pull request

1. For anything bigger than a small fix, open an issue first, so nobody builds something that does not fit.
2. Read [CLAUDE.md](CLAUDE.md) for the project rules and settled decisions, and [AGENTS.md](AGENTS.md) for how the
   code works.
3. Branch from `main` and keep each pull request to one change.
4. Add or update tests for changed behavior, and the README when users will notice the change.
5. Run the tests from the repository root: `python3 -m unittest discover tests`. They also run on every pull
   request.
6. Say in the pull request what changed, why, and how you tested it.

Never commit credentials, or a real provider's name or addresses.

## Forks and license

Forks and remixes are still welcome. coax is under the [MIT License](LICENSE), and contributions are accepted under
the same license.
