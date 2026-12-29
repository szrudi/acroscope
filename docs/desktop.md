# The desktop companion

A flying day from a computer, for a pilot without the [Android companion app](../android/README.md), or who would
rather not use a phone for this (#136). It is one Python file, run in a terminal:

- it saves the quad's blackbox log and offers to erase the flash;
- it copies the new clips off the goggles' card;
- it uploads both to your acroscope server through [the drop](drop.md), and goes on from where it stopped when the
  connection breaks;
- it offers to delete from the card the clips the server has.

It is written for Linux, macOS and Windows. A flying day has been run on Linux only:
[what differs](#linux-macos-windows) says what has been tried on each.

## What you need

- Python 3.11 or newer. Nothing else is installed: the file uses only what Python brings.
- An acroscope server you can reach from the computer, and its player's configuration page for the pairing.
- A reader for the goggles' card (or the goggles on USB, when they show up as a drive).
- For the quad's log over the cable: Linux or macOS. On Windows, and wherever you prefer it, a log saved with the
  Betaflight Configurator ("save flash to file") is taken in its place.

## Get the file

The file is `desktop/acroscope_companion.py` in the acroscope repository. Save it anywhere:

```
curl -O https://raw.githubusercontent.com/szrudi/acroscope/main/desktop/acroscope_companion.py
```

- **Run it** with `python3 acroscope_companion.py` (on Windows: `py acroscope_companion.py`).
- **Update it** by fetching the file again. `--version` says which one you have.
- What it knows is kept apart from the file, in [a folder of its own](#what-it-keeps-on-the-computer): replacing
  the file loses nothing.
- It goes with a server of the same age or newer. With an older server it says so and uploads nothing.

## Pair it once

1. In the player, open the configuration page (⚙), the **devices** tab.
2. Type a name for this computer and press **pair a device**. The page shows a code, this one time. Copy it.
3. Run `python3 acroscope_companion.py pair` and paste the code. It is not shown as you paste it.

- The code holds the server's address and a token for this computer. The companion asks the server whether it takes
  the token, and only then keeps both.
- The token is kept in `pairing.json` in the companion's folder, readable by your user alone. It is never printed.
- A code for an address that is not `https` is refused, unless the server is on this computer or the home network.
- Revoking the device on the devices tab stops the token. The companion then says so; pair again for a new one.
  What waits on the computer stays there.
- Paired again, this computer is a new device to the server. A batch the old pairing left half uploaded is another
  device's then, and the companion says its clip is on its way from another device. Revoke the old device on the
  devices tab: what it left half up goes with it, and the batch goes up from here.

## A flying day

Put the card in its reader, plug the quad in if its log is to be saved, and run:

```
python3 acroscope_companion.py
```

One run does these steps, in this order:

1. **It asks the server about the batches handed in before.** The computer's copy of one goes when the server is
   done with it.
2. **It looks at the card and the quad**, and says what is new.
3. **It asks four things**, when there is something new to name. Enter takes what stands in the brackets; `-`
   clears it.

   | Question | What it is |
   |---|---|
   | Place | where you flew: the session's place. The last one is offered again. |
   | Day flown | today, unless you say another day (`2026-10-04`) |
   | Tags | the outing's tags, with commas between them |
   | Note | a line about the outing |

4. **It saves the quad's log**, checks it, and asks whether to erase the flash.
5. **It copies the new clips** from the card to the computer. The card is only read.
6. **It uploads** what waits, and hands the batch in. The server takes it from there: see [Ingest](ingest.md).
7. **It offers to delete from the card** the clips the server has.

Run it again later: step 1 then finds the batch done, deletes the computer's copy, and step 7 offers the card's
clips. How long the server takes depends on the clips; the player's inbox shows it.

What is not copied from the card:

- a clip the server has, or one that is on its way there from another device (the phone read the same card);
- a clip this computer collected already;
- a file that is not a clip. A clip is `VID*.mov`, `.mp4` or `.avi`, in any case.

The options:

| Option | What it does |
|---|---|
| `--card FOLDER` | the card's folder, when it is not found by itself |
| `--quad PORT` | the quad's serial port, when it is not found by itself (Linux, macOS) |
| `--log FILE` | a log saved with the Betaflight Configurator; may be given more than once |
| `--offline` | do not talk to the server in this run: collect only |
| `--home FOLDER` | another folder for what the companion keeps |
| `--version` | which companion this is |

It ends with exit code 0 when all went well, and 1 when something needs you: the lines say what.

## In the field, without a network

Run it as at home. When the server does not answer, it says so and collects: the log off the quad, the clips off the
card, your words for the day. They wait on the computer.

- At home, run it again. The card need not be in: what waits goes up.
- Several collects in a day make several batches. They go up in the order they were made.
- `--offline` keeps it from trying the server at all, on a connection you pay for.
- Without the server it cannot ask which clips are there already. It leaves out the ones the server said it has at
  an earlier run, and the ones this computer collected.

## What a batch holds

A batch is what one run collected: the quad's log, the new clips, your words for the day.

- **At most 200 files and 8 GB**, and never more than half of what the server's drop takes. A full card goes up as
  several batches, one after the other.
- **A clip larger than that** is a batch of its own.
- **No room on the server right now** (another device is uploading): the batch waits, and holds no room there while
  it does. Run the companion again later.
- **A batch larger than the server's drop takes in all** cannot go up. This happens to one collected before the
  computer was paired, on a server with a small drop. The companion says so before a byte of it is sent. Give the
  batch up ([below](#what-it-keeps-on-the-computer)): its clips are collected again in batches that fit.
- **Batches go up in the order they were made.** One that cannot go holds back the ones after it.

## What it deletes, and when

Three things, and nothing else.

| What | When | What guards it |
|---|---|---|
| the computer's copy of a batch | the server reports the batch done | a clip's copy goes only when the server also says it has that very clip; a failed batch keeps its copy |
| a clip on the card | you typed `yes` to a question that names the clips | only clips the server says it has; each is read off the card again right before it goes |
| the quad's flash | you typed `yes` to the question | only after the log was saved and checked, and only while the flash still holds that very log |

The computer's copy:

- Handed in is not done. The copy stays while the server works on the batch, and when the batch fails there.
- A failed batch is said with the server's reason. Try it again in the player's inbox, then run the companion again.
- When the server is done with a batch but does not have one of its clips, that clip's copy stays and the companion
  says where. A clip still on the card goes up again by itself.
- When a batch is done the companion says what the server made of its clips: which were
  [too short to keep](ingest.md#a-clip-too-short-to-keep), and which it [could not read](ingest.md#an-unreadable-clip).
- A copy that cannot be deleted at that moment (another program holds the file) is said, and goes at the next run.

The card:

- Only a clip the server **has** is offered. One that is on its way there is never enough, from this computer or
  from another device.
- The question lists the clips by name and size and says how many. Only the word `yes` deletes; Enter, `y` or
  anything else deletes nothing.
- After the yes, each clip is checked once more: still the same file, the same size and time, the same
  [fingerprint](drop.md#which-clips-the-server-has). A clip that changed, or another recording under the same name,
  stays.
- **A clip the server could not read is not offered**, though the server has what came of it: the card's copy may
  be the only one that plays. The companion says so at every run that finds the clip on the card. Play it from the
  card, and delete it there yourself if it is no good.
- It knows this of the clips this computer sent. Of a clip another device sent, the server says only that it has it.
- Nothing but clips is ever deleted from a card: other files there are left alone.
- The companion does not eject the card. Eject it before you take it out.

The flash:

- The log is kept only when it is as long as the flash said and starts like a blackbox log. Anything else is not
  kept, and no erase is offered.
- After the yes the flash is read again: its size, its first and its last 4 KB. A flash flown or erased since, or
  another quad, is not erased.
- A log saved before and still on the flash (you said no, or the run stopped) is not saved again. The erase is
  offered again.
- A log taken in from a file (`--log`) erases nothing. A quad plugged in later whose flash holds that log is not
  read again and not erased: the companion did not read the log off the quad itself. Erase the flash in the
  Betaflight Configurator, where you saved the file.
- A saved log that is gone from the computer before the server has it is no reason to erase: the flash is read
  again.

The server asked wrongly, or not the drop at all (a login page in front of it, an answer cut short): nothing is
deleted and nothing is handed in on such an answer.

## A run that stops

Stopped anywhere (Ctrl-C, a pulled card, a full disk, a dead battery), nothing is lost and nothing is sent twice:
run it again.

- A clip is copied to a file aside and put in its batch only when it is whole and still what the card said. A half
  copy is thrown away at the next run, and the clip is copied again.
- An upload goes on from the last byte the server has.
- A batch handed in whose answer was lost is found handed in at the next run.
- Two runs at once: the second says that another run is at work, and does nothing.
- A disk that would not hold the new clips, with 256 MB to spare, is said before a byte is copied.

## Where the card is found

By itself, a card is a plugged-in drive that has a `DCIM` folder with at least one clip in it:

| System | Where it looks |
|---|---|
| Linux | the drives mounted under `/media/<you>`, `/run/media/<you>` and `/media` |
| macOS | the drives mounted under `/Volumes` |
| Windows | the drives Windows calls removable |

- A folder that only looks like a card (a `DCIM` folder somewhere on your disk) is not taken by itself.
- Several cards at once: it names them and asks for `--card`. It never chooses.
- `--card FOLDER` points at any folder: its `DCIM` folder is read when it has one, else the folder itself. This is
  the way for goggles that keep their clips elsewhere, and for clips you copied off a card by hand.
- Only the files in that one folder are read, not the folders under it.
- The companion's own folder is never a card.

## The quad's log

| System | The cable | A saved file |
|---|---|---|
| Linux | the port named after Betaflight under `/dev/serial/by-id` | `--log FILE` |
| macOS | `/dev/cu.usbmodem*`, when there is one | `--log FILE` |
| Windows | not read | `--log FILE` |

- `--quad PORT` names the port when it is not found, or when several could be it.
- The Betaflight Configurator must be disconnected: one program has the port at a time.
- While the companion reads, it asks the system for the port for itself alone. Linux then refuses every other
  program; for macOS see [the known edges](#linux-macos-windows).
- macOS gives a USB serial port no name that says what is behind it. The one `/dev/cu.usbmodem*` there is taken for
  the quad and asked for its flash: unplug other USB serial devices, or name the port with `--quad`.
- A log given as a file and the same log on the cable in one run are taken in once.
- On Linux your user must be allowed to open the port (the `dialout` group, on most systems).
- The log is named as the Configurator names one, `BTFL_BLACKBOX_LOG_<CRAFT>_<date>_<time>_<board>.bbl`, with the
  computer's time: the server reads the download's time from the name.
- A saved file keeps a name in that pattern. Under another name it is named from its own header and the file's time.
- While the log is read the board sits on USB power with no air over it: the companion shows the core temperature
  where the firmware tells it (Betaflight 4.5 or newer), and says the peak.

## What it keeps on the computer

One folder:

| System | The folder |
|---|---|
| Linux | `~/.local/share/acroscope-companion` (`$XDG_DATA_HOME` when set) |
| macOS | `~/Library/Application Support/acroscope-companion` |
| Windows | `%LOCALAPPDATA%\acroscope-companion` |

`--home FOLDER` or `ACROSCOPE_COMPANION_HOME` names another one. The companion makes its folder for your user
alone; a folder that was there keeps its mode, and the token's file is yours alone either way.

| In it | What it is |
|---|---|
| `pairing.json` | the server's address and this computer's token |
| `state.json` | the list: the batches and their files, your last words, what the server said it has, could not read and takes |
| `batches/<id>/` | a batch's clips and logs, until the server is done with it |
| `tmp/` | copies on their way in; emptied at every run |
| `lock` | what keeps two runs apart |

- Nothing about an upload is kept: each run asks the server where a file ends.

Giving a batch up:

- Delete its folder under `batches/`. The next run takes the batch off the list, takes back from the server what
  was sent of it, and its clips are new on the card again.
- **A batch that holds the quad's log**: move the log out of the folder first, and give it again with `--log FILE`.
  After an erase the flash no longer has it, so the folder holds the only copy. The companion names the log when it
  says how to give a batch up, and says so when a log went with a deleted folder.
- A batch already handed in is the server's: deleting its folder takes it off the list here and changes nothing
  there.

When the list is not what it should be:

- `state.json` that cannot be read stops the run before anything is done. Put a copy of it back, or move it away to
  start a new list.
- A folder under `batches/` that is on no list is named at every run, and nothing is done with it. Take its files
  in again with `--card FOLDER` (its clips) and `--log FILE` (a log), or delete it.

## Linux, macOS, Windows

Collecting, uploading and freeing the card are the same code on all three. What differs is in one section of the
file ("what differs per system"):

| | Linux | macOS | Windows |
|---|---|---|---|
| the folder it keeps things in | as above | as above | as above |
| the card found by itself | mounted drives | mounted drives | removable drives |
| the quad over the cable | yes | yes | no: a saved file |
| files for your user alone | by their mode | by their mode | by your profile folder's own protection |

What has been tried:

- **Linux**: all of it, against a real server, with a folder standing in for the card and a stand-in for the flight
  controller. Not yet with a real card and a real quad.
- **macOS and Windows**: the companion's parts, by its own tests on GitHub's machines of each kind (on macOS both
  processors): the names and rules, the client, the list of batches, what differs per system.
- **On macOS** also the quad's line, over a stand-in for the port.
- **On Windows** five of those tests do not apply and are skipped: links and files' modes as Linux and macOS have
  them, and the quad's line.
- **A flying day on macOS or Windows**: never run. No card was found by itself there, nothing uploaded, no card
  freed.
- **Python**: 3.11 and 3.13 on all three systems, 3.14 on Linux. Not 3.12.

Known edges:

- On macOS, Python from python.org checks `https` certificates only after its `Install Certificates` command was
  run once.
- A server with a certificate of your own authority: set `SSL_CERT_FILE` to the authority's file.
- On Windows the quad's cable is not read, because Python has no serial port there without an extra package.
- On macOS a stand-in for the quad's port could be opened a second time while the companion had it, though macOS
  took the request for the port for itself alone. What a real port does there has not been tried: keep the
  Betaflight Configurator disconnected while the companion reads.
- On macOS a terminal may need leave to read removable volumes (System Settings, Privacy & Security, Files and
  Folders). Without it the companion finds no card. Not tried.
- With Python from the Microsoft Store, Windows keeps `%LOCALAPPDATA%` for that Python apart from the folder of
  that name you see in Explorer. `--home` names a folder you can find. Not tried.

## For those who change it

- The code is `desktop/acroscope_companion.py`: one file, the standard library only, nothing imported from
  acroscope. `tests/test_desktop.py` holds it to that.
- Its `DropClient` is the Python side of [the drop's protocol](drop.md#the-protocol), and the one the server's own
  tests use (`tests/drop_client.py` loads it from the file). The other client is the app's, in Kotlin.
- The names and rules it shares with the server and the app (what a clip is, a label, a batch's id, a log's name,
  the fingerprint, the pairing code, MSP) are checked against the same vectors as the app's.
- `.github/workflows/desktop.yml` runs `tests/test_desktop.py` on Linux, macOS and Windows with Python 3.11 and
  3.13, when the file or those tests change. Nothing is installed for it.
- `tests/test_desktop_day.py` runs whole days against an `acroscope serve` child: a card pulled out, a clip changed
  after the question, a server that answers late or wrongly, a failed batch, a full disk, a broken connection, a
  run that dies, a second run beside the first.
