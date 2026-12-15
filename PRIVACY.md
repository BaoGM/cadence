# Privacy

Cadence processes media locally and has no analytics or telemetry. This statement describes Cadence's code, not Windows, graphics drivers or connected 3D applications.

## Update checks

Cadence checks public Windows releases on GitHub at startup and daily while running. Automatic checks and preview releases are enabled by default. Changing either setting requires Windows administrator rights. You can also check manually from Help.

These HTTPS requests disclose your network address and a Cadence user agent to GitHub. They do not include media, projects, paths, logs or preferences. Cadence can download updates in the background. It verifies the signed update descriptor and the package size and SHA-256 before applying an update on restart. See the user guide for shared installations and recovery.

## Support and external links

Saving a support ticket writes a report and any selected attachments to a local folder. Sending a report to GitHub requires Windows administrator rights and confirmation in an editable preview. Issues and suggestions are public. Vulnerability reports go to a private reporting channel. Review the text for sensitive information before sending. Log text is opt-in for each submission. Attached files stay on the computer.

Flow Production Tracking links are stored with clips and may be visible to anyone who receives the project. Cadence opens the link in your web browser only on request. It uses no Flow API key.

## Local data

Preferences, workspace layouts, recovery state, logs and caches are stored under `%LOCALAPPDATA%/CadenceStudio-2`. These can contain media paths, project names and error details. Recovery data references source media; it does not copy those videos. Cache cleanup and session recovery are distinct operations.

Projects contain timeline edits, drawings and references to media. Exports and recordings are saved to the location chosen by the user; capture defaults to a temporary Cadence directory. Removing the application does not automatically remove projects, recordings or preferences.

## Optional capture

Screen recording runs when requested. Depending on the selected options, it can include the cursor, mouse clicks, pressed keys, system sound and microphone audio. Check these options before recording sensitive content. No capture upload is performed by Cadence.

## Optional 3D integration

Timeline synchronisation communicates with a local Blender or Maya process using a loopback TCP connection and a session token. The endpoint description is stored locally. Connectors installed in the user's 3D application startup folders check for Cadence and exchange timeline and drawing data when the connection is enabled. Drawing transfers produce local assets used by the 3D scene.

Network shares can be accessed when the user opens media stored there. Build scripts can download development dependencies when explicitly run. Neither action is analytics.

See docs/UNINSTALL.md for connector and local-data removal. Review logs before sharing them.
