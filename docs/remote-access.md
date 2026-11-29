# Remote access to the development Xbox

An Ethernet-connected softmodded Xbox can expose remote services through its dashboard or kernel. The installed services determine what a development tool can do.

## Dashboard FTP

FTP can transfer test files and retrieve logs while the dashboard runs. Some dashboards extend FTP with commands to launch an executable or restart the console.

UnleashX documents `SITE EXEC` and reboot commands. On the development console (FTP `SYST` reports Avalaunch 0.47.5), `SITE EXEC E:\path\default.xbe` launches the XBE and replies `200 EXEC command succeeded.` The bare `EXEC` listed by `HELP` replies 502. `host/xbox_deploy.py --launch` uses `SITE EXEC`. Launching a game can stop the dashboard and its FTP service. A successful FTP upload does not establish that the uploaded code ran.

## Debug services

Xbox Debug Monitor provides remote debugging and launch commands under a compatible debug environment. Its availability is separate from ordinary dashboard FTP. Check the installed kernel and service before relying on XBDM.

The initial project setup found an UnleashX FTP greeting on the user-specified Xbox. The checked HTTP, SSH, and XBDM ports refused connections. No authenticated access or Xbox-side modification is part of that observation. Addresses and raw greetings belong in ignored local records.

## Input and screen capture

FTP is not a controller-input protocol or a video feed. Do not claim interactive control without verifying an installed input service and a way to observe its effects.

Screen capture may require a supported dashboard API, a debug setup, or external video capture. A capture card observes video but does not provide input by itself. Kernel debugging may require a separate serial channel.

Since 2026-11-29 the development Xbox has both:
- **Input:** an emulated wired controller in port 2, driven over SSH.
- **Video:** a capture device whose window can be screenshotted over SSH.

Both were verified on the real console's dashboard. Neither depends on the Xbox's own network, so both should keep working if a test program takes over its network adapter. Setup, commands and limits are in `local/xbox-control/XBOX-CONTROL.md`, which is git-ignored because it names LAN hosts.

## Development sequence

1. Identify the named target through a read-only service greeting.
2. Obtain FTP credentials through the secure credential prompt.
3. Inspect supported commands and non-sensitive software versions.
4. Choose a separate test directory and an independent observation method.
5. After authorization for deployment, upload and read back the test artifact.
6. After authorization for execution, launch the artifact and verify its real completion signal.

Keep the original dashboard and softmod intact during early experiments. Remote access can disappear if the tested program takes control of the network adapter.

## References

- [UnleashX FTP command reference](https://consolemods.org/wiki/Xbox%3AUnleashX#FTP_Server)
- [Xbox Debug Monitor protocol](https://xboxdevwiki.net/Xbox_Debug_Monitor)
- [Xbox network architecture](https://xboxdevwiki.net/Network)
