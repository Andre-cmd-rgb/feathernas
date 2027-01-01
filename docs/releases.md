# Builds, tests and releases on GitHub

| Workflow | Starts | Does |
|---|---|---|
| **CI** | every push to `main` or `try/...`, every pull request, unless only documents have changed | scripts and workflows, boot tests, web tests, size limits, kernel settings, the kernel with only the required patches and with every series |
| **Documents** | the same, when a document has changed | seconds: do the documents name only links, files and commands that exist? |
| **Image** | the same, when something in the image or in a part changed | the whole image, the parts that are needed, all emulator tests, the page in Chrome, Firefox and WebKit (the engine of Safari), a rehearsal of the signing. Under **Artifacts**: the image and `report.md` |
| **Twin** | every pull request, when something in the image changed; by hand | nearly all emulator tests with the same system for a PC, in about ten minutes, see [tests/twin](../tests/twin/README.md). It never decides about a release |
| **Release** | a tag such as `v1.0.0` or `v1.1.0-beta.1`; by hand = rehearsal | builds, tests, puts the sources together, makes a **draft** that only the owner sees |
| **Upstream** | Mondays, or by hand | looks for new Linux 6.18.x, Buildroot, packages, Tailscale and Go, checks their signatures or checksums, opens a pull request and starts CI and Image on it |

**To try something before it is on `main`:** push it to a branch `try/NAME`. **CI** and **Image** run for it as they do for
`main`. Delete the branch afterwards: `git push origin --delete try/NAME`. The repository is public, so only push
what everybody may see.

**A pull request** from a branch of this repository, such as `claude/NAME`, gets the same as `try/`, also as a draft. GitHub merges
it into `main` for that, and this merge is tested. The statuses are on the newest commit of the branch. A new push to it ends the
older run. A pull request from a **fork** may only read here: it gets no statuses, all its tests are in one run, and nobody else
believes its results. One from a branch `try/...` of this repository was tested by the push, and is not tested again.

**A new push while a run is still going:** a push of the same work (`try/v15` after `try/v14`, with the older commit in it) ends the older run. What had
passed there still counts, if nothing has changed for it: at once after a push to the same branch or pull request, which waits until the
older run has put its results aside, and for a branch with a new name only in its next run.

**Which tests run** is decided by the job **Plan**, with the table in `.github/scripts/emulator-tests.py`: which file belongs to
what, and which test depends on what.
- **On `try/` and in a pull request** a test is left out only if an earlier run has passed it with exactly the same
  input, and no later one was red with it: its own code, the code that starts and judges all tests, what it uses of `tests/emu.py`, and every file that it depends on. The report then says "not tested, unchanged since run NUMBER",
  with a link. Four tests run after every change of the image, and after every change of what chooses and starts the tests
  (`runner` in the table).
- **In a pull request** only the tests in `CORE` and `ARM_ONLY` run on the emulated ARM board, those that the twin cannot do. The twin runs the others.
- **`[all tests]`** in the text of the commit runs all of them. So does "Run workflow" by hand.
- **On `main`** every test must have passed with exactly this image. If a run on `try/` or of a pull request has done
  that, its result counts, with a link. Only documents and other tests may have changed since.
- **The page** is tested in three browsers, but only if it, its tests or the browsers have changed. The run says since when they are
  the same, see `.github/scripts/pages.py`.
- **A release** has an image of its own, with its version in it. Every test that this can matter for runs again (`by_version()` in the table). A result of an
  earlier run counts for the others, but only with a proof, see below.

**A red test shows at once,** long before the report: as the status `red/TEST` on the commit, with the reason
(`.github/scripts/status.py`). The page's tests are called `red/page-BROWSER-TEST`, those of the twin `red/twin/TEST`. If a later run of the same commit passes it, the
status turns green and says so. What was red the last time on the branch runs first, then tests with other code than on `main`, then
the longest.

**A long test has parts,** which run side by side on different computers, for example `red/way_back.2`. In `tests.py` it goes through its cases with
`s.cases(...)` or `s.case(...)`, and the third number in `TESTS` says how many parts there are. Each part takes its share of the cases. The report counts the
test only if every part has passed and each case was tried exactly once, and says so: a part or a case that is missing makes it red.

**A new test** needs one line in the table `TESTS`: how many seconds it takes, and what it depends on besides the base system, in the
words of `KINDS` just above. Without a line it still runs, after every change of anything, and **Plan** shows a warning. A new
file that fits no line of `KINDS` counts for every test.

