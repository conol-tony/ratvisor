# ratvisor#10 Part B — Spec-First Checkpoint (Gate 35, Revised)

> Planning note for the Gate 35 spec-first review only — will be deleted before Gate 36 landing.

This revised checkpoint addresses all seven findings from astra's review and all six findings (plus nits)
from fable's review of `128edb7`.

## `(decide)` choices
- **Item 5 (mandatory machine name):** `vm create NAME MIB VCPUS [DISKMIB]` (arity 3..4). No unnamed machine
  can exist; `vm create 512 1` is refused with the usage line.
- **Item 11 (mandatory volume name on create/clone):** `stor create NAME MIB` and `stor clone VOL NEW` allocate
  the lowest free volume slot (`LowestFree` via `unused`) and require a valid non-numeric name; digit-first words
  in `NAME`/`NEW` are refused.

## Key contract revisions since `128edb7`
- **Forwarding preservation & resolved target (`rv_net`, `rv_shell`):**
  - `rv_net::forward` ensures `result ≡ false → ways.new ≡ ways.old`.
  - `obey` strengthens `refused_state` to require `shell.new.ways ≡ shell.old.ways` AND unconditional
    `(disk_of disks.new.volumes).now ≡ (disk_of disks.old.volumes).now`.
  - `obey` adds `forward_target`: any newly added non-zero forwarding entry implies exact `net forward`
    with 3 args and a successfully resolved, present target VM (`vm_second < 64` and `state != 0`), preventing
    sentinels such as `VM_NO_NAME` (`0xffff_fffc % 64 = 60`) from becoming forwards.
- **`vm delete` storage & other-VM preservation (`rv_shell`):**
  - `say_left` preserves `Unwritten`, `same`, `UnchangedOrFailed`, `failed_mono`, and `Holds`.
  - `obey` adds `delete_keeps`: on `vm delete VM`, storage is `Unwritten`, unchanged whenever usable, every
    held volume stays `Holds`, and every other machine keeps its disk attachment and name.
- **Composing refusal & drive-failure contracts (`rv_area`, `rv_shell`):**
  - Added `UnchangedOrFailed` in `rv_area`: `(disk_of new).now ≡ (disk_of old).now ⊎ (new.usable ≡ false × (disk_of old).failed < (disk_of new).failed)`.
    Setting `usable = false` alone cannot excuse a mutated image; only an actual drive failure (`failed` strictly
    increasing from `Broke`/`Lost`) can.
  - Added `failed_mono` (`old.failed ≤ new.failed`) and `UnchangedOrFailed` / exact `failed` / `refused` clauses
    across `rv_area` (`open`, `make_area`, `make_named`, `copy_named`, `remove`, `size_of`, `name_of`, `find_named`,
    `fetch`, `store`, `attach`, `erase`, `unused`, `renew`) and `rv_shell` (`resolve_vol`, `volumes_ready`,
    `cloud_image`, `start_vm`, `list_volumes`, `show_sector`, `write_sector`, `say_left`, `volume_command`,
    `clone_vm`, `create_with_root`, `obey`).
  - `tell_outcome` and `tell_creation` now have full bijections (`from_done`, `refused_is`, `failed_is`, etc.);
    `Creation::NotReady` prints `"the volumes are not ready: see stor format\r\n"` and returns `NOT_SO`.
  - `create_with_root` returns `NOT_SO` (not `FAILED`) on root-volume name conflict (`NameUsed`) and volume-slot
    exhaustion (`AllUsedBelow 128`), matching `clone_vm`, and `Creates` records both reasons under `told ≡ 1`.
  - `create_with_root` splits its root-name collision hint onto three short lines (`<= 58` bytes even for 15-byte
    names).
  - `rv_volumes::create` checks `vol >= VOLUMES` before `check_name` so out-of-range numbers do not read the drive;
    `stor create` and `stor clone` check `>= VOLUMES` immediately after `unused`.
- **Lowest-free volume allocation (`rv_volumes`, `rv_area`, `rv_shell`):**
  - Added `AllUsedBelow` and `LowestFree` in `rv_volumes/specs/Lib.antt` (re-exported in `rv_area` and `rv_shell`).
  - `rv_area::size_of` adds `missing` (`NO_VOLUME` while usable → `there == false`); `rv_area::unused` proves
    `LowestFree` on `< 128`, `AllUsedBelow 128` on `128` while usable, and `UnchangedOrFailed` on drive failure.
  - Propagated `LowestFree` into `VolumeCreated`, `VolumeClonedAny`, `Rooted`, and `Cloned`.
- **Target-binding contracts for `stor attach`, `stor detach`, `stor write`, `stor read` (`rv_shell`):**
  - Added `VolumeAttached`, `VolumeDetached`, `VolumeWritten`, `VolumeRead` to `VolumeCommands` (and dedicated
    `ensures` on `volume_command`), tying each operation to its resolved `vol_at` / `vm_at` / `vm_after` target.
- **Docs & existing mutants:**
  - Updated stale syntax in `README.md` (quick-start, clone prose, record sector table, typed-line summary) and
    `crates/rv_volumes/specs/Lib.antt:363-365`.
  - Re-pointed `vol-clone-record-first`, `vol-clone-copies-source-name`, `vol-duplicate-name-accepted`, and
    `vol-malformed-name-accepted` in `tools/mutants.sh` to the new `Creation` API.

