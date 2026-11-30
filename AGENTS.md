# XND (Xbox Network Disc) instructions

## Target and evidence

- Target the original Xbox, a software-only boot path, and stock 64 MB RAM.
- Read `docs/roadmap.md` and `research/source-manifest.json` before implementation.
- Keep research conclusions separate from observed hardware results. Do not report game compatibility without post-launch reads and gameplay evidence from the real console.
- Treat the current architecture as a proposal. Resolve memory, title transitions, and NIC ownership before committing to a protocol or dashboard design.
- Do not require a modchip or a RAM upgrade in the shipped loader without explicitly revisiting the software-only target with Jeff.

## Console access

- Jeff's side question about remote control is not blanket authorization to modify a console.
- A supplied address authorizes bounded service discovery and read-only inspection for this task. Confirm the greeting and target before any authenticated operation.
- Keep credentials, EEPROM data, keys, full console configurations, game images, and private LAN details out of Git.
- Use the secure credential tool when credentials are needed. Do not guess logins or reuse unrelated credentials.
- Do not overwrite dashboard or softmod files, change boot configuration, flash firmware, format a drive, reboot, shut down, or launch a test payload without authorization for the action.
- Use a separate project directory for authorized test deployments. Read back the uploaded bytes before launching them.
- For controller input and screen capture, read `local/xbox-control/XBOX-CONTROL.md`. Observe the screen after each input rather than assuming its effect.

## Implementation

- Preserve local saves and cache partitions. The first remote image backend is read-only.
- Bound requests and allocations. Validate network input at the boundary.
- Fail incomplete reads with an error. Never substitute zero-filled sectors and report success.
- Stop NIC DMA before freeing its buffers. Persisted memory does not imply persisted threads, handles, sockets, or interrupts.
- Preserve upstream copyright and license notices. Do not commit proprietary kernel binaries or SDK distributions.
- Keep the current Python tools dependency-free. Run `python3 tools/verify_sources.py` after changes to research snapshots.
