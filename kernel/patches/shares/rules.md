# Rules for single folders

Patches 15 to 17. In a share, a folder can have rules of its own: who may change it, who may open it, who does not see into
it. They hold for everything below, up to the next folder with rules.

## How it works

All shared files belong to one account, `feather-files`, also for ksmbd (`force user`). A folder with rules belongs to
`root` instead, and has an access list (POSIX ACL) with a number for each person:

```sh
chown root:root Private
setfacl --set u::rwx,g::---,g:1500000001:rwx,g:1600000002:r-x,g:feather-owner:rwx,m::rwx,o::--- Private
```

The number is a group of Linux. ksmbd gives every request the groups of its user, also with `force user`. So:

| Level | Who takes care of it |
|---|---|
| no access | the file system of Linux. Nobody can walk through a folder that they may not search, on no way that uses a path. This works without any patch |
| can open | patch 15. The files below belong to `feather-files`, who may do everything, so the file system would allow it. ksmbd looks for the nearest folder with rules before anything is opened for writing, made, renamed, linked or removed |
| can change | the same |

- **Nothing is stored in the files.** New rules are one write on the disk, whatever the size of the folder, and a power cut
  leaves the old or the new ones. What is moved has the rules of its new place.
- **Closed above is closed below**, whatever the folders below say.
- **It can be more than the share allows.** So every share with `force user` is connected as if one could write, and what `write list`
  says is used as the last answer when no folder with rules is on the way. `ksmbd_rules_allow()` in `rules.c` decides it for each file.
- **In doubt, closed.** A list that is damaged or missing lets nobody in. An older kernel, or lost settings: nobody has a
  number that fits, so nobody gets in until the page sets the rules again.

## Good to know

- **Open files** are looked at again when they are used, at most once per second, and closed if the rules do not allow them any
  more (patch 16). So somebody can go on for about one second.
- **What Windows already has is out of reach.** A PC may still show a file from its own memory.
- **The Security tab** does nothing (patch 17). Nobody can change rules from a PC. Windows shows the old ones again.
- **The name** of a closed folder, its date and its attributes are visible in the folder above.
- **To rename, move or delete** a folder with rules, one must be able to change it and the folder that it is in. If somebody deletes it
  and makes a new one with the same name, the new one has no rules.
- **The recycle bin** copies owner and list, so deleted files stay closed. If somebody is shut out later, `feather-ctl` closes the places in
  the bin that have the name of the folder, too, also those with a number. It never opens anything there: `Docs (2)` in the bin may
  belong to `Docs` or to a folder that is really called `Docs (2)`. So it can happen that people get at a deleted file only through
  the page, which can look into everything. If a folder was renamed after something was deleted from it, its old place in the
  bin keeps the old rules until it is emptied, after 30 days at the latest.
- **A second name** (hard link) that a file had before the folder was closed still leads to the file. Nobody can make one for a
  file that they may not change.
- **A lock:** who may open a file can also lock a part of it, then others cannot write there until it is closed. Windows does the same.
- **Guests** have no number, so folders with rules are closed for them.
- **A share inside a folder with rules** has these rules, too.

## Tests

`TESTS="rules rules-stress"` in [tests/README.md](tests/README.md).
