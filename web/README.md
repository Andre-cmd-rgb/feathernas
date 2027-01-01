# Web page of featherNAS

Two small programs without any runtime:

- **`featherd`** serves the page. It runs as `feather` and can open nothing in the shared folders itself (0770).
- **`feather-ctl`** runs as root and makes the changes. It also works as a command: `feather-ctl --help`.
- **`feather-ctl files`**, the file helper, is the same program once more, but as `feather-files` and without other rights. It
  opens, moves and deletes files for `featherd`. See [The file helper](#the-file-helper).
- **`feather-ctl stick`** is the same for a USB stick that somebody has opened on the page, as `feather-usb`. It sees nothing but that stick, and only reads. See
  [INTERFACES.md](../rootfs/INTERFACES.md#one-stick-on-the-page).

`featherd` sends every change of the settings to `feather-ctl serve` over a Unix socket, as a list of words. Both check it with
the same code (`common/`), so a mistake in one does not open the other. No shell is involved anywhere.

## Try it
    cargo run -p featherd -- --demo            http://127.0.0.1:8080, name robin, password feather-demo
    cargo run -p featherd -- --demo=setup      a NAS that starts for the first time
    cargo run -p featherd -- --demo=first      the same, freshly installed: there are 15 minutes for the button
    cargo run -p featherd -- --demo=copy       a new mirror, the first copy of the disks still runs
    cargo run -p featherd -- --demo=trouble    a NAS that needs attention
    cargo run -p featherd -- --demo=failed     a disk stopped working, with notes about what happened
    cargo run -p featherd -- --demo=readonly   the disks refuse to be written, and there is no internet
    cargo run -p featherd -- --demo=tailscale-connected   the window for Tailscale in one state, --help has them all

The demo invents its data, says so on the page and works on Windows, macOS and Linux. In the setup demo the
button on the front presses itself after 12 seconds; the setup code is `abcd-efgh-jkmn-pqrs`.

As root, for example in a container, it says "the user `feather` is missing" and stops: it never stays root, and only the NAS has that user. Start it as somebody else:

    cargo build -p featherd && install -m 755 target/debug/featherd /tmp/
    setpriv --reuid=nobody --regid=nogroup --clear-groups /tmp/featherd --demo

## Build and test
    ./build.sh                                 for the NAS, into dist/ (what the image needs: dist/INSTALL.md)
    cargo test                                 on any computer
    tests/e2e.sh                               both ARM programs together, needs Linux, python3 and qemu-user-static 9.2;
                                               with a Chromium also the real page in it, against the real servers
    MEASURE=1 tests/e2e.sh                     also size, memory and time per request
    tests/ui_looking.sh                        the setup step "disks" in a real browser, with a slow disk
    tests/ui_parts.sh                          everything else of the page in a real browser, see tests/ui

The last two run against a made-up NAS. They need Chrome or Chromium and nothing else. For other browsers, `PAGE=FILE tests/ui_parts.sh` writes a page
that tests itself.

To run the unit tests as ARM code, build them with `cargo test --target armv5te-unknown-linux-musleabi
--no-run` and start them with `qemu-arm-static`. The front end has no build tools: `featherd/build.rs` puts
`ui/index.html`, `app.css` and `app.js` into one compressed file for each look. The font (`ui/fonts`) and the scripts that not every visit needs come on their
own, with the hash of their content in the name, so a browser keeps them for good.

## Measured on 24 December 2026
On a PC: size and memory on an emulated ARMv5 machine with Linux 6.18, times with `tests/e2e.sh`. **The times
say nothing about the NAS**, whose processor is much slower.

| | Goal | Measured |
|---|---|---|
| `featherd` + `feather-ctl` | under 2.2 MB together | 1.00 + 1.12 MB |
| Memory of `featherd` after the tests | under 4 MB | 0.92 MB |
| Memory of `feather-ctl serve` | | 0.80 MB, 8.9 MB for a moment while it checks a password |
| Memory of `feather-ctl files` | | 0.92 MB, a quarter of it its own |
| Processor time without visitors | below 0.2 % | see `tests/e2e.sh`. Only the numbers for the graphs, every 2 s |
| Memory for the graphs | | 45 KB, always the same |
| Whole page, one request | under 64 KB | 63 KB, and once 28 KB for the font |
| Live numbers, once per second | | 0.35 KB, 2 ms in the emulator |

Checking a password can take up to 32 MB on a fast machine: the cost is chosen when the password is set, so that
it stays below one second.

## Crates
Versions are exact and `Cargo.lock` is part of the repo.

| Crate | Why |
|---|---|
| `scrypt` (with `sha2`, `hmac`, `pbkdf2`, `salsa20` from the same RustCrypto project) | Stores the password. Pure Rust, tested against RFC 7914. Not something to write by hand |
| `libc` | Structures of Linux calls such as `statvfs` that the standard library does not offer. Only declarations |
| `zopfli`, `sha2` in `build.rs` | Compress the page and make the hashes for its security policy. Not part of the programs |

HTTP, JSON, the ksmbd.conf editor and the parsers are our own, each a few hundred lines with their tests.

## The parts of the page
`ui/app.css` begins with the sizes, distances, corners and colours. Each part exists once, and pages only put them
together. Nothing of the browser's own is used for dropdowns, ticks, questions or mistakes in a form.

| Part | In `ui/app.js` |
|---|---|
| Button that shows that it works, address to copy | `button`, `copyable`, `copyCode` |
| Text and password field, form | `field`, `password`, `form` |
| Switch, cards to choose from, dropdown | `toggle`, `choices`, `pick` |
| Window over the page, question before a change | `dialog`, `sure` |
| Message at the bottom, progress, empty page | `say`, `meter`, `empty` |
| Pictures of the looks to choose from | `looks` |

- Windows and dropdowns are `<dialog>` elements, so the browser itself keeps everything behind them out of reach. On
  phones they come up from below. All of them work with the keyboard alone, and the focus goes back afterwards.
- There are two looks, Sunset and Midnight, each for light and for dark. **The standard is `LOOK` in `common/src/settings.rs`**, for
  every NAS that has not chosen one. The choice is a setting of the NAS (`/etc/feather/look`), and `featherd` sends the page that
  was built with it. So the first thing anybody sees has the right colours, also before the login. Another look needs its colours in
  `app.css` and its name in `LOOKS`, there and in `app.js`.
- Text has a contrast of at least 4.5 to 1, borders and signs of 3 to 1, in both looks. A test in `page.rs` checks the colours, and
  `tests/ui/looks.js` measures all text on every page.
- Up to 699 pixels the pages are at the bottom, on wider screens at the side. From 700 on, every page
  is one surface that fills the window (`.two`, in Folders `.split`), with lines between its parts. Phones have cards. The graphs stay small on
  every screen, and on Home many folders scroll in their list, not the page. With several warnings in a low window Home does scroll.
- **The graphs are never empty.** `featherd` writes the numbers down all the time (`featherd/src/past.rs`): every 2 seconds for 10 minutes,
  and for each minute of 24 hours the mean and the highest value. Two rings of a fixed size in memory, filled from `/proc` and
  `/run/feather`, so no disk is asked: how warm one is comes from the last look of the NAS, and not at all while it sleeps. They begin again when the NAS or `featherd` starts. The page gets them with its first
  answers (`/api/past`), and again whenever it has missed something, for example after a sleep of the PC.
- Nothing looks like the browser: scroll bars, fields, switches, dropdowns, hints and focus rings are ours. `overflow: scroll` is never
  used, because it draws a bar also where there is nothing to scroll. `tests/ui/bars.js` looks for that.
- If the NAS says nothing for 12 seconds, the page says so. A token that is too old, because somebody has signed in again in another tab, is
  asked for once more by itself (`renew` in `app.js`).
- `state` is asked for only when something changed, and the page is drawn again only if the answer is different.

## Files: what the page and the server say to each other
The page Folders is a list of files. `featherd/src/files.rs` takes every request apart, checks it and sends the
answer. Where the files really are is behind the trait `Store` in the same file: `nas_files.rs` for the NAS, which asks the
file helper for everything, and `demo_files.rs` for the demo.

### Who may ask
As for every other change: signed in, our own origin, the token in `X-Feather-Token`. `401` without a login (the page
shows the login), `403` for another origin or a wrong token. A download needs the login and the random number that
`do=get` has given out. What the person who is signed in may do in a folder is decided by the rules of that folder:
"can open" refuses every change. The page hides what is not allowed, the server refuses it. **The owner of the NAS can look into every
folder on the page**, also into those that say "No access" for them: they could give themselves that right at any time. Over the network
"No access" holds for them as well.

### Names and paths
- A name is **bytes**, 1 to 255 of them, without `/` and NUL, and not `.` or `..`. Anything else is a good name.
- A path is `SHARE/folder/folder`. `SHARE` is the name of the shared folder as in `state`, not its place on the disk. The
  whole path has less than 4000 bytes. The server never joins it to a string: it goes down name by name.
- To the server: percent signs, as in a form. A byte that is not UTF-8 is `%80` to `%ff`.
- To the page: JSON. A byte that is not UTF-8 is `\udc80` to `\udcff` (half a character that UTF-8 cannot have), so nothing
  gets lost and the page can send the same name again. `quote_name` does this.
- The page shows control characters and marks for the direction of writing as visible signs. Every name can be opened,
  renamed, downloaded and deleted. New names must also work in Windows: the page refuses `\ / : * ? " < > |`, a dot or a
  space at the end, `CON`, `NUL` and the like, and more than 240 bytes. Of an upload, only such files are left out, and it says so. The server
  does not check this.

### `POST /api/files`
The body is a form, at most 128 KB, with `do=` and the fields below. `name=` may come many times (at most 4096).
The answer is lines of JSON (`application/json`, one line is one value), sent while the work goes on (`Transfer-Encoding:
chunked`). Hanging up stops the work. **The last line has `ok`.** `{"ok":false,"text":"One plain sentence."}` is
shown as it is. An answer without a line with `ok` was cut off. Refused before anything began: the same line with status `400`.
The page cuts long lists of names into several requests, each under 120 KB.

- **Names that differ only in upper and lower case are the same**, as in Windows. The same file may get other capital letters.
- **Links** are not followed, listed, counted or downloaded. There are only files and folders.

| `do=` | With | Lines of the answer |
|---|---|---|
| `list` | `path` | first `{"can":"write","bin":true,"free":727400000000,"rights":{...}}`, then one line per entry, in any order: `["d","Name",TIME,SIZE]` or `["f",...]`, then `{"ok":true}`. `can`: what I may do here (`none`, `read`, `write`). `bin`: the shared folder has a recycle bin. `free`: bytes, or `null`. `rights`: who can use this folder, see below. A folder **with rules of its own** has its `rights` as a fifth value; every other one has those of the folder that is listed. The first 100 entries are sent at once |
| `count` | `path` | every quarter of a second `{"files":3,"folders":0,"bytes":10}`, at the end the same with `"ok":true`. After 60 s it ends with `"more":true` as well: "more than ..." |
| `new` | `path` `name` | makes a folder. If the name is taken by a folder: `{"ok":false,"text":"...","folder":"House"}`, with the name as it is on the disk. The page goes on with that one when somebody uploads a folder `HOUSE`. Without `folder` something else has the name |
| `name` | `path` `name` `to` | another name in the same folder. Never replaces anything |
| `check` | `path` `name`... | `{"ok":true,"taken":["a.txt","Old"],"folders":["Old"],"marks":["9f...","03..."],"into":"9f...","free":5000}`: which of these names exist, and which of those are folders. The names as they were asked. `marks`, in the order of `taken`: which version it is, and in which folder (numbers of both, size, time of the content, time of the last change of anything). `into`: which folder this is, 16 hex digits, also if none of the names exists. Before an upload |
| `del` | `path` `name`... `how=bin` or `gone`, `id` | `{"n":120}` while it works, then the last line as below. `bin`: into the recycle bin as the file server does it (kernel series `shares`). Refused if there is none, and nothing is deleted. `gone`: for good. Any other `how`: `400` |
| `undo` | `id` | takes back everything that was deleted with this `id`. Waits up to 20 s until that has really stopped, and until an earlier `undo` with this `id` has. If that one has brought everything back, the answer is `{"ok":true}`. If it is still going on after that time: `"ok":false` with `"undo":"ID"`, so it can be asked for again |
| `bin` | `who` | what is in the recycle bins of all shared folders: `{"n":120}` while they are read, then the newest 1000 things, the newest first, `["f","Photos/2026/a.jpg",TIME,SIZE]`: the place where it was, when it was deleted (0: nobody knows), and for a folder the size of all that is in it. A fifth value is the name of the person who has deleted it. It is missing if nobody knows it, or if several people have deleted what is in a folder. A sixth value is the place where it really was, if that is not its place in the bin: `Photos/Own (2)/a.jpg` in there can be from `Photos/Own`. Without a name the fifth is `null` then. With `who`: only what this person has deleted. Then `{"all":2300,"now":"1798200000123-1798100000456"}`, how many there are, when the reading began (in milliseconds since 1970, and when `featherd` has begun by the same clock), and the last line. A folder that is not in the share any more is one thing. Of a folder that is still there, each deleted file is one |
| `gone` | `thing`... `seen` | deletes these things from the recycle bin for good. `thing` is a place as in `bin`. `seen` is the `now` of the list that somebody has chosen from: what has come or changed since then stays, and is named in `left`. Nothing is deleted without `seen`, or if the clock was set since then. May ask as below |
| `back` | `thing`... | from the recycle bin back to where it was: `{"ok":true,"place":"Photos/Own"}`. Missing folders are made. A folder that is there already gets the content, only files get a number. If it is not certain where it was, it asks first and names the place |
| `get` | `path` `name`... | `{"ok":true,"id":"ID"}` for the download below. No `name`: the folder itself |
| `see` | `path` `name` | the same for exactly one picture, video or text, to look at it in the page. `400` with a sentence if it is a folder, or if its ending is not in `SHOWN` (`files.rs`) |
| `pick` | `path` `name`... `into` `how=skip` or `both` | copies from a USB stick into the folder `into`. No `name`: everything in `path`. `{"n":120}` while it looks for folders with rules, then `{"ok":true}` when the job `pick` has begun: how far it is stands in `live`, as for every job. `skip` leaves out files whose name is taken, `both` gives them a number |

**A USB stick** is a path like any other, `:usb-sdc1-12/DCIM`: the part and the number that the kernel gives a disk each time it is plugged in. `state` has the parts of each
USB disk in `parts`. `list`, `count`, `get`, `see` and `pick` work there, for the owner only. Everything that would change something is refused. The first question
opens the stick, which can take some seconds.

The recycle bin (`Recycle bin` in the first level of a share) is in no list, and no `path` leads into it: only `bin`, `gone` and `back` do. It
cannot be renamed, deleted or replaced. Only the owner sees what is in it. `bin empty` (`POST /api/do`) empties those of all shares at once. If
folders with rules of their own are left, the result of the job is `{"ask":"...?","names":["Private"],"bins":["Films"],"question":"1798200000123456789"}`: the question, the
shared folders that it is about, and its number. After a yes the page sends `bin empty sure 1798200000123456789 Films`. That deletes only the folders with rules that the last question was about, and only
there: the question may be answered hours later, or on another page. If such a folder came later, if it or a folder around it has changed since, if there was another
question, or if somebody has set the clock, it stays and there is another question. Without `bins` or `question` there is no button.

### Deleting, and taking it back
**One deletion is one Undo**, however many requests it takes and also after Cancel. For this the page makes up the `id`, 32 hex digits
from `crypto.getRandomValues`, once per deletion. The last 16 deletions are kept, in memory.

The last line of `del`, `undo` and `back`:

| | Means | The page |
|---|---|---|
| `"undo":"ID"` | there is something to take back. After an `undo`: something is still in the bin and can be tried again | offers Undo, or "Try again". Without it only after Cancel or a lost connection, when there was no last line |
| `"left":["a.jpg"]` | these are still in their old place (at most 20 names), everything else is done. `text` says how many and why | shows `text` and reads the list again |
| `"ask":"One question?"` | needs a yes. Asked before folders with rules of their own are deleted for good (nothing is touched yet), and before something from such a folder is put where more people can use it (the rest is done, `left` waits) | shows it. After a yes, the same request again with `sure=1` |

Deleting and putting back ask for the rights of everything they touch, not only of the folder one is in: if somewhere in it is a folder
that I may not change, **nothing** is deleted. Nothing goes back into a folder that I may only look at; if it is gone, the next one above counts.
Folders are never skipped without a word.

`new`, `name`, `del`, `undo` and `back` say `ok` only when the change is on the disk, as an upload does: the file system alone would write it
up to 15 s later. If a disk is silent, that can take longer than `featherd` waits for the helper (90 s). Then the answer is an error, also if the
change has been made. Deleted files are in their place, or in the bin with an Undo. If the disk falls silent in the middle of the moves,
some can also be in the bin without one. Nothing is lost, and Put back works for all of them.

### Who can use a folder
`rights` is the object that `common/src/rules.rs` works out from the folder and those above it:
`{"own":true,"from":"Private","access":{"anna":"write","tv":"none"},"shut":{"tv":""},"rules":{"anna":"write","tv":"read"},"unknown":0}`

| Field | Means |
|---|---|
| `own` | this folder has rules of its own |
| `from` | the folder whose rules count here, as a path in the share. Empty: the shared folder itself |
| `access` | what each person really can do here: `write`, `read`, `none` |
| `shut` | for whom a folder above is closed, and which one. Closed above is closed below, whatever the rules here say |
| `rules` | only with `own`, else `null`: what is stored, also for people in `shut` |
| `unknown` | entries for people who do not exist any more |

The window shows what is stored **and** what counts: "No access, because Films is closed. Here: Can change". So nothing is stored that
one does not see.

Changes go through `feather-ctl` like every other one, with `POST /api/do`: `folder access SHARE PATH anna=write tv=none` and `folder same
SHARE PATH` (back to those of the folder above). `state.conf.can_rules` says whether this system can do it; without it the page
does not offer it. A folder whose path has control characters or is not UTF-8 needs another name first: this request has text, not bytes, so
the page must not even send it. It could hit another folder with a similar name.

### `GET /get/ID`
One file as it is, anything else as a zip (`zip.rs`: written while it is sent, no compression, zip64, without the recycle
bin). Always nosniff, `no-store` and `Content-Security-Policy: sandbox; default-src 'none'`. A download (`get`) is an
`attachment` with the type `application/octet-stream`. What the page shows (`see`) is `inline`, and its type comes from the short list `SHOWN`
by the ending of its name: pictures, videos, and `text/plain` for every text. Never from the content, and never HTML or SVG, which could run something. One file also has `Accept-Ranges`, `ETag` (size and time) and answers
`Range` (one range, else the whole file) and `If-Range` with `206` or `416`. `404` with a sentence as text: the file or the
ID is gone. An ID works until there are 16 newer ones of the same sort (download, picture, video, text), so a broken download can go on, and a
hundred pictures later the film in another tab still plays.
What somebody looks at has places of its own: ten, four of them for one device. A download has six, four of them for one device. If they are taken,
every request waits for up to 3 s: a player that jumps in a film cuts its old connection at the same moment, and a download gives its place back a
moment after its last byte. Only then the answer is `503`, and for a download `get` already says so, because the page can show that and a browser cannot.
A file that gets shorter while it is sent ends the connection: the browser reports a failed download, never a wrong file. So does one that somebody
writes to meanwhile, if it is downloaded alone.

One thing that is odd does not take all the others from a zip. What could not be read, such as a folder that the helper may not open, is named in
`NOT IN THIS ZIP.txt` at its end, and a file that was changed while it was read in `CHANGED MEANWHILE.txt`. What still breaks it: a file that gets
shorter, and something that was selected and is not there any more.

### `POST /api/put`
The body is the file, any size (up to 15 digits), with `Content-Length`. Everything else is in one header, again as a form:
`X-Feather-File: path=Photos/2026/a%20b.jpg&how=new&time=1798110000`. It has to fit into the 8 KB of the head.

| `how=` | If the name is taken |
|---|---|
| `new` | `409`, and nothing changes. The page then asks |
| `replace` | the old file goes to the recycle bin. Without one: `400`, nothing changes |
| `gone` | the old file is gone for good. The page sends it only after it has said so, with `&mark=` and the mark from `check`. Another version is there by now, or comes before the upload is complete: `400` with "Somebody has changed this file...", nothing changes, and the page asks again when its other files are done. Without a mark: `400`, for a page from before an update. If there is a bin after all, it may go there |
| `both` | the new one becomes `name (2).ext` |

With `&into=` and what the first `check` has said, in every mode, the file only goes into that folder: if another one has its name by now, `400`
and nothing changes. The page sends it, also after a second question. Without it, for a page from before an update, any folder with this path will do
until the upload begins.

Any other `how` is `400`. Only a file is replaced: `400` if there is a folder, or for the recycle bin.

Answer: `{"ok":true,"name":"the name it has now"}`, **only after `fsync` of the file and its folder**: somebody may delete the original next.
`400` with a sentence: no right, no space, the disk refuses. The right to change the folder is asked for again when the file is complete. If the folder
was moved or renamed until then, the file is not stored, also if there is another folder with its name. After an answer that comes before the whole body was read, the server
reads on for up to 5 s, so that the browser sees the reason, and closes the connection. The file has no name until it is complete, so a
connection that is cut leaves nothing behind. The page sends one file after the other and asks `check` before. An upload counts as use of
the session, so that a long film does not end it.

### What stays of all this in the page
- An action works on exactly the things that were on the screen when its menu, its question or the properties opened.
- An answer that arrives late, when another folder is open or something else selected, changes nothing there (`begin` in `app.js`).
- What a question has promised is what is sent, also if the folder has changed since.
- An upload marks what is new, but never changes what is selected. A held key does things once. After Del nothing is selected.
- What the page knows ends with the sign-in (`forget` in `app.js`), and every restart of the NAS ends that. `tests/ui/restart.js` restarts it
  while the page is open.
- `tests/ui/careful.js` has a case for each way in which something could get lost, `demo_files.rs` for the demo's side.

`me` is the person who is signed in: `count` and `walk` skip folders that this person may not open.
The list at the end of a zip stays in memory, at most 24 MB, enough for some 200,000 files. The first note says how many had no room in it.

### Looking at files
The window for pictures, videos, texts and Markdown is a script of its own like Downloads (below): `ui/viewer.js` with `viewer.css`, loaded when somebody opens
the first file or selects the first picture. `SEEN` in `app.js` is the same list as `SHOWN` in `files.rs`, and a unit test compares them.
What copies from a USB stick (`ui/stick.js`) is another one, and so are the window for Tailscale (`ui/tailscale.js`) and the steps for a disk that is missing, new or dead (`ui/repair.js`). The window that asks for a folder (`ui/picker.js` with `picker.css`) is a part of it and of Downloads.

- The NAS only sends the file as it is. Nothing is made smaller there, its processor is too slow for that.
- One picture is loaded ahead, never more. Whatever is not on the screen any more is stopped, so that the NAS is free again.
- Of a text the page takes at most 1 MB. It finds out itself if that is UTF-8, UTF-16 or what older programs of Windows write.
- The renderer for Markdown is ours. It makes everything with `h()`: HTML in a file stays text, only `http` and `https` can be followed, and pictures in it are
  not loaded, because they could tell a stranger who reads the file. Depth and number of elements have an end, and its time grows only with the length of the text.
- What a browser cannot show gets one sentence and the button Download: HEIC in most of them, and films by how they were made.

### What the demo pretends
Three shared folders with believable files in memory, `Photos` and `Films` with a recycle bin, `Documents` without one.
`Photos/Old camera, 100,000 photos` is as large as it says. `Documents/Strange names` has names with HTML, a line break, no UTF-8, a mark
that turns the direction of writing, and so on. `Films/Private` has rules of its own. Uploads take as long as with 60 MB/s; up to 4 MB of a
file is kept and comes back, of a larger one only name and size. It asks before folders with rules of their own are deleted for good, but not
when something is put back. Upper and lower case are the same only for A to Z. A download of a made-up file has at most 1 MB. Its pictures are
drawn when somebody opens them, its films cannot be played, and `Documents/Garden plan.md` has a bit of everything that Markdown can do. A USB stick is always plugged in. Counting more than 1000 files
takes a second. Everything is as before after a restart of the demo.

## Downloads: what the page and the NAS say to each other
`featherd/src/downloads.rs` checks every request and puts the answer together. Behind the trait `Loads` is `nas_downloads.rs`, which speaks with
Transmission, or `demo_downloads.rs`. How the parts of the system work together: [INTERFACES.md](../rootfs/INTERFACES.md#downloads-torrents).

The page has a script of its own, `ui/downloads.js` with `downloads.css`, and what reads and seals the file of the VPN (`seal.js`, `vpnfile.js`). `build.rs` makes
one file of them, `/downloads-CONTENT.js`, which the browser loads when somebody opens Downloads for the first time. So whoever has no torrents
pays nothing for them, and the first page stays under 64,000 bytes. Its name comes from its content and its hash is in the rules of the first page, so
old and new never meet: after an update, an open page gets a 404 and says that it has to be loaded again.

| Request | Does |
|---|---|
| `GET /api/state` | `downloads` is true if there is something to ask for here. Else the page has no "Downloads" in its menu |
| `GET /api/downloads` | everything the page shows. 404 on a system without downloads, and if somebody builds one that hides them (`CHOICE` in `feather-ctl/src/torrents.rs`). Then the others say 404 as well |
| `POST /api/downloads` | one change, as a form with the word in `do`. The answer has `ok` and `text`, after `add` also `id` |
| `POST /api/torrent` | a .torrent file as it is, up to 4 MB. `X-Feather-File: path=Films/2026` says where it goes |

| `do=` | With |
|---|---|
| `on`, `off`, `clear` | `clear` takes all that are ready and no longer shared off the list |
| `add` | `link`, and if wanted `share` and `path`. Only magnet links, reduced to number, name and trackers. Works whenever the disks are there |
| `pause`, `go` | `id`, or `id=all`. `go` for a `problem`: what is really on the disk is checked, then it goes on |
| `remove` | `id`, `files=yes` or `no`. With files, a ready one goes to the recycle bin. `sure=yes`: also if what the NAS still has of it is the last copy |
| `free` | `id`: the second copy goes, the one that the NAS gives to others |
| `folder` | `id`, `share`, `path`: another folder for one that is not ready |
| `set` | `share` and `path` for new ones, `speed`, `up` (KB per second), `after` (`none`, `fair`, `long`) |

- **`state` of everything:** `off`, `getting`, `failed`, `nodisk`, `offline`, `waiting` (for the VPN), `full`, `on`. With a sentence in `text` where one is needed. While it is
  `waiting`, `vpn.state` says why: `connecting` is no fault, only `down` is.
- **`loading` in `GET /api/live`,** the number in the menu, counts only what is `loading`, and nothing while the `state` of everything is not `on`.
- **`state` of one:** `looking`, `loading`, `waiting`, `paused`, `checking`, `moving`, `shared`, `ready`, `problem`.
- **A link goes on our own list first,** then to Transmission. So it can be added while the program is still being loaded or cannot be loaded, and starts
  by itself later. If Transmission has forgotten one, it gets it again from there. A .torrent file is not kept, and is refused without the program.
- What Transmission says about a fault goes into the log without names. The page gets a sentence of our own (`fault()` in `downloads.rs`).
- `featherd` asks Transmission every 2 seconds while somebody looks, else every 15, or every 2 minutes if there is nothing to do. When something is
  complete, it asks `feather-ctl` to take the files, and then the file helper to put them into their folder.
- **Transmission speaks with strangers, so nobody trusts it:** its answers are at most 1 MB, have a minute, and are only read as data, its names are only text, and it can never say
  where files go. That stands in a list that only `feather-ctl` writes.
- **Before Transmission deletes its own files,** the owner must have each of them: a second name of the same file, or the copy that was made, which has its
  size and time and no second name. Another file that is called the same and is as long does not count, and neither does one that was changed.
- **The hidden name `.feather-...`** is there until all of a download is in its folder, and stays if that was broken off. The next try deletes it, but only
  if everything in it is from this download. Else somebody has put something into it: then it is called "Left from a download", and nothing is deleted.

## How it stays quiet
Everything the page shows comes from memory. Disk health is read by the image's board service while a disk is
awake anyway, `drivetemp` is not used because it can keep a disk from sleeping, and folder sizes are not shown
because counting them would wake the disks. The page asks once per second on Home, every two seconds
elsewhere, and not at all in a hidden tab. Without a visitor both programs only wait. While downloads are on, `featherd` looks after them now and then.

## The file helper
`feather-ctl files` (`feather-ctl/src/files.rs`) is the only part of the page that gets at files. It starts as root, makes the socket
`/run/feather/files.sock` (0660 root:feather), becomes `feather-files` for good and answers one question per connection. The questions are in
`common/src/files.rs`, all calls to the kernel in `common/src/kernel.rs`.

| | How |
|---|---|
| Paths | Only shared folders of `ksmbd.conf` that are on a data disk. Below them the kernel resolves every path itself (`openat2` with `BENEATH`, `NO_SYMLINKS`, `NO_MAGICLINKS`, `NO_XDEV`), all other calls take one name in an open folder. So nobody can swap in a link between a check and its use |
| Download | The helper opens the file and hands it over (`SCM_RIGHTS`), `featherd` sends it with `sendfile`. A slow browser keeps nothing busy here |
| Upload | Into a file without a name (`O_TMPFILE`) that gets one when all of it is on the disk. If the connection or the power is cut, it is gone. `replace` swaps old and new in one step, so a version that somebody saves at that moment lands in the bin as well. If the power goes at that very moment, both can be in the folder, one of them with a long number behind its name. 2 % of the disk, at most 4 GB, stay free |
| Recycle bin | The same layout as the file server makes, see `kernel/patches/shares`. A folder that is not in the bin yet moves as a whole. In a folder with rules of its own only root can make the place in the bin, so `featherd` asks `feather-ctl serve` for it (`bin prepare`) and then the helper once more |
| A place with a number | If a folder has got other rules since something of it was deleted, the next things go to `Own (2)` in the bin. Whoever makes that folder, ksmbd or the helper, notes it on it (`trusted.feather-number`), so the list and "Put back" know that it was `Own`. Without the note, from an older version, `Own (2)` may be right or not: then there is a question that names the place. Two such places in a folder that comes back as a whole are joined, unless they have other rights than each other |
| 30 days | The daily tidying (`tidy_bins` in `ops.rs`) deletes a file 30 days after its note says that it came into the bin. The same for a link and for an empty folder. What is unsure stays: a thing without a note, and everything in a folder that the tidying sees for the first time, waits 30 days from then on. For that it writes the same note, without a name if nobody knows it. If it cannot, nothing is deleted. And only if the clock can be trusted, see `clock.rs`. Until then the tidying writes notes and deletes nothing |
| Hiding the bin | `feather-ctl` gives the bin of each share on a data disk the attribute `trusted.feather-hidden` when it writes `state.json`, see `kernel/patches/shares`. `bin` in `state.json` is only true for those |
| Who deletes something | `feather-ctl marks`, started by the helper before it gives its rights away, writes it on the thing, see `feather-ctl/src/marks.rs`. It keeps one right of root for that (`CAP_SYS_ADMIN`) and seccomp leaves it 26 calls: talk to the helper, attributes, memory. If it does not answer, things are deleted without a name. If it is gone, the helper starts again as soon as nobody needs it |
| Large folders | Lists are sent while they are read, trees are visited without recursion and with one folder open at a time |
| Limits | 16 threads, 64 MB of memory, no new rights, no core dumps, seccomp refuses 22 calls, among them starting a program and opening a network connection. In `featherd`: six files at once and ten more that somebody looks at, each time four of them for one device, and eight other long tasks |
| Others go first | Sending, counting and deleting run with the lowest priority for processor and disk |

New files are 0664, new folders 0775. The helper never changes owner or mode of anything that exists, and never the rules of a folder.
Known limit: folders whose path has more than 4096 bytes can be moved into the bin and are in the list, but cannot be opened, counted or deleted for good.

## Tailscale
The row in the Settings is only there if the system has the part for it (`can_tailscale`). `feather-ctl` does the work and writes `/run/feather/tailscale.json`,
`featherd/src/tailscale.rs` reads it, and the page shows it. What is in the file comes partly from a program that talks to the internet, so nothing is passed on as it is:

- The file may have 8 KB. Each field is checked and made anew: the address must be in 100.64.0.0/10, the name one of the internet, account and text without signs that
  nobody sees. A damaged file is shown as `failed`, never as off.
- **The link to sign in** must be `https` at `login.tailscale.com` or at the server that the owner has chosen, and `http` only if that server has none. Until somebody has used it, it is
  worth as much as a password: whoever opens it first gets the NAS into their network. So it is only in the answers for somebody who is signed in, and only while it is needed.
- `GET /api/live` has it as `tailscale`. `says` is the word in the row, `worry` a sentence for Home, or empty. `here` is the name of the NAS for somebody who has come through
  Tailscale, else empty, and `home` its address at home. With `here`, the addresses of folders have that name too, and the window says before it
  switches off that this page ends and where the other one is.

Who is let in is `let_in` in `auth.rs`:

| Visitor | What they have opened | |
|---|---|---|
| at home | an address at home | as always |
| in 100.64.0.0/10 | the address of the NAS in Tailscale, while it is on | let in. They need the login like everybody else |
| in 100.64.0.0/10 | any other address | not let in. Some internet providers give such addresses to their customers, so they can be strangers |
| at home | the address in Tailscale | not let in, nobody gets there this way |

- This is looked at again for each request, so a connection that is still open ends when Tailscale is switched off.
- The name in Tailscale, whole or only its beginning, counts only for a visitor from there. At home it is none of the NAS.
- **A NAS without an owner does not get one through Tailscale.** Its page says that the login has to be made at home.
- The address of the NAS cannot be changed from there, because somebody has to open the page at the new one within two minutes.

## Security
**The page uses plain HTTP and is meant for the home network only.** Someone who can listen in on the network,
for example on a Wi-Fi with a known password, can read the password while you sign in and can take over the
session. A certificate that browsers trust is not possible for a device at home without outside help. For a
safe way over a network you do not trust, use SSH: `ssh -L 8080:localhost:80 root@nas`, then
`http://localhost:8080`, or [Tailscale](#tailscale), which encrypts all the way to the NAS. `featherd` refuses visitors that do not come from a private
address or through Tailscale, so a port opened in the router by mistake does not show the page to the internet.

What is done against the two attackers we planned for:

**Someone hostile on the home network**
- No default password. The first login needs the button on the front or the setup code. The button counts only if
  exactly one device had the setup page open during the last five minutes. A phone that locks itself on the way still counts.
  Closing the page counts as leaving at once. This only works if the owner opens the page **before** pressing. If
  another device got the login, five quick presses delete it (until the setup is finished, and in the first hour that the NAS
  has run after the login was made, also over restarts). Accounts, access to the shared folders, name, look, network
  and when USB sticks are copied are then as they were before that login. Files stay, and so does what was done to the disks. Five presses also end what the page was still doing.
  A login that an older version has made is only deleted, and a note says that accounts and folders should be looked at.
  If something cannot be put back, the page and the red light say so, and the next login, after a restart, tries once more. For
  30 s after that the button does nothing, so that a press too many does not count for the next login. The
  [installation guide](../docs/install.md) asks for a direct cable, where there is no other device.
- The button has a socket of its own, only for root. It comes before anything that the page wants, and what counts is when it was pressed.
- While the NAS has no owner, `feather-ctl` carries out only three requests of the page: `admin setup` (the first login), `start keep`
  (this first start may stay) and `network keep` (the new address works). The file helper carries out none.
- Wrong passwords: three free tries, then the wait doubles up to 5 minutes, per address. Many addresses together
  are slowed down as a whole, but a browser that has signed in before is not affected. It keeps a mark that proves
  this, also after a restart of the NAS, until the password changes. During such a flood, a new browser may have to wait
  until it ends.
- Passwords are stored with scrypt, at a cost measured on the machine itself. The check is refused before any
  work is done if it is too early, so it cannot be used to keep the processor busy.
- Limits: 8 KB per head and body, 5 seconds for each, 32 connections, 12 per device. When all are taken, the
  oldest one without a login has to go, and somebody who is just signing in goes last.
- Erasing disks after the setup needs the password again, not only a session.

**A malicious page open in the same browser**
- Every change needs our own origin, a session cookie that other pages cannot send (`SameSite=Strict`), and a
  random token that they cannot read.
- Requests under a foreign name are refused, against "DNS rebinding".
- Security policy with hashes: no inline code, no other sources, no frames, no `innerHTML` (Trusted Types). Pictures and videos only come from
  the NAS itself.
- A file from a shared folder can run nothing, also if somebody opens its address alone: see `GET /get/ID` above.

**If `featherd` itself has a hole**
- It runs as user `feather` without any capability and cannot gain rights again. It can ask `feather-ctl` for the
  same things a signed-in person can, and nothing more.
- **That includes the files.** Whoever takes over `featherd` can read, change and delete everything in the shared folders through
  the file helper, also in folders with rules of their own: the owner may do all this on the page, and the helper cannot know who asks.
  What they cannot do that way: get out of the shared folders, read passwords or settings, or start programs.
- An update is kept in files that only root can open while it is checked and stored.
- It can switch Tailscale on and sees the link, so it could take the NAS into a tailnet of somebody else. From there nobody gets more than from home: the same
  page and the same folders, with the same passwords.
- Disks can only be erased with a token for exactly the disks that were shown, once, within 15 minutes, with the
  word ERASE, and after the setup with the password.

Known limits: file sharing passwords are stored as NT hashes, because SMB needs them that way (readable by root
only). The first login is also a file sharing login with the same password.

## When changes count for people who are connected
ksmbd asks for an account and its rights only when somebody connects. So `feather-ctl` ends the connections of those who lose
something, and only theirs (`disconnect` in `feather-ctl/src/ops.rs`):

| On the page | Whose connections end |
|---|---|
| Add a person, add or rename a folder | nobody's |
| Remove a person, new password (also the owner's, and a new setup after `admin reset`) | theirs |
| Rules of a shared folder, or of a folder in it | of everybody who can do less now. Whoever can do more notices it the next time they connect, in a folder with rules of its own at once |
| Remove a shared folder | of everybody who could open it |
| Replace or remove a list with a group (`@family`) that somebody has written by hand | everybody's: nobody here knows who is in the group |

All connections of that person end, so also their copies in other folders. When the page says that it is done, nothing of them is under way
any more. The order: the change is written, ksmbd.mountd has read it (`sharing` asks it), then
[the kernel](../kernel/patches/shares/README.md#end-the-sessions-of-one-person) ends the sessions and waits for their last request.
**If one of these steps fails, the whole file server restarts**, which ends all connections. A copy on a PC that was
finished before stays there.

## What ksmbd does differently from what one expects
- It tells `Anna` and `anna` apart, and phones begin a name with a capital letter. Our patch in `rootfs/patches-ksmbd-tools` looks for the
  name in small letters as well, but only when somebody logs in. A list in `ksmbd.conf` names an account exactly, here and on the page.
- An empty list of users means everybody. So a folder that nobody may open gets `valid users = .no-one`, a name
  no person can have. Removing the last person must never open a folder to all.
- `write list` beats `valid users`. So a removed person is taken out of every list, else a new person with the
  same name would get the old access.
- One wrong line and ksmbd refuses the whole file. It is checked before every change and after.
- `ksmbd.adduser` compares typed letters with an uninitialised value if it has no terminal, and shows the password
  in the process list if it is given with `-p`. So it gets a small terminal of its own (`feather-ctl/src/pty.rs`).
