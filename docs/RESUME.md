# Resume note: work-state refinement (31 December 2026)

Branch `claude/pensive-tereshkova-4d0d12`. Last code commit `63051cd`; this note is the commit after it.
Nothing on this branch is pushed. Delete this file before opening a pull request.

## Done
- `ws space` and the Space page, the big cut, and "at least this much comes back".
- Clearing caches after a review (`ws clear`, `wsclear.py`, `ClearSheet.swift`).
- Memory on the Running page (`ws memory`, `wsmemory.py`, `MemoryCard.swift`).
- Messages at most once a day and a quiet daily measure (`SpaceCare.swift`, `SpaceCareStore.swift`).
- README, changelog and the README picture (example data only).
- Python suites: 376 tests passed. Swift: 101 passed. After a last one-line sort fix in `wsspace.py`, only
  `test_wsclear` and `test_wsspace` were run again, and passed.

## Half done
Nothing. The working tree was clean before this note.

## Not tried for real
Shutting down a simulator, clearing Docker or pnpm through their own commands, and a Notification Center message.
Clearing was tried on made-up files only.

## Waits for the owner's answer
- Install the refined version? The installed app is an older build of this branch. Not answered yet.
- Push the branch and open a pull request? Asked once, never answered. Do not push without a yes.

## Next step
On a yes to installing: run `make install` in this worktree, open the app, press Measure once and look at Space and Running.
The daily measure starts only after that first press.

## Start again after a restart
Nothing of this work needs to be running. The test copy of the app and its settings are gone.
Small optional polish: empty height in the clear result sheet, and tight spacing under the last simulator row.
