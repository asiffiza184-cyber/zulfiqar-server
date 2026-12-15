# Future personal-server planning — not implemented

The active `0.20.0-offline` Android app remains offline-only. This note deliberately records open design questions without selecting a host, database, transport, or deployment method.

## Possible future capabilities to evaluate together

- Personal server hosting on a private PC, Android phone/Termux, or a hosted VPS.
- Pairing this app with an explicitly configured personal server.
- Optional second-admin device access and controlled data synchronization.
- Remote encrypted backup and restore.
- Conflict review when two devices edit the same record.
- Server health, access logs, revocation, and offline fallback.

## Decisions still open

- Where the server will run and whether it must remain reachable outside the local Wi-Fi network.
- Whether a server may store the only copy or act only as a sync/backup target.
- Authentication and device-pairing model.
- Database provider and migration policy.
- Encryption and key-recovery responsibilities.
- Data conflict rules, backup retention, and who can connect.

No server endpoints, credentials, background network jobs, or remote database settings are active in the current app. These choices should be made before implementing an online edition.
