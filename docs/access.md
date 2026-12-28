# Who the server answers

The server holds everything: the clips, the logs, the matches and the moments, and it can change and delete them.
Three things decide whether a request is answered: where the server listens, the token, and where a write comes
from.

| The server | Who it answers |
|---|---|
| listens on its own machine, no token: how `acroscope serve` starts | programs on that machine, asking by address or as `localhost` |
| has a token | whoever sends the token, under any name |
| listens beyond its machine, no token | whoever reaches the port. It says so at its start and on the configuration page. |

There are no accounts: one token, for everybody who may use the server.

## Where it listens

- **`acroscope serve` listens on `127.0.0.1`**: no other machine reaches it.
- **`--host 0.0.0.0`** listens on every address the machine has, `--host <address>` on that one.
- **The image passes `--host 0.0.0.0`**: a container is reached through its published port, so there the `ports:`
  line decides. [`compose.example.yaml`](../compose.example.yaml) publishes on `127.0.0.1`.
- **A server that other machines reach without a token starts all the same**, with a warning on its first lines.
  On a home network of one's own that is a choice; anywhere else it hands everything to whoever is there.
- **In a container the server cannot see where its port is published.** It warns while it has no token, also where
  the port is kept to `127.0.0.1`.

## The token

`ACROSCOPE_TOKEN`, in the environment of the server. Set, every route asks every request for it.

- **Make one** with `openssl rand -hex 32`, or `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- **At least 16 characters**, plain ASCII with no space. `serve` does not start with another: nothing slows down
  whoever tries tokens, so one has to be long.
- **It is sent in a header or kept in a cookie**, never in an address: `?token=` is not read. An address is kept in
  histories and written into logs.
- **A request without it** is a 401 that says only that. The server's log never holds the token.
- **To change it**, set another and start the server again: every browser and every CLI is asked again.
- **There is no https in acroscope.** The token travels as it is, like everything else. On a network you do not
  trust, a reverse proxy with a certificate goes in front.

What is answered without the token:

| Route | Why |
|---|---|
| `/login` | The page that asks for it. It holds nothing. |
| `/` and `/config`, as a `GET` | Sent on to `/login`. Nothing of the page is served. |
| `/drop/...` | [The drop](drop.md) asks for a paired device's own token on every request. |

### In a browser

- **The player and the configuration page ask once.** Opened without the token, either leads to `/login`, a page
  with one field. The right token leads back to where the browser was going.
- **The browser keeps a cookie for a year.** It holds a digest made with the token, not the token.
- **No script reads the cookie** (`HttpOnly`), and it is not sent with what another site's page asks for
  (`SameSite=Lax`). Behind a reverse proxy that says the page came by https (`X-Forwarded-Proto`), it is `Secure`.
- **The clip, the frames, a log's download and the share preview** come with the cookie: a browser puts no header on
  those.
- **To have a browser forget it**, delete the site's cookie there.
- **A page left open while the token changes** opens again at its next request, which leads to `/login`.

### From the CLI

- **`ACROSCOPE_TOKEN`** in the CLI's environment, or the one line of **`~/.config/acroscope/token`**, beside `url`
  ([A CLI on another machine](data.md#a-cli-on-another-machine)).
- **Keep the file to yourself**: `chmod 600 ~/.config/acroscope/token`.
- **Set but empty** is no token, and the file is not read.
- **The file is the CLI's.** A server started on the same machine asks for what its own environment says.
- **It goes to the server `ACROSCOPE_URL` names** as `Authorization: Bearer <token>`. Where that server sends the
  CLI on to another address, the token is not carried along.
- **Any other client** sends the same header: `curl -H "Authorization: Bearer $(cat ~/.config/acroscope/token)" http://<server>:8070/api/sessions`.

### From the companion app

- **A paired phone needs nothing new.** It uploads through [the drop](drop.md), with the token it was given when it
  was paired.
- **Pairing is done on the configuration page**, which is behind the server's token.
- **A device's token opens the drop and nothing else**; the server's token does not open the drop.

## A write from another site's page

A page open in a browser that reaches the server can send it a write without being let read the answer. Such a
write is refused with a 403, with a token or without.

- **The browser says where a write comes from**, and a page cannot make it say otherwise: in `Sec-Fetch-Site` where
  the browser sends that (to https and to `localhost`), else in `Origin`.
- **`Sec-Fetch-Site`** has to be `same-origin`, or `none` (the browser itself).
- **`Origin`** has to name the host the request was sent to: the request's `Host`, or a name in `X-Forwarded-Host`.
- **A request with neither** is no browser's (the CLI, the app, `curl`) and is taken.
- **A read is answered wherever it is asked from.** Another site's page cannot see the answer, and with a token it
  gets a 401: the cookie does not go along.
- **A body whose end cannot be told is a 400**, on every route: chunked, a `Content-Length` that is no number, or
  two of them.
- **So is a body sent with a `GET` or a `HEAD`.** No route reads one, and behind a reverse proxy what is left unread
  would be taken for the start of the next request, which is somebody else's.

## Under a name

- **A server on its own machine with no token answers by address or as `localhost`**, and under no other name: a
  403.
- **Why:** a page from anywhere can have its own name point at your machine. To the browser the server is then
  that page's own site, and the page reads and writes as the player does. Its requests come under that name.
- **With a token, any name is served**: such a page does not have the token.
- **A server that other machines reach without a token** cannot know its names (a reverse proxy's, the home
  network's). It serves under any, and is as open to such a page as to everything else.

## Behind a reverse proxy

- **Pass the `Host` on**, or send the name the proxy was asked under as `X-Forwarded-Host`. Over https the browser's
  `Sec-Fetch-Site` decides and neither is needed.
- **A proxy without a login of its own opens the server** to whoever reaches the proxy: set the token.
- **A proxy with a login of its own** can send the token itself, so that nobody is asked twice: it sets
  `Authorization: Bearer <token>` on what it sends on. Not on `/drop/*`: there the header is the device's.
- **Over plain http, leave the pages' `Referrer-Policy` alone.** With `no-referrer` set on them, the browser does not
  say where the token's form comes from, and the token is not taken.
- **The drop** needs a way past the proxy's login: [Behind a reverse proxy](drop.md#behind-a-reverse-proxy).
- **A server on the proxy's own machine**, listening on `127.0.0.1`, is asked under the proxy's name: it needs the
  token ([Under a name](#under-a-name)).

## What it does not do

- **No accounts and no passwords**: who has the token may do everything.
- **No limit on wrong tokens.** A long random token is what stands against trying.
- **No button to sign out**: the cookie is deleted in the browser.
- **Nothing stops another site's page from showing the player in a frame.** On a server with a token the frame gets
  the page that asks for it: the cookie does not go along. On one without, it gets the player.