**How they run:** on GitHub's ARM computers, six emulators on each, every test by itself. One job sets up a NAS with a mirror and an account, and
puts it aside while it runs (**Prepared NAS**). The tests that only need such a NAS go on from there, on every computer, which takes a second instead of
two minutes. Those that make their own begin before that, see `FROM_SCRATCH`. The longest test of a computer gets its processor first, if it takes at least ten
minutes (`LONG`): the whole run waits for it.

**How long it takes,** when every test runs and the kernels are there already, measured on 26 December 2026 in run 51878206646 with 36 computers
for the emulator: the first tests began 2.5 minutes after the push, the first red one was on the commit after 6 minutes, half of the computers were
done after 18 minutes and all but two after 30. The last one took 42 minutes, because of `many_files`: 39 minutes alone for its first part, with 120,000 files.
A new kernel comes first and takes 9 minutes. The free account has 40 computers at the same time for everything, so two such runs at once wait for each other.

**The clock of the emulated NAS runs faster while it only waits** (`tests/clock.c`): when its processor has nothing to do, a second of the NAS
takes a fifth of a second here, in tests that only wait a twentieth. While it computes, and while a disk is slow on purpose, both clocks go alike. The NAS sees its
full 15 minutes, and every time limit in the tests is measured on the clock of the NAS, so it is as strict as before.

**What is not built twice:** finished packages, both kernels, the web programs, and the images of the older versions, if an earlier run
on any branch has made them (`shared.sh`). Each has a key of everything that it is made from and with: files,
settings, the container and the exact version of every compiler in it. A new input belongs into that key. What is not in it: `image.yml`
and `lib.sh`. If a branch changes there how something is built, everybody else gets its result too, for up to 14 days. So such a change
also needs a change in a script that is in the key.

| What | Key | Built again after a change of |
|---|---|---|
| packages and their compiler | `buildroot.sh keys` | `rootfs/`, but not of what is only added to them: `overlay`, `users.txt`, `post-build.sh` |
| `feather-tools/src` | a list of checksums in `rootfs/build.sh` | itself, 2 s |
| the kernels | `kernels.sh key` | `kernel/`, the kernel's version. `ccache` then has the files that are still the same |
| web programs | `web.sh key` | `web/`, but not of `web/tests` |
| a part, for the tests | `parts.sh key NAME` | its folder in `parts/` |
| the compiler of the part `torrents` | `parts.sh compiler torrents` | its settings, the version of Buildroot |
| older versions | `older.sh keys` | patches of the emulator's kernel, the last release |

**A release uses them too.** What guards it is `scripts/release-sign.sh`: it builds the image and each part once more on the owner's PC, from the sources alone, and
signs nothing that is not the same byte for byte. A finished package that is not what its sources give would be found there.

**When an earlier test counts for a release:** its run had the same tests and the same files, and the job **Same as tested before** proves that it had the
same image but for the version. That job builds the commit of the release with the version of that run. This has to give the image for the NAS and
the one for the emulator of that run, byte for byte. Then it builds with the version of the release: in the whole system only
`etc/feather-release` may be different, and the report compares this second image with the one that is offered. If any of this fails, every test runs.

**The way from older versions** is tested with two of them, see `.github/scripts/older.sh`:
- **2026.12.24.4**, the oldest one that is still on a NAS, built from its commit.
- **the version before**: the last published release. GitHub is asked for it, so nothing has to be changed for a new
  release. Its own file is taken, its signature is checked, and its system gets the emulator's kernel. As long as nothing is
  published, it is 2026.12.24.7, which was made by hand. Versions that were never published are not looked for.

The page of every run has a short summary: ✅ passed, ❌ failed, ⚠️ **not tested**, with the reason.
Only the emulator is tested here. What needs the real NAS is not covered by a green run.

