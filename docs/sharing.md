# Sharing a trick

`acroscope share <session> <moment>` publishes one moment on a secret link (szrudi/acroscope#57), as a static bundle
with nothing in it that names where the clip came from. **acroscope itself is never reachable from a share.**

## What a share is

- **The clip**: the moment, re-encoded with the sound and the metadata stripped. A moment shorter than 10 s gets two
  seconds before and after it; one of 10 s or longer is shared exactly as it was marked.
- **The viewer**: one file that loops the clip with the pilot's sticks drawn over the picture (the four stick
  channels of that window, every 20 ms, from the clip's blackbox match). It has slow motion at ¼× and ½×, a tap to
  hide the sticks, and a line of text under the clip.
- **The link**: `ACROSCOPE_SHARE_URL/<token>/`. The token is 24 random characters.

## From the CLI

The command runs where the clips are (on the server, like `frame`), writes the bundle to `shares/<token>/` in the
data dir (`ACROSCOPE_SHARES` for another folder) and prints the link.

| Option | What it does | Without it |
|---|---|---|
| `--pad <s>` | the seconds kept before and after the moment, at most 10 (0: exactly the moment) | 2, and 0 for a moment of 10 s or longer |
| `--from <t>`, `--to <t>` | set the window themselves | the moment and its padding |
| `--text "..."` | the line of text under the clip | the moment's title, never the session or the date |
| `--no-sticks` | shares the clip alone, as for a clip without a blackbox match | the sticks are drawn; where no match covers the moment the share is refused, naming this option |
| `--audio` | keeps the clip's sound | no sound |
| `--poster <t>` | puts the frame at that video time in the bundle, as the page's poster and the preview image a messenger shows | none: the title and the link are what a chat sees |
| `--expires <when>` | `12h`, `2w`, `30d`, `never` | 30 days; with `--update`, the share's own |
| `--update <token>` | edits the share with this token: the bundle made again, the link kept | a new share |

`--update` makes the share from what the command says and nothing else: an option left out is its default again, not
what the share had. Without `--pad` or `--from` and `--to` that is the moment's default window. Only the expiry stays.

`--update` edits the moment the share was made of, and no other. The session and the moment it names must be the
share's own, as they are now: a share follows its session through a rename and its clip into another session. Another
moment under the token is refused before anything is cut, with both said; what else is to be shared gets a link of
its own.

A share whose moment was deleted since is a share of its clip alone. The command names a moment, so it cannot edit
that share: `POST /api/share/<token>` with the clip can, and `unshare` takes it down.

`acroscope unshare <token>` takes a share down at once. `acroscope shares` lists what is up (`--all` with the expired
and revoked ones).

## In the player

⤴ on a moment opens the share panel under the video. It sets:

- **the window**: it opens on the default above. `as marked` sets it to exactly the moment, `±2 s` to the moment with
  2 s each side, and a time can be typed (`now` for the playhead);
- **the text**;
- **the sticks**: off, and said why, when no match covers the moment;
- **the sound**;
- **when it expires**;
- **the preview image**, picked from frames across the window, or `this frame` at the playhead.

A change of the window lets go of the picked image: its frames are other ones. A tap on `as marked` or `±2 s` while it
is lit changes nothing, and the image stays.

Then:

- `preview` renders the bundle into the server's cache and shows the viewer itself in the panel.
- `publish` takes that preview as it is (nothing is cut twice) and shows the link to open or copy, and `take down`.
- With a share up, the panel opens on it, filled as it was made. `update` makes the bundle again under the same link
  (the expiry stays unless changed); `new link` publishes another.
- Deleting the moment closes its panel: the next moment can get the same id, and the panel must not publish that
  one under the old title.

A shared moment carries 🔗 in the moments list. The configuration page's **shares** tab lists every share that is up
(the moment, the clip, the window, until when), opens or copies the link, takes one down, and shows the expired and
revoked ones on request.

## Where a share is served

A share is for people who are not let into the server, so it is a static bundle, served by something else:

- **A web server serves the shares folder**, read-only, on a domain of its own. `compose.yaml` runs one on `:8071`
  (`shares.Caddyfile`: no listing, nothing hidden, `X-Robots-Tag: noindex`). The public name in front of it is the
  host's business.
- **Or the bundle is pushed elsewhere**, so a laptop with no server of its own publishes to a bucket.
  `ACROSCOPE_SHARE_PUSH` is a command run after a bundle is rendered, `ACROSCOPE_SHARE_REVOKE` the one that takes it
  down:

  ```
  ACROSCOPE_SHARE_PUSH='rclone copy {dir} remote:bucket/{token}'
  ACROSCOPE_SHARE_REVOKE='rclone purge remote:bucket/{token}'
  ```

  A push can as well be `rsync -a {dir}/ host:/srv/shares/{token}/`.

  Each is split like a shell line, `{dir}` and `{token}` filled in, and run without a shell. A push that fails leaves
  no share; a revoke that fails leaves the share up and says so. Set both: with a push command and no revoke
  command nothing is published, since a pushed share could never be taken down.

## How private a share is

**The link is the secret**: 24 random characters (more than 120 bits), no index anywhere.

**A secret link is still not private.** Links get forwarded, chat apps fetch them for a preview, a link pasted in
public gets indexed. So a share **expires after 30 days** unless `--expires` says otherwise, and the nightly
housekeeping removes expired bundles.

**The bundle carries nothing that names the source**: no session, clip, log, craft, date or moment id. The viewer
fetches nothing but its own clip: no fonts, no scripts, no preview image.

**The clip's picture is what it is, though.** The OSD is burned into analog DVR footage, so the craft's name, the
timers and the battery are in every share. Before sharing:

- look at the frames for anything that locates the place (a house, a street) or shows other people;
- think about what the flying itself shows.

The issue has the checklist.

## A better viewer reaches the links already out

A bundle is static. So housekeeping (at every server start too) writes the page of every share that is up again when
the viewer shipped with acroscope is newer than it. The clip and the link stay as they are.