## Revised Planned Mutants (Items 25, 27 + reviewer findings — all expected KILLED by open goal / failed proof)

### Item 25 + reviewer controls (`rv_shell` — 23 mutants)
1. `name-not-stored`: `create` leaves `vms.name_lo[slot] = 0; vms.name_hi[slot] = 0;` → killed by `Made`/`Named`.
2. `name-duplicate-vm`: `create` skips `find_vm(vms, lo, hi) < MAX_VMS` check → killed by `Named`/`Creates`.
3. `name-malformed-upper`: `parse_new_name` accepts uppercase letter (`b >= 65 && b <= 90`) → killed by `parse_new_name`.
4. `name-malformed-long`: `pack_name` truncates `> 15`-byte words instead of rejecting → killed by `pack_name`.
5. `name-malformed-digit`: `parse_new_name` accepts `WORD_NUM` by returning `NAME_OK` with a valid name `(97, 0)` → killed by `parse_new_name` / `VolumeCommands`.
6. `name-classify-boundary`: `classify_word` treats `'`' (96) or `'{'` (123) as `WORD_NAME` → killed by `classify_word`.
7. `name-find-vm-ignores-hi`: `find_vm` matches `vms.name_lo[i] == lo` without checking `vms.name_hi[i] == hi` → killed by `find_vm`.
8. `name-resolve-vm-next`: `resolve_vm` returns `(k + 1) % 64` for a name match → killed by `resolve_vm`.
9. `name-word-as-zero`: `resolve_vm` returns `0` for any `WORD_NAME` → killed by `resolve_vm`.
10. `name-not-cleared-delete`: `remove` omits clearing `vms.name_lo[number]` / `vms.name_hi[number]` → killed by `Removed`/`Named`.
11. `name-clone-wrong-vm-name`: `clone_vm` passes a different valid unused name `(if lo % 256 == 97 { 98 } else { 97 }, 0)` to `add` (so `add` can succeed while violating the typed name) → killed by `Cloned`.
12. `name-clone-vol-nameless`: `clone_vm` passes `(0, 0)` to `copy_named` → killed by `Cloned`.
13. `name-clone-swap-args`: `obey` `CMD_VM_CLONE` swaps `start2..end2` and `start3..end3` → killed by `Clones`.
14. `name-root-vol-wrong`: `create_with_root` passes a different valid name `(if lo % 256 == 97 { 98 } else { 97 }, 0)` to `make_named` → killed by `Rooted`.
15. `name-root-reuses-existing`: `create_with_root` attaches `existing` volume instead of refusing → killed by `Rooted`/`CreatesDisk`.
16. `name-lookup-fail-as-missing`: `resolve_vol` returns `VOL_NO_NAME` instead of `VOL_FAILED` when `!usable` → killed by `resolve_vol`.
17. `name-vol-looks-in-vms`: `stor delete` resolves target via `resolve_vm` instead of `resolve_vol` → killed by `VolumeCommands`.
18. `name-forward-sentinel`: `CMD_NET_FORWARD` omits `target >= 64` check and indexes `(target % 64)` so `VM_NO_NAME` forwards to slot 60 → killed by `forward_target`/`refused_state`.
19. `name-delete-erases-vol`: `CMD_VM_DELETE` calls `erase(disks, hw, had - 1)` on the retained root volume → killed by `delete_keeps`.
20. `name-attach-wrong-vol`: `CMD_STOR_ATTACH` passes `(vol + 1) % 128` to `give_volume` → killed by `VolumeAttached`.
21. `name-attach-swap-args`: `CMD_STOR_ATTACH` swaps `start1..end1` and `start2..end2` → killed by `VolumeAttached`.
22. `name-detach-wrong-vm`: `CMD_STOR_DETACH` detaches `(vm + 1) % 64` → killed by `VolumeDetached`.
23. `name-write-wrong-vol`: `CMD_STOR_WRITE` passes `(vol + 1) % 128` to `write_sector` → killed by `VolumeWritten`.

### Item 27 + reviewer controls (Part A follow-ups — 9 mutants)
24. `vol-find-name-absent` (`rv_volumes`): `find_name` returns `Done` (`*vol = 0`) when no volume matches → killed by `find_name`.
25. `vol-find-name-half` (`rv_volumes`): `find_name` checks `words[2] == lo` without `words[3] == hi` → killed by `find_name`.
26. `vol-find-name-skips-zero` (`rv_volumes`): `find_name` starts scan at `i = 1` → killed by `find_name`.
27. `area-make-named-drops-name` (`rv_area`): `make_named` passes `0, 0` to `create_volume` → killed by `make_named`.
28. `area-make-named-no-means-name` (`rv_area`): `make_named` passes `&[]` to `area_means` → killed by `make_named`.
29. `area-find-named-returns-zero` (`rv_area`): `find_named` returns `0` on `Outcome::Refused` → killed by `find_named`.
30. `area-find-named-non-lowest` (`rv_area`): `find_named` returns `vol + 1` on `Outcome::Done` → killed by `find_named`.
31. `area-unused-skips-slot` (`rv_area`): `unused` starts scan at `vol = 1` → killed by `unused` (`LowestFree`).
32. `shell-stor-create-wrong-name` (`rv_shell`): `stor create` passes a different valid name `(if lo % 256 == 97 { 98 } else { 97 }, 0)` to `make_named` → killed by `VolumeCommands`.
