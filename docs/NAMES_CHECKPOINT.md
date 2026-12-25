# ratvisor#10 Part B — Spec-First Checkpoint (Gate 35)

This checkpoint records the specs, contracts, `(decide)` choices, planned mutants, and README/docs sentences
before writing the proofs and updating demos/transcripts (Gate 36).

## `(decide)` choices
- **Item 5 (mandatory machine name):** `vm create NAME MIB VCPUS [DISKMIB]` (arity 3..4). No unnamed machine
  can exist; `vm create 512 1` is refused with the usage line.
- **Item 11 (mandatory volume name on create/clone):** `stor create NAME MIB` and `stor clone VOL NEW` pick
  the lowest free volume slot (`unused`) and require a valid non-numeric name; digit-first words in `NAME`/`NEW`
  are refused.

## Specs & contracts (typechecked with Rattle `interface` + `bodies` + `contracts`)
- `crates/rv_volumes/src/lib.rt`:
  - Fixed header comment at line 10 (record sector words 2–3 hold the name).
  - Added `pub enum Creation { Created, BadName, NameTaken, NumberTaken, NoSource, BadSize, NotReady, DriveFailed }`.
  - Updated `check_name`, `create`, `clone` to return `Creation` with an `ensures` clause per refusal reason.
- `crates/rv_area/specs/Lib.antt` & `crates/rv_area/src/lib.rt`:
  - Re-exported `NameUsed`; updated `make_named` and `copy_named` to return `Creation` with an `ensures` clause
    per refusal reason (`bad_name`, `name_taken`, `number_taken`, `no_source`, `bad_size`, `not_ready`, `failed`).
  - Kept `make` / `copy` returning `Outcome` for compatibility.
- `crates/rv_shell/specs/Lib.antt` & `crates/rv_shell/src/lib.rt`:
  - Added `name_lo`/`name_hi` to `Vms` and invariant `Named` (kept outside `Good`, added to `Fine`).
  - Reused Part A's `rv_volumes::is_valid_name` and `rv_volumes::specs.valid_name` (no second validator).
  - Added single word classifier `word_kind` / `classify_word`, packing `word_name` / `pack_name`,
    `new_name_status` / `parse_new_name`, and resolvers `resolve_vm_spec` / `resolve_vm` and
    `resolve_vol_spec` / `resolve_vol` (with `VOL_FAILED = 131` distinct from `VOL_NO_NAME = 128`).
  - Restated `Commanded`, `OnlyWay`, `Does`, `Probed`, `Shows`, `Creates`, `CreatesDisk`, `Clones`,
    `VolumeCommands`, `console_cmd` over resolved targets and new arities; added `delete_frees_name`,
    `names_kept` (`MutatesNames`), `refused_state`, and `refusal_keeps_volumes`.
  - Updated single command table (`cmd_min_args`, `cmd_max_args`, `cmd_args`, `cmd_alt_args`, `HELP_COL = 34`,
    and spec copies `cmd_min_of`, `cmd_max_of`).

## Planned Mutants (Items 25 & 27 — all expected KILLED by open goal / failed proof)

### Item 25 (`rv_shell` — 15 mutants)
1. `name-not-stored`: `create` leaves `vms.name_lo[slot] = 0; vms.name_hi[slot] = 0;` -> killed by `Made`/`Named`.
2. `name-duplicate-vm`: `vm create` skips duplicate VM name check -> killed by `Named`/`Creates`.
3. `name-malformed-upper`: `parse_new_name` accepts uppercase letter -> killed by `parse_new_name`/`Named`.
4. `name-malformed-long`: `pack_name` truncates >15-byte words instead of rejecting -> killed by `pack_name`.
5. `name-malformed-digit`: `parse_new_name` treats digit-first word as `NAME_OK` -> killed by `parse_new_name`.
6. `name-resolve-vm-next`: `resolve_vm` returns `(k + 1) % 64` for a name match -> killed by `resolve_vm`.
7. `name-word-as-zero`: `resolve_vm` returns `0` for any `WORD_NAME` -> killed by `resolve_vm`.
8. `name-not-cleared-delete`: `remove` omits clearing `vms.name_lo[number]` / `vms.name_hi[number]` -> killed by `Removed`/`Named`.
9. `name-clone-keeps-source`: `clone_vm` passes source VM's `(name_lo, name_hi)` to `add` -> killed by `Cloned`/`Named`.
10. `name-clone-vol-nameless`: `clone_vm` passes `(0, 0)` to `copy_named` -> killed by `Cloned`.
11. `name-root-vol-wrong`: `create_with_root` passes `(lo ^ 1, hi)` to `make_named` -> killed by `Rooted`.
12. `name-root-reuses-existing`: `create_with_root` attaches `existing` volume instead of refusing -> killed by `Rooted`/`CreatesDisk`.
13. `name-number-as-new-vol`: `stor create` accepts `NAME_IS_NUM` and creates with numeric word -> killed by `VolumeCommands`.
14. `name-lookup-fail-as-missing`: `resolve_vol` returns `VOL_NO_NAME` instead of `VOL_FAILED` when `!usable` -> killed by `resolve_vol`.
15. `name-vol-looks-in-vms`: `stor delete` resolves target via `resolve_vm` instead of `resolve_vol` -> killed by `VolumeCommands`.

### Item 27 (Part A follow-ups — 8 mutants)
16. `vol-find-name-absent` (`rv_volumes`): `find_name` returns `Done` (`*vol = 0`) when no volume matches -> killed by `find_name`.
17. `vol-find-name-half` (`rv_volumes`): `find_name` checks `words[2] == lo` without `words[3] == hi` -> killed by `find_name`.
18. `vol-find-name-skips-zero` (`rv_volumes`): `find_name` starts scan at `i = 1` -> killed by `find_name`.
19. `area-make-named-drops-name` (`rv_area`): `make_named` passes `0, 0` to `create_volume` -> killed by `make_named`.
20. `area-make-named-no-means-name` (`rv_area`): `make_named` passes `&[]` to `area_means` -> killed by `make_named`.
21. `area-find-named-returns-zero` (`rv_area`): `find_named` returns `0` on `Outcome::Refused` -> killed by `find_named`.
22. `area-find-named-non-lowest` (`rv_area`): `find_named` returns `vol + 1` on `Outcome::Done` -> killed by `find_named`.
23. `shell-stor-create-wrong-name` (`rv_shell`): `stor create` passes `(lo ^ 1, hi)` to `make_named` -> killed by `VolumeCommands`.
