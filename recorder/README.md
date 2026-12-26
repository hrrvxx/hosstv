# HOSS.TV recorder

This is what makes the DVR in the HOSS.TV app work. A Roku can't record: its apps stop when you
leave them, and they can't save to a USB drive. So this small program does the recording on
something that stays on, like a NAS or a PC. It saves to that machine's folders, or to a USB drive
plugged into **it** (not into the Roku).

Set it up once. After that, everything is done from the TV.

## On a NAS (or anything with Docker)

1. In your NAS's Docker app, choose to add a **project** or **stack** (some call it Compose).
2. Paste in everything from [docker-compose.yml](docker-compose.yml).
3. Change `/path/to/a/folder/on/your/nas` to the folder recordings should go in. The folder has to
   exist already.
4. For a USB drive as well, follow the two notes in the file. Only do this while the drive is
   plugged in.
5. Start it. The first start takes a minute or two while it downloads what it needs.

## On a Windows PC

1. Download [start-windows.bat](https://raw.githubusercontent.com/hrrvxx/hosstv/main/recorder/start-windows.bat)
   into a folder of its own. If it opens as text instead, right-click and choose **Save as**.
2. Double-click it. It installs Python and ffmpeg if they're missing, then may ask you to run it
   once more.
3. When Windows asks about the firewall, allow **private networks**.
4. When it says the recorder is running in the background, close the window. That's it.

From then on it has no window. It starts by itself when you sign in to Windows, starts again if
anything goes wrong, and puts in newer versions of itself when nothing is recording or playing. It
keeps the PC awake, but don't put it to sleep yourself or close a laptop's lid. After a restart, it
waits until someone signs in.

To turn it off, open the **HOSS.TV Recorder** folder in your user folder and double-click **Turn off
the recorder**. **Start the recorder**, next to it, turns it back on. What it has been doing is in
`recorder.log` there.

Recordings go in your **Videos** folder. USB drives plugged into the PC show up by themselves.

## On a Mac, Linux or Raspberry Pi

Install ffmpeg, then run:

    python3 hoss_recorder.py --background --save "My recordings=/folder/to/use"

With `--background` it starts again after trouble and keeps itself up to date. Use `--save` more than once to have a choice of places on the TV.

## On the TV

1. Open HOSS.TV and go to the **DVR** tab. It finds the recorder by itself in a few seconds. If it
   doesn't, press OK there to look again.
2. The top line, **Save to**, picks where new recordings go.
3. In the guide, or while watching, hold **OK** on a show. **Record this episode** records one.
   **Record every episode** records that show on that channel from now on.

A show can be watched while it's still recording. Finished ones are ordinary MP4 files, in a folder
named *HOSS.TV Recordings*, so other players can open them too.

### Every episode

- Each show gets its own folder, both in the DVR tab and on the drive. In the DVR tab, press OK on it
  for its episodes, or Right for options: how many to keep, or to stop. After you stop, what's
  recorded stays in its folder.
- Files are named like *Bones - S05E19 - The Rocker in the Rinse Cycle 2026-12-26 2000.mp4*.
- New episodes are picked up from the TV listings, which run about a day and a half ahead. Channels
  without listings can't do this.
- Repeats are skipped when the listings say which episode it is. When they don't, every showing is
  recorded.
- Some channels run one show all day, which fills a drive quickly. Choose to keep only the newest few
  for those. It stops by itself when the drive has less than 20 GB (or a tenth, if that's smaller) free.

## Checking that channels load

Once a day, at about 4 in the morning, the recorder tries every live channel. One that doesn't load
is tried again a minute later before it counts, and then every hour until it's back. The guide says
**Not loading** on those. In the app's **Settings** tab you can choose every 6 hours, every week or
never, leave those channels out of the guide, or check right away.

## Carry on in another room

The recorder remembers where each recording, podcast, movie and shared file was left off, so any Roku
on your network with HOSS.TV can carry on from there. There's nothing to set up. The place is saved
every 15 seconds while something plays.

## Your own videos, music and photos

The recorder also shares this machine's **Videos**, **Music** and **Pictures** folders, the folders
recordings go in, and any USB or extra drives. They show up in the app's **Network** tab, to play but
not to change. It shares only videos, music and photos, and leaves out anything hidden. Anyone on your
home network can see them.

- To share another folder, add `--share "Name=C:\path\to\folder"` when starting it.
- To share nothing, add `--no-share`.
- On Windows, add these after `start-windows.bat` in a command window, along with any `--save` you
  use. It remembers them.
- Videos need to be H.264 (or HEVC on newer Rokus), in MP4, MOV or MKV. AVI and WMV won't play.

## Good to know

- The recorder and the Roku have to be on the same home network, and not a guest Wi-Fi.
- An hour takes roughly 1 to 3 GB, depending on the channel.
- It records up to four shows together, and stops before the drive is completely full.
- It has no password, and answers only devices on your home network. Never forward port 8790 on your
  router.
- Recordings are for your own use at home.
