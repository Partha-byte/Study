# QB Master Handoff (`v4.14.4` / `versionCode = 61`)

- **Done:** Audited `GO` (`14/14` CI pass, `0` confirmed bugs). Shipped `v4.14.4` (`#auto-backup-enabled` default-ON calling `syncPersonalBackupToCloud`, QB combine hang fix with `dbGetImagesBatch` + `dbSaveQB` `tx.onabort` + Back-lock), M3 `#profile-modal` with official `Login with Google` + custom `profileName`, `v4.13.1` core pack, and `BLUEPRINT.md`.
- **Open Bugs:** None confirmed.
- **Pending Real-Device Smoke Tests:** (1) Large multi-QB combine speed/memory, (2) silent auto-backup timestamp update (`#auto-backup-meta`) after exam finish/background, (3) `FileProvider` PNG score card share sheet, (4) `00:xx`/daily reminder + reboot reschedule.
- **Next Step:** After real-device verification, push/release `v4.14.4` APK via Termux (`Partha-byte/Study`), revoke temporary `qb-deploy` Cloudflare token when done, and publish Google OAuth consent screen before >100 students.
