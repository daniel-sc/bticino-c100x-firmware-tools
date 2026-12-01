**New**
- **Call video:** The optional MQTT bridge can request a copy of doorbell video for a LAN receiver such as FFmpeg. MQTT carries status, not video. [#16](https://github.com/daniel-sc/bticino-c100x-firmware-tools/pull/16)
- **Multiple SSH keys:** Authorize up to 16 keys in normal and recovery firmware. No need to share a private key between computers. [#13](https://github.com/daniel-sc/bticino-c100x-firmware-tools/pull/13) · [Issue #3](https://github.com/daniel-sc/bticino-c100x-firmware-tools/issues/3)

**Fixed**
- macOS now finds intercoms behind USB hubs and starts SSH for users with many group memberships. [#15](https://github.com/daniel-sc/bticino-c100x-firmware-tools/pull/15) · [#14](https://github.com/daniel-sc/bticino-c100x-firmware-tools/pull/14)
- SSH reports host-key mismatches more clearly and cleans up its local password socket and workspace when a tunnel gets stuck. [#11](https://github.com/daniel-sc/bticino-c100x-firmware-tools/pull/11) · [#12](https://github.com/daniel-sc/bticino-c100x-firmware-tools/pull/12)

**Thanks** to @degiorgig for five PRs and for confirming Home Assistant recordings on a real C100X, and to @alessiodicomo for bringing multi-key SSH to both firmware environments.
