# QB Master Handoff (`v4.15.1` / `versionCode = 68`)

- **Done:** Fixed both `v4.15.0` audit contrast bugs: added `.hero-streak` class and stripped inline white-on-white styles on `#hero-streak-pill`, and changed `.v-name` from hardcoded `#0F172A` to `color: inherit;` so university names stay crisp across `Acid Brutalist` dark and `Bauhaus` red/blue cards. Built on `v4.15.0` (`versionCode = 67`, 5 structurally distinct themes + `visualViewport`-only keyboard nav restore fix).
- **Open Bugs:** None confirmed.
- **Pending Real-Device Smoke Tests:** All 5 themes in Light & Dark modes (checking `#hero-streak-pill` & `.v-name` contrast) + soft-keyboard open/dismiss on QBank search.
- **Next Step:** Push/release `v4.15.1` APK via Termux (`Partha-byte/Study`).
