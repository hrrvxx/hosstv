# Beeble.tv, the web version

The site for beeble.tv: a guide, live channels, Archive.org films, favorites and search, for phones and computers.
It shares the channel list and listings of this repository, so a change there reaches it too.

- `public/` is the site. No build step. `hls.min.js` is hls.js 1.7.5 (Apache 2.0), which plays the live streams.
- `worker.js` serves the channel list and listings from GitHub, kept for five minutes.
- `public/schedule.js` follows the Roku app's schedule rules exactly. Change both together.
- Browsers can play only the streams whose stations allow it. The rest say so. Video never passes through the worker.
- Recording, USB drives and network drives need the Roku app.

## Connect it in Cloudflare (once)

1. Workers & Pages > Create application > GitHub > this repository.
2. Name it `beeble`. Under Advanced settings, set Path (the root directory) to `beeble`. Save and Deploy.
3. Open the new worker > Domains > Add Domain > `beeble.tv`. The domain has to be in the same Cloudflare account.

After that every push to main deploys it.