**The boot tests** run in **CI** with an imitation of U-Boot, which follows the text of our settings but cannot say whether the real U-Boot
understands it. **Real start program** runs the same tests with the real one, in about two hours. QNAP does not allow others to hand it on, so
the run loads QNAP's own recovery CD for this model from QNAP and keeps nothing of it. Start it before a release that changes `boot/`: Actions,
**Real start program**, "Run workflow". With the backup of your own NAS the tests also run on your PC, see [boot/README.md](../boot/README.md#tests).

**What is tested is what is shipped:** the emulator gets the same system file as the NAS, plus a throwaway SSH key
and a kernel for the emulated machine. Which patch series are in the kernel is `KERNEL_SERIES` in
`.github/build.env`; `build-info.txt` lists every patch.

## Parts
What a NAS loads by itself when somebody switches it on is a file of its own beside the image, a **part**. Each has a folder in `parts/`:

| Part | For | Made from |
|---|---|---|
| `torrents` | [Downloads](guide.md#downloads-and-the-vpn) | Transmission, with a Buildroot of its own |
| `tailscale` | [reaching the NAS from anywhere](guide.md#from-anywhere-with-tailscale) | Tailscale, with the compiler of Go |

**The list of them is the folder:** whatever has a folder there with a file `kind` in it is built, tested, compared, signed and published, in every workflow and script, without another list.
That file says the name and a number, for example `torrents-1`. The number goes up when a part no longer fits older systems. A new part also needs: `build.sh` and `pack.sh` in its folder, its lines in
`.github/scripts/parts.sh`, its largest size in `rootfs/overlay/usr/lib/feather/part`, and a kind in `.github/scripts/emulator-tests.py`.

- A test that needs one gets it as `TORRENTS_IMAGE` or `TAILSCALE_IMAGE`, see [tests/README.md](../tests/README.md). Only these tests wait for the parts.
- A part has the version of its release, and a NAS takes none that is older than its system. **So every release needs all of them,** also if nothing in them has changed: neither the draft nor
  `release-sign.sh` goes on without one.
- **Older releases keep theirs.** Which parts a release has, `release-sign.sh` reads from its tag, not from the folder of today. Up to v1.1.0 it is only `torrents`.

## Names and versions
- **The name** is what people see: `v1.0.0`, `v1.0.1`, `v1.1.0-beta.1`, `v1.1.0`. It is the tag, and it only goes up. A beta
  comes before the version whose name it has. Other endings, such as `-rc.1`, are refused.
- **The version** is what a NAS compares: `2026.12.24.1432`, the moment the tag was made (UTC). So every release is
  newer than the one before, and newer than the images `2026.12.24.x` that were made by hand. The name plays no part in it.
  A tag made between 0:00 and 1:00 UTC is refused, because its number could be lower than one that was made by hand on the same day.
- **A beta is an ordinary release for GitHub**, never a "pre-release". The NAS asks for `releases/latest`, and GitHub leaves
  pre-releases out there. So a beta goes to every NAS, also to those that people
  rely on. And once `v1.1.0-beta.1` is published, no `v1.0.2` can follow: an urgent correction would have to be `v1.1.0-beta.2`. Think
  twice before you publish one.

Both are in the signed header of the update, so nobody can give an old image a new name. `scripts/release-version.sh`
turns a tag into both, on GitHub and on the PC.

## Open before the next release
**Release** stops at once as long as a box here is empty. Tick it on `main`, with a word about where it was seen.

- [x] The new settings for the start program (marker `keep`) go to no NAS before the correction in `rootfs/overlay/usr/lib/feather/disks` is
  in: many starts that nobody confirms must not make the older half of a mirror the one that is used. It also has to say so if a half that
  was already used alone starts alone again. Seen in the emulator: `twenty_starts`.
- [x] `adopt` in the same file also finds the second area of disks that were set up as Separate. Seen in the emulator: `separate_again`. If there
  are two different data areas, for example of a disk from an earlier featherNAS, the page still takes the first one. It erases nothing, and
  [the guide](install.md#begin-with-nothing) says to take such a disk out. To choose one of them is on the [roadmap](roadmap.md#after-10).
- [x] `test_uboot.py`, `test_image.py` and `test_qts.py` have run with the real files, see [boot/README.md](../boot/README.md#tests), on the
  commit that gets the tag or with the same `boot/`: the workflow **Real start program**. The imitation cannot say whether the real U-Boot
  understands the settings. Seen on 26 December 2026 in run 51872288004: all three green. Since then `boot/` is the same but for
  `test_image.py`, whose parts can now run at the same time.

## Make a release
1. In [CHANGELOG.md](../CHANGELOG.md), the part at the top must have the name of the release: `## v1.0.0`, not "Next". Without it, **Release** stops
   at once. A new "Next" begins with the next change.
2. Every box under [Open before the next release](#open-before-the-next-release) must be ticked, and `main` must be green in **CI** and
   **Image**, with that commit. Neither runs for a commit that only changes documents, such as a tick or the name in the changelog. Then the
   newest commit before it that has runs counts, and **Documents** must be green on the last one.
3. Tag it on the owner's PC. The first line of the text is what the NAS shows as news, at most 130 plain letters:

       git tag -a v1.0.0 -m "The first version for everybody"
       git push origin v1.0.0

4. Wait for the run **Release**. It ends with a draft: image, its [parts](#parts), sources, checksums, test report. Nothing is
   signed or visible yet.
5. In Git Bash, with the key at hand:

       scripts/release-sign.sh v1.0.0 /e/feathernas-signing.key

   This builds the same release again on the PC (WSL `nas-build`, about an hour and a half), and goes on only if the image and
   each part are equal byte for byte. Then it signs them, shows what it is about to publish, and asks. It also stops if the draft has a file that does not
   belong there, because its signature would count for that too. If it stops in between, for example because the
   internet is gone, give the same command again: nothing is visible before the last step. That builds as long again, unless you have built
   before with `scripts/release-build.sh` and give the image as a third argument. The parts have to lie beside it, as that script leaves them.
6. Look at it like a NAS: Settings, Updates, Look for updates must offer it. Then do step 3 of the [installation](install.md#a-published-release)
   on a PC, down to the three checks.

If **Release** fails, there is usually no draft. If there is one all the same, it is incomplete: delete it, `gh release delete v1.0.0 -R Andre-cmd-rgb/feathernas`. Never sign it.
Fix the fault on `main`, delete the tag and set it again:

    git push --delete origin v1.0.0
    git tag -d v1.0.0

To try everything without a draft: Actions, **Release**, "Run workflow". What comes after it, the draft and the signing, **CI** tries each time with a made-up
release, a made-up GitHub and a key that it throws away: with both parts, with one and with none, and with drafts in which somebody has damaged, exchanged or added something
(`.github/scripts/rehearse-release.sh`, a minute, as root). After a change of these scripts, run it before you push.

## Take a release back
There is a bad fault in a version that is published already:

1. In Git Bash: `gh release edit v1.0.1 -R Andre-cmd-rgb/feathernas --draft`. Then the release before should be the latest one again. Look
   whether it is: `gh release view -R Andre-cmd-rgb/feathernas --json tagName`. Nobody has done this yet.
2. **No NAS goes back by itself.** One that has not installed it is no longer offered it after the next look, at most a day later. If somebody
   presses Install before that, the NAS gets the release before, or none: it says why it takes nothing, and keeps its version. One that has
   installed the bad one keeps it. Its owner can go back in the Settings.
3. The correction is a new release with a higher name. Leave the tag where it is, and never use a name twice. **Do not run `release-sign.sh` for the
   old name again:** the release is a draft now, and that would publish it once more.

If it was the only release, every NAS says that it could not look for updates, and after two weeks it warns. It means nothing else.

## The signing key
The NAS only accepts updates signed with a key it knows. The public halves are in `rootfs/update.pub`, one per line,
built into every image. **The private halves never go to GitHub, not even as a secret.** Otherwise a stolen GitHub
account could put its own system on every NAS. Like this, a thief can hold updates back, but not make one.

- The **first** key signs every release. Keep it on a USB stick or in a password manager, not in the project folder.
- The **second** is the spare. Never use it, and keep it somewhere else, offline.
- **First key lost or stolen:** make a new pair (`bash rootfs/sign.sh --new-key FILE`), put its public half in
  place of the old one, and sign that release with the spare. NASes that install it no longer trust the old key.
- **Both lost:** no NAS takes updates from us any more; each needs a new installation by hand.

The script only signs tags that were made on this PC, so a tag from a stolen account is refused.

## What a release contains
| File | For |
|---|---|
| `feathernas.img` | the update: 512 bytes signed header, then the image |
| `feathernas-<name>.uimg` | the same system without the header, for a first [installation](install.md) |
| `feathernas-torrents.part` | the program for Downloads (Transmission), signed like the update. Only a NAS where somebody switches Downloads on loads it |
| `feathernas-tailscale.part` | the program for Tailscale, in the same way. Only releases after v1.1.0 have it |
| `feathernas-torrents-<name>.tar.xz`, `feathernas-tailscale-<name>.tar.xz` | the same two without the header |
| `feathernas-torrents-<name>-sources.tar`, `feathernas-tailscale-<name>-sources.tar` | source and licences of everything in them |
| `feathernas-<name>-sources.tar` | source and licences of everything in it: Linux, Buildroot packages, Rust crates, this repository |
| `report.md` | emulator test results |
| `SHA256SUMS`, `SHA256SUMS.sig`, `update.pub.pem` | checking by hand |
| `build-info.txt`, `packages.json`, `sizes.txt` | versions of everything inside and of the build tools |

**Only a release may be handed on to others.** It has the source of everything beside it, as the GPL asks. The images under **Artifacts** of ordinary runs do not: they
are for tests, and GitHub deletes them after 14 days at most.

The NAS asks one fixed address once a day:
`https://github.com/Andre-cmd-rgb/feathernas/releases/latest/download/feathernas.img`. This only works while the
repository is public. The web page has no button to upload an update; without GitHub, only
`/usr/lib/feather/update install FILE` over SSH is left.

**The [parts](#parts)** lie beside it, for example under `.../latest/download/feathernas-torrents.part`. Only a NAS where somebody has switched them on asks for them.

By hand, in the folder with the files (compare `update.pub.pem` with `rootfs/update.pub` first):

    openssl pkeyutl -verify -pubin -inkey update.pub.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
    sha256sum -c --ignore-missing SHA256SUMS

## New versions from others
**Upstream** checks signatures with the public keys in `.github/keys/` (Linux: Greg Kroah-Hartman or Sasha Levin,
and kernel.org's list; Buildroot: Arnout Vandecappelle; wsdd2: Debian). ksmbd-tools and Monocypher are not signed by
their makers: there only the published checksum is compared. Tailscale comes as a module of Go: its checksum and those of all modules that it needs are compared with Go's public list
(`sum.golang.org`), which cannot be changed afterwards without somebody noticing. Only its versions with an even second number count, such as 1.106, the others are trials. Go itself comes with the
checksums of go.dev, and stays in its series, such as 1.27, as long as that gets corrections and Tailscale needs no later one. **Upstream** also checks every week that the checksums we
already use are the official ones. It never merges and never releases. If somebody else commits to its branch
`upstream/update`, it leaves it alone.

The actions and the Rust crates get pull requests from Dependabot, monthly.

**Not covered:**
- a new module in the part for Tailscale: then its sources cannot be put together, until somebody has looked at its licence and put it into
  [the list](../parts/tailscale/README.md)
- the part for downloads: Transmission (`parts/torrents/package/transmission-feather`) and the certificates (`CACERT` in
  `parts/torrents/build.sh`). Its curl and mbedTLS come with Buildroot. Transmission speaks with strangers, so look at
  [its releases](https://github.com/transmission/transmission/releases) before each release
- a new kernel series after 6.18 or a new Buildroot series. The run reminds you
- the browsers: the container in `image.yml` with `.github/browsers.txt`, always the same version in all, and
  Chrome in `.github/tools.env`, where the emulator for single programs is too
- the Debian build container, named in `ci.yml`, `image.yml`, `twin.yml` and `upstream.yml`, the same in all
- fixes for ksmbd that never reach 6.18. Once a month, look through `fs/smb/server` in mainline Linux

## Settings on GitHub
Once, by the owner. Settings of the repository unless something else is named.

| Where | What | Why |
|---|---|---|
| Your account, Password and authentication | passkey or two-factor login | the account can publish |
| Rules, Rulesets, new branch ruleset for `main` | block force pushes and deletions | nobody rewrites what was released |
| Rules, Rulesets, new tag ruleset for `v*` | block updates and deletions, with yourself on the bypass list | a version stays what it was |
| Actions, General, fork pull request workflows | approval for **all external contributors** | nobody else's code runs before you saw it |
| Actions, General, Workflow permissions | **read**, and tick "Allow GitHub Actions to create and approve pull requests" | needed by **Upstream**. Without it, its run ends red with a link to open the pull request by hand |
| Advanced Security | private vulnerability reporting, Dependabot alerts | holes reach you first, and not the public |

There are no secrets to set. Everybody can read the logs and artifacts of a public repository.

## Rules for changes here
- Actions only by full commit, downloads only with a checksum (`.github/tools.env`, `rootfs/versions.sh`).
  **CI** refuses an action that is not pinned.
- `permissions` stay empty at the top of each file. Values from outside go into a script through `env`.
- A part that is missing says "not tested". It never just passes.
- No secrets. If something seems to need one, it belongs on the owner's PC.
