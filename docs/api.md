# API

What the player and a CLI on another machine use: JSON over HTTP on the server, port 8070. `<s>` is a session.

Where the server has a token (`ACROSCOPE_TOKEN`), every route here asks every request for it: as
`Authorization: Bearer <token>`, or as the cookie the page at `/login` gives a browser. Without one, every route
answers what reaches the port. `/drop/` asks for a paired device's own token either way (see [The drop](drop.md)).
[Who the server answers](access.md) has the rules.

The token is one, shared by everybody who uses the server. There are no accounts, and `/login` is only the address
of the page that asks a browser for it.

A page the server sends (the player, the configuration page, the page that asks for the token, the share preview)
comes with `Content-Security-Policy: frame-ancestors 'self'`: only a page of the same origin shows it in a
[frame](access.md#in-a-frame).

An error is `{"error": "..."}`. The status says what kind:

| Status | When |
|---|---|
| 401 | the server's token is asked for, and the request has none or a wrong one |
| 404 | what is asked for is not there |
| 400 | a write with a value that is refused; a body whose end cannot be told (chunked, a `Content-Length` that is no number, two of them, a header line that cannot be read); a body sent with a `GET` or a `HEAD`; an address that cannot be read |
| 403 | a write that [another site's page](access.md#a-write-from-another-sites-page) sent; a request [under a name](access.md#under-a-name) to a server on its own machine without a token; `/api/file` for a file outside the cache |
| 409 | a request that no longer fits: a stale etag, a batch that did not fail, a clip whose session is gone, a clip in the bin that cannot be played, a session in the bin asked to play |
| 503 | a log is still being decoded: try again shortly |
| 500 | anything else |

## Sessions

| Route | What it gives |
|---|---|
| `GET /api/sessions` | The session list: each with its place, tags and note, counts of clips, missing clips, matches and moments, and [what it shows of itself](data.md#what-a-session-says-of-itself) (`duration`, `flights`, `air`, `crafts`, `moment_tags`). |
| `GET /api/session/<s>` | The session plus its arms (from the cache) and coverage. |
| `GET /api/session/<s>/data` | The session as stored: videos, blackbox, matches, moments. |
| `GET /api/session/<s>/events?video=` | The detector's suggestions for a clip. |
| `GET /api/session/<s>/series?video=` | Throttle, tilt, vbat and gyro lanes per arm, for the strip. |
| `GET /api/session/<s>/sticks?video=` | The sticks every 20 ms per arm (Mode 2, + = right/up, %), for the overlay. |
| `GET /api/session/<s>/metrics?video=&from=&to=` | The summary and the rotation segments of a window. |

## Moments, matches and notes

| Route | Body, and what it does |
|---|---|
| `POST /api/session/<s>/moment` | `{id?, video, start, end, title, tags, note, metrics?}`: adds a moment, or with `id` replaces one. |
| `DELETE /api/session/<s>/moment/<id>` | Removes a moment. |
| `POST /api/session/<s>/match` | `{video, bbl, arm, offset, note}`: records a match. |
| `DELETE /api/session/<s>/match?video=&arm=` | Removes a clip's matches: all, or one arm's. |
| `POST /api/session/<s>/note` | `{note, video?}`: the note of the session, or of one clip. |
| `POST /api/session/<s>/describe` | `{place?, tags?, note?, date?}`: sets those named, all of them or, when one is refused, none. Answers `{session, date, place, tags, note}`: another date gives the session another key. A new place joins the places; `null` or `""` takes the place off. |
| `POST /api/session/<s>/blackbox` | `{add: [...], remove: [...]}`: logs attached and taken out. |
| `POST /api/session/<s>/move-log` | `{bbl, to}`: a log moved to another session. |

## Editing a session

| Route | Body, and what it does |
|---|---|
| `POST /api/session/<s>/refresh` | `{probe?}`: walks the folder, returns the session. |
| `POST /api/session/<s>/purge` | `{video?, days?}`: removes clips marked missing. |
| `POST /api/session/<s>/rename` | `{name}` |
| `POST /api/session/<s>/date` | `{date}` |
| `POST /api/session/<s>/move` | `{video, to}`: a clip to another session. |
| `POST /api/session/<s>/merge` | `{into}` |
| `DELETE /api/session/<s>/clip?video=` | The clip into `trash/<date>/<s>/`, its matches and moments kept by the bin. |
| `DELETE /api/session/<s>` | The session whole into [the bin](bin.md#a-deleted-session): `{session, trash, clips, logs, matches, moments}`. 400 while a batch is being brought into it. |
| `POST /api/scan` | Registers every session folder. |
| `POST /api/import` | `{session?}`: the pre-database `session.json` files, once. |

## Clips, logs and frames

| Route | What it gives |
|---|---|
| `GET /video/<s>/<file>` | A clip as the browser plays it: the clip itself when it is H.264, else its proxy when one was made. |
| `GET /frame/<s>/<file>/<t>` | The frame at that video time, a JPEG. |
| `GET /blackbox/<file>` | A log as it is, as a download (for Blackbox Explorer). |
| `GET /`, `GET /config`, `GET /static/...` | The player, the configuration page and their files. |

## Inbox, bin and devices

| Route | Body, and what it does |
|---|---|
| `GET /api/inbox` | The batches and their status. A batch a device is still uploading is listed as `uploading`, with what has arrived of it (see [The drop](drop.md#an-upload-in-the-inbox)). |
| `POST /api/inbox/<batch>/retry` | A failed batch, tried again. |
| `GET /api/bin` | The clips in `trash/` by id: kind, why, size, session, days left, asked/error. |
| `GET /api/bin` | A session deleted whole is an item too, `kind: "session"`, with `clips`, `logs`, `matches`, `moments` and its `place`; each of its clips follows it and names it in `of`. |
| `GET /api/bin/<id>/play` | The clip as the browser plays it (an H.264 copy of one that is not). |
| `POST /api/bin/<id>/restore` | `{to?}`: a clip asked back for the server's turn (`{asked: true, ...}`). A deleted one whose session is gone, with no `to`: 409 with `session: true`. |
| `POST /api/bin/<id>/restore` | The id of a deleted session: `{to?}`, the session asked back whole. |
| `GET /api/devices` | The devices paired for the drop (never a token), and the drop's own address when it has one. |
| `POST /api/devices` | `{name}`: a new device with its token, in this answer only. |
| `DELETE /api/devices/<id>` | Revokes one. |
| `/drop/...` | The paired devices' own door, with their token: see [The drop](drop.md#the-protocol). |

## Places

| Route | Body, and what it does |
|---|---|
| `GET /api/places` | The places in the order they were first named: `[{name, color, pos, sessions}]`. |
| `POST /api/places` | `{name, color?}`: defines a place, or changes its colour. `{name, rename}`: another name, its sessions with it; not together with a colour. |
| `DELETE /api/places/<name>` | Drops a place from the list. The sessions flown there keep its name. |

## Tags

| Route | Body, and what it does |
|---|---|
| `GET /api/tags` | The tag vocabulary. |
| `POST /api/tags` | `{name, category, color?}`: defines a tag in a category, or moves it there. |
| `DELETE /api/tags/<name>` | Drops a tag's definition. |
| `GET /api/tag-usage[?session=]` | How many moments use each tag. |
| `POST /api/tag-categories` | `{name, color?}`: creates a category (that needs `color`), or changes its colour. |
| `DELETE /api/tag-categories/<name>` | Drops an empty category. |

## Tricks

| Route | Body, and what it does |
|---|---|
| `GET /api/tricks[?craft=]` | The tricks in force: params with default and source, presets, crafts (declared and seen in the logs), segments, tricks, the feature names per segment kind. |
| `GET /api/tricks/layer` | The pilot's layer kept in the database. |
| `POST /api/tricks/layer[?etag=]` | The layer, whole. A bad layer: 400 with the place named. A stale etag: 409. |
| `DELETE /api/tricks/layer` | Removes the layer. |
| `GET /api/tricks/export` | The layer as a tricks file (TOML). |
| `POST /api/tricks/import` | `{text, mode: replace\|merge}`: a tricks file brought in. |

## OSD

| Route | Body, and what it does |
|---|---|
| `GET /api/osd` | The OSD profiles derived (cells, formats, warnings), the ones that do not derive, the Configurator fonts, the built-in layouts. |
| `GET /api/osd/doc` | The profiles as kept. |
| `POST /api/osd/doc?etag=` | `{version, profiles: {name: ...}}`, whole. Every profile must derive; a stale etag is a 409. |
| `DELETE /api/osd/doc` | Removes the pilot's profiles. |
| `POST /api/osd/derive` | `{dump \| settings \| profile, font \| mcm, grid?}`: gives `{profile (the font packed in), layout, glyphs}`. |
| `POST /api/osd/probe` | `{profile, session, video, t, op: probe \| fit \| fonts}`: what the profile reads on that frame, cell by cell; the grid that reads it best; the fonts ranked. |

## Shares

| Route | Body, and what it does |
|---|---|
| `GET /api/shares[?session=&all=1]` | The shares that are up (with the clip's name and the moment's title), plus whether the server has a public URL. |
| `POST /api/share/preview` | `{session, moment \| video, start?, end?, pad?, text?, sticks?, audio?, poster?}`: the bundle rendered into the cache, served back at `/share-preview/<id>/` (the player's look before publishing). Without `start` and `end` the window is the moment and `pad` s each side: 2, or 0 for a moment of 10 s or longer, unless given. |
| `DELETE /api/share/preview/<id>` | Drops a preview. |
| `POST /api/share` | The same plus `{expires?, preview?}`: published (a preview whose facts still match is taken as it is). Gives the share's row with its url. |
| `POST /api/share/<token>` | The same, as an edit of a share that is up: the bundle made again and swapped in under its token, the row updated, the expiry kept unless given. The body names what the share is of, as its row has it (the session, and the moment or, for a clip's own window, the clip under any of its names). Another moment or clip is a 400 that says both, before anything is cut. One that is not there is a 404, as on the other share routes. |
| `DELETE /api/share/<token>` | Takes one down. |

## For a CLI on another machine

| Route | Body, and what it does |
|---|---|
| `POST /api/cli` | `{args, async?}`: runs one of the commands that need the clips, the logs or the cache, on the server. With `async` it gives `{job}`. |
| `GET /api/cli/<job>` | The job, for the client to poll. |
| `GET /api/file?path=` | A file the command made on the server (a frame, a sheet): the cache only. |
| `GET /api/store` | Which store the server uses, and its data dir. |

## The token's page

| Route | What it gives |
|---|---|
| `GET /login?next=` | The page that asks for the server's token. With the token already, or on a server without one: on to `next`. |
| `POST /login?next=` | `token=...` as a form's body: the cookie for it and the way to `next`, or the page again with a 401. `next` is `/` or `/config` with its query; anything else is `/`. |

## The server's build

| Route | What it gives |
|---|---|
| `GET /api/version` | `{version, commit}`: which acroscope the server is. `commit` is the whole hash, or `null` when the build does not know it (see [Which build is running](releases.md#which-build-is-running)). `open: true` is there only on a server that other machines reach and that asks for no token ([Where it listens](access.md#where-it-listens)). |
