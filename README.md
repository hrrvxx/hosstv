# HOSS.TV channel list

The HOSS.TV app reads `lineup.json` from here each time it opens. Change the file, and the
app picks up the change the next time you open it. No reinstalling.

## Fix or change a channel

1. Open `lineup.json` and click the pencil to edit it. Channels are at the top, one per line.
2. For a live channel, change the address after `"live_url":`. Leave the quotes in place.
3. Click **Commit changes**. It can take about five minutes to reach the TV.

To remove a channel, delete its whole line. Every line in a list ends with a comma except the last.

If a mistake gets in, the app says so and keeps using the last list that worked.

## Show titles in the guide

Every three hours GitHub runs `tools/build_guide.py` by itself. It reads public TV listings, picks out
these channels, and saves the result on the `listings` branch, where the app looks for it.
There's nothing to do by hand. To run it right away, open **Actions**, then **TV listings**,
then **Run workflow**.

`tools/channels.json` says where each channel's titles come from. A channel that isn't in there
shows its own name in the guide instead.

## Podcasts

The same job runs `tools/build_podcasts.py`, which reads the newest episodes of the shows in
`tools/podcasts.json` from the feeds their makers publish. To add a show, copy a line in that file
and change it. The feed has to carry video: most big shows put only sound in theirs, and those are
left out. **Actions** shows which shows worked on each run.

## Recording

The DVR needs a small program on a NAS or PC. See [recorder](recorder/README.md).

## Cloudflare

`worker/index.js` keeps a backup copy of these files on Cloudflare. It's put online by itself after
each change here.

This page is public, so don't add private or paid stream addresses, or anything with a password in it.

Many of the channels numbered 340 and up were found through Famelack. Data sourced from Famelack (famelack.com).

## Beeble.tv

`beeble/` is the website for beeble.tv, with a Cloudflare worker of its own. See its README. The Beeble.tv Roku app
reads the same channel list and listings as HOSS.TV.
