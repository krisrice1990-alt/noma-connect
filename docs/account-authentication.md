# Account authentication

Advanced Christmas and NOMA iQ do not obtain their sessions through the same login API.

- Advanced Christmas Android app (`com.echo.noma_christmas`, inspected version 4.2.2): Gemmy/Echo OAuth password-grant login at `noma-api.echo-xm.com/oauth/access_token`; cloud device discovery under that same host.
- NOMA iQ Android app (`com.canadiantire.noma`, inspected version 6.9.1 / 167): Ayla `UsernameAuthProvider` uses `users/sign_in.json`, with the field user service at `user-field.aylanetworks.com`. Ayla device services use `ads-field.aylanetworks.com`.

Setup explicitly selects Christmas, iQ, or both. Single-service selection sends credentials only to that service. Selecting both asks whether the credentials are shared. Shared credentials are submitted to both services; separate credentials are validated on successive app-specific screens. Both selected services must validate before setup is saved, so a rejected second login is not silently ignored. Different emails and different passwords on the same email are supported in one entry.

Each service retains its own coordinator/session. In Auto, a temporary startup outage retries with backoff from 60 seconds to 15 minutes without unloading the working service; rejected credentials are not repeatedly submitted. Previously connected services requiring reauthentication cannot be silently discarded when validating a replacement password. Separate-login reauthentication keeps the original account emails and updates both credential pairs in the same entry.

No vendor account is created, no devices are re-paired and no device-control settings are written by discovery. Existing single-service entries retain their original behavior until explicitly configured.

In Local only, each integration load attempts discovery through the selected
accounts. Christmas then keeps a read-only searchlist poll so official-app
changes can sync; MQTT and cloud command fallback stay off. iQ Local only
continues to read connected LAN properties. See [local control](local-control.md).
